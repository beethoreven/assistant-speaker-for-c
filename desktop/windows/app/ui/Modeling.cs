// 控制台的「建模」頁：給參考圖 → 複製提示詞去 ChatGPT → 把生好的圖拖回來，其他自動做完。下面是做好的角色。對應 ui/Modeling.swift。
using System.Net.Http;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using System.Windows.Media.Imaging;
using Microsoft.Win32;
using ComTypes = System.Runtime.InteropServices.ComTypes;

namespace AssistantSpeakerForCDesktop;

record ModelingState(bool Supported, bool Installed, bool Installing, string InstallError, bool Key, bool Token, string Page, ModelingState.Drawing Style,
    ModelingState.Project[] Projects, Persona[] Characters, ModelingState.Copy Backup)
{
    public record Project(string Id, string Name, string Step, string Message, string Prompt, string Fix, string Picture, bool Custom, bool Recovered, bool Insist, Shut Second, string[] Problems, double? RetryAt = null, double? Expires = null,
        Finished? Finished = null) // 做完留下的訊息，使用者按「知道了」才會不見
    {
        public bool Working => Step is "writing" or "checking" or "cutting" or "repairing" or "rigging";
        /// <summary>五個階段裡走到第幾個。</summary>
        public int Stage => Step switch { "writing" => 0, "cutting" or "waiting" => 2, "repairing" or "rigging" => 3, "done" => 4, _ => 1 };
    }

    /// <summary>第二張圖：同一張、閉著眼睛和嘴巴。可以不給。</summary>
    public record Shut(string Prompt, string Note, bool Added);

    /// <summary>做完了：新做好的還是重做的、改了什麼。</summary>
    public record Finished(string Title, string[] Changes, double Time);

    /// <summary>使用者自己的畫風規格，所有角色共用。</summary>
    public record Drawing(string Name, string Title, string[] Pictures);

    /// <summary>做好的角色和畫風 DNA 在 GitHub 上的備份。Newer：備份裡比這台新的，通常是在另一台電腦改的。</summary>
    public record Copy(bool Running, bool Ok, string Result, string[] Pending, string[] Missing, string[] Newer, Copy.Split[] Apart, double? Time = null)
    {
        /// <summary>這台和備份都改過，要使用者選。</summary>
        public record Split(string Id, string Name);
    }
}

record Persona(string Id, string Name, string Description, Persona.Manner Style, Dictionary<string, string> Replace, string Voice, string Portrait,
    ModelingState.Shut? Second = null) // 可以補第二張圖的才有；別人給的角色沒有
{
    public record Manner(double Smile = 1, double Energy = 1, double Eyes = 1, double Mouth = 0)
    {
        public Dictionary<string, double> Fields => new() { ["smile"] = Smile, ["energy"] = Energy, ["eyes"] = Eyes, ["mouth"] = Mouth };
    }
}

static class Modeling
{
    public static ModelingState? State { get; private set; }
    public static string Problem { get; private set; } = "";
    /// <summary>讀不到是因為背景服務太舊，少了欄位。</summary>
    public static bool Outdated { get; private set; }
    private static int asked, shown;
    private static bool following;
    private static bool Busy => State is { } s && (s.Installing || s.Backup.Running || s.Projects.Any(p => p.Working));

    /// <summary>多久更新一次（秒）。有事情在做就看得更勤，沒在看就放慢。</summary>
    internal static int Pace(bool busy, bool seen) => !seen ? 60 : busy ? 2 : 8;

    public static async Task Refresh()
    {
        var mine = ++asked;
        var (now, problem, old) = ((ModelingState?)null, "", false);
        try { now = await Service.Get<ModelingState>("/api/modeling"); }
        catch (Exception error) { (problem, old) = (error.Message, error is JsonException); }
        if (mine < shown) return; // 比較早問的晚到了
        shown = mine;
        (State, Problem, Outdated) = (now ?? State, problem, old);
        Ui.Refresh();
        Follow();
    }

    /// <summary>有事情在做就一直看到做完：從「互動」頁打開的角色面板也能放圖重做，不能只有建模頁會更新。</summary>
    private static async void Follow()
    {
        if (following) return;
        following = true;
        while (Busy && Dashboard.Shown is not null)
        {
            await Dashboard.Rest(Pace(true, Dashboard.Seen));
            await Refresh();
        }
        following = false;
    }

    /// <summary>做一件事，然後更新畫面。回傳有沒有做成，沒做成的原因會跳出來。</summary>
    public static async Task<bool> Act(string action, object body)
    {
        var done = true;
        try
        {
            await Service.Post($"/api/modeling/{action}", body);
        }
        catch (Exception error)
        {
            done = false;
            Service.Say(error.Message);
        }
        await Refresh();
        return done;
    }

    // ---- 傳給別人、從別人那裡拿來 ----

    /// <summary>角色存成的檔案。</summary>
    public const string Kind = ".asfcm";
    private const string Filter = "語音助教的模型|*" + Kind;

    private record Arrival(string Id, string Name, string Note);

    private static readonly Queue<string> coming = [];
    /// <summary>匯入的結果，留到使用者關掉為止。</summary>
    private static readonly List<string> brought = [];
    /// <summary>剛匯入的最後一個角色，可以馬上換過去；都沒有成功就是空的。</summary>
    private static string newcomer = "";
    public static bool Bringing { get; private set; }
    /// <summary>結果的面板開著。</summary>
    public static bool Reporting { get; private set; }

    /// <summary>匯入一個或多個檔案。正在匯入時又送來的，接在後面一起做。</summary>
    public static async Task BringIn(string[] files)
    {
        foreach (var file in files) coming.Enqueue(file);
        if (Bringing || coming.Count == 0) return;
        Bringing = true;
        Ui.Refresh();
        try
        {
            while (Setup.Showing) await Task.Delay(500);
            if (Setup.Waiting) // 不設定就把視窗關了：沒有背景服務，匯入不了
            {
                coming.Clear();
                return;
            }
            // 點兩下檔案打開 App 時，背景服務可能還沒起來
            for (var end = Environment.TickCount64 + 15_000; ; await Task.Delay(500))
            {
                await Refresh();
                if (Problem.Length == 0 || Environment.TickCount64 > end) break;
            }
            do
            {
                while (coming.TryDequeue(out var file))
                {
                    try
                    {
                        var answer = Service.Read<Arrival>(await Service.Post("/api/characters/import", new { file }));
                        brought.Add($"已經匯入「{answer.Name}」。{answer.Note}");
                        newcomer = answer.Id;
                    }
                    catch (Exception error)
                    {
                        brought.Add($"{Path.GetFileName(file)}：{(error is HttpRequestException ? "背景服務沒有回應，沒有匯入。" : Service.Explain(error))}");
                    }
                }
                await Refresh();
            } while (coming.Count > 0);
        }
        finally
        {
            Bringing = false;
            Ui.Refresh();
        }
        Report();
    }

    /// <summary>結果用面板給使用者看：重名、少了聲音這些事不能一閃就不見。</summary>
    private static void Report()
    {
        if (Reporting) return; // 已經開著的會自己加上新的
        if (Dashboard.Shown is null) Dashboard.Open(Page.Modeling);
        Reporting = Dashboard.Shown is not null;
        Dashboard.Sheet(new Live(() => new { brought, newcomer }, () => Kit.Column(12, [
            Kit.Head("匯入模型"), .. brought.Select(Kit.Callout), new FrameworkElement { Height = 2 },
            newcomer.Length == 0 ? null : Dashboard.Wide(Kit.Main("換成這個角色", Wear)), Dashboard.Wide(Kit.Button("好", Dashboard.Dismiss)),
        ])).Space(22, 20, 22, 22), 400, closing: () =>
        {
            Reporting = false;
            brought.Clear();
            newcomer = "";
        });

        static void Wear()
        {
            var id = newcomer;
            Dashboard.Dismiss();
            App.Reload(); // 背景服務通知過了，但可能還沒收到
            App.SetAvatar(id);
        }
    }

#if DEBUG
    /// <summary>截圖用的假結果。</summary>
    public static void Pretend(params string[] results)
    {
        brought.AddRange(results);
        newcomer = "1";
        Report();
    }
#endif

    /// <summary>存成一個檔案，回傳要告訴使用者的話；取消就是空的。</summary>
    public static async Task<string> Export(Persona character)
    {
        var dialog = new SaveFileDialog { FileName = FileName(character.Name), Filter = Filter, DefaultExt = Kind };
        if (dialog.ShowDialog(Dashboard.Shown) != true) return "";
        try
        {
            await Service.Save("/api/characters/export", new { id = character.Id, file = dialog.FileName });
            return $"已經存成 {Path.GetFileName(dialog.FileName)}";
        }
        catch (Exception error)
        {
            return $"匯出失敗：{Service.Explain(error)}";
        }
    }

    /// <summary>名字裡有檔名不能用的字就換成 -。</summary>
    internal static string FileName(string name)
    {
        var plain = string.Join('-', name.Split(Path.GetInvalidFileNameChars())).Trim();
        return (plain.Length == 0 ? "角色" : plain) + Kind;
    }
}

static class ModelingPage
{
    private static ModelingState Now => Modeling.State!;

    public static UIElement Build()
    {
        var name = Kit.Field("名字，不填就由 Claude 取一個");
        var details = Kit.Field("這個角色自己的資料，例如身高、個性、服裝細節（畫風不用寫，會照你的畫風 DNA）", "", 10);
        var begin = Kit.Card("做一個新角色", "", null,
            new Well("把角色的參考圖拖進來", Well.Pictures, file => Begin(name, details, file)),
            Kit.Fold("modeling-more", "名字和角色資料（可以不填，要填請先填再拖圖）", () => Kit.Column(9, name, details)));

        var page = new Live(() => new { ready = Modeling.State is not null, problem = Modeling.State is null ? Modeling.Problem : "" }, () =>
        {
            if (Modeling.State is null)
                return Modeling.Problem.Length == 0 ? Kit.Waiting("讀取中") : Kit.Card(Kit.Warn($"讀不到建模的資料{(Modeling.Outdated ? "，背景服務可能還是舊版" : "")}。（{Modeling.Problem}）"),
                    Kit.Button("重新啟動背景服務", () => Ui.Run(async () => { await Service.Restart(); await Modeling.Refresh(); })).Left());
            return Kit.Column(16,
                Part(() => !Now.Supported, () => null, () => Kit.Card(Kit.Warn("這台電腦不能建模，只能選用做好的角色。"))),
                Part(() => Now.Supported && !Now.Installed, () => new { Now.Installing, Now.InstallError }, Install),
                Part(() => Now.Supported && !Now.Key, () => null, () => KeyCard.Build(false)),
                Part(() => Now.Supported && Now.Style.Name.Length == 0, () => null, StyleCard),
                Part(() => Now.Supported, () => null, () => begin),
                Import(),
                Part(() => Now.Supported && Listed.Any(), () => Listed.Select(p => p.Id), () => Kit.Column(16, [.. Listed.Select(p => Project(p.Id))])),
                Kit.Card("我的角色", "要傳給別人，按「管理」再按「匯出模型」。", null, CharacterRows.Build()),
                Part(() => Service.On("backup"), () => new { Now.Backup, ago = Show.Ago(Now.Backup.Time), daily = Service.On("global_backup") }, Copies),
                Part(() => Now.Supported && Now.Style.Name.Length > 0, () => Now.Style, StyleCard),
                Part(() => Now.Supported && Now.Key, () => null, () => KeyCard.Build(true)),
                Part(() => Now.Supported, () => Now.Token, () => KeyCard.Token(Now.Token)));
        });
        var board = Kit.Board("建模", () => "你只要做兩件事：給參考圖，再把 ChatGPT 生好的圖拖回來", null, page);
        Watch((FrameworkElement)board);
        return board;
    }

    /// <summary>送出新角色。送成了才清空，沒送成不用重打。</summary>
    internal static async Task Begin(TextBox name, TextBox details, string file)
    {
        var sent = new { picture = file, name = name.Text, details = details.Text };
        if (!await Modeling.Act("new", sent)) return;
        if (name.Text == sent.name) name.Text = ""; // 不一樣就是已經在打下一個了
        if (details.Text == sent.details) details.Text = "";
    }

    /// <summary>在這一頁時定期更新；有事情在做的時候 Modeling 自己會看得更勤。</summary>
    private static async void Watch(FrameworkElement page)
    {
        await Modeling.Refresh();
        do // 第一次問到的時候，這一頁可能還沒排好，所以先等過一輪才看還在不在
        {
            await Dashboard.Rest(Modeling.Pace(false, Dashboard.Seen));
            if (page.IsLoaded) await Modeling.Refresh();
        } while (page.IsLoaded);
    }

    /// <summary>符合條件才出現的一塊；不出現時整個收起來，不留空白。</summary>
    private static UIElement Part(Func<bool> wanted, Func<object?> data, Func<UIElement> build) =>
        new Live(() => wanted() ? new { data = data() } : null, () => wanted() ? build() : null);

    /// <summary>別人給的模型。跟「做一個新角色」一樣是多一個角色的方法，所以放在它旁邊；不能建模的電腦也能匯入。</summary>
    private static UIElement Import() => Kit.Card("匯入模型", $"別人用「匯出模型」給你的 {Modeling.Kind} 檔案，拖進來就能用，不用建模。",
        new Live(() => Modeling.Bringing, () => Modeling.Bringing ? Kit.Spinner() : null),
        new Well($"把 {Modeling.Kind} 檔案拖進來", [Modeling.Kind], file => Modeling.BringIn([file]), Sign.Download, several: true).Follow(w => w.IsEnabled = !Modeling.Bringing));

    private static UIElement Install() => Kit.Card(
        Kit.Item("要先安裝綁定工具 PSD2Live（約 80 MB，從 GitHub 下載）", Now.Installing ? Kit.Spinner() : Kit.Main("安裝", () => Ui.Run(() => Modeling.Act("install", new { })))),
        Now.InstallError.Length == 0 ? null : Kit.Callout(Now.InstallError).Ink("Warn"));

    // MARK: 製作中的角色

    private static readonly string[] Stages = ["提示詞", "生圖", "切圖", "綁定", "完成"];

    /// <summary>製作中的，和做完了、使用者還沒看過訊息的。</summary>
    private static IEnumerable<ModelingState.Project> Listed => Now.Projects.Where(p => p.Step != "done" || p.Finished is not null);

    private static UIElement Project(string id)
    {
        ModelingState.Project? Found() => Modeling.State?.Projects.FirstOrDefault(p => p.Id == id);
        string? Name() => Modeling.State?.Characters.FirstOrDefault(c => c.Id == id)?.Name; // 做好之後可能改過名字
        return new Live(() => new { project = Found(), name = Name() }, () => Found() switch
        {
            { Step: "done", Finished: { } finished } done => Kit.Card(Kit.Row(14, ((FrameworkElement)Kit.Portrait(done.Picture, 60)).Top(),
                Kit.Column(7, Kit.Head(Name() ?? done.Name).One(), Note(id, finished)).Fill())), // 進度原本就在這裡，做完也在同一個地方交代
            { Step: not "done" } project => ProjectCard(project),
            _ => null,
        });
    }

    /// <summary>做完了、改了什麼。一直留著，按「知道了」才不見。</summary>
    public static UIElement Note(string id, ModelingState.Finished finished) => Kit.Row(12,
        Kit.Column(4, [Kit.Label(finished.Title, Sign.Done, "Good"), .. finished.Changes.Select(c => Kit.Text($"• {c}")), Kit.Caption(Show.Moment(finished.Time)).Muted()]).Fill(),
        Kit.Button("知道了", () => Ui.Run(() => Modeling.Act("seen", new { id }))).Top());

    /// <summary>第二張圖。跟第一張一樣，只有眼睛和嘴巴閉著；做到哪一步、做好之後都能放。</summary>
    public static IEnumerable<UIElement?> SecondPicture(string id, ModelingState.Shut second)
    {
        yield return Kit.Item("第二張：閉眼、閉嘴（建議有，可以不放）", CopySecond(second));
        if (second.Note.Length > 0) yield return Kit.Warn(second.Note);
        if (second.Added) yield return Kit.Label("第二張放好了", Sign.Done, "Good");
        yield return new Well(second.Added ? "要換的話，拖新的第二張進來" : "把第二張拖進來，不會用到切圖額度", Well.Pictures, file => Modeling.Act("second", new { id, picture = file }));
    }

    private static Button CopySecond(ModelingState.Shut second) =>
        Kit.Button("複製第二張的提示詞", () => { if (Ui.Copy(second.Prompt)) Service.Say("已複製，貼到畫第一張的那個 ChatGPT 對話。"); });

    internal static UIElement ProjectCard(ModelingState.Project project)
    {
        Task Act(string action, object body) => Modeling.Act(action, body);
        Well Redraw(string title) => new(title, Well.Pictures, file => Act("draw", new { id = project.Id, picture = file }));
        // 畫面更新之前不能再按：會再切一次圖、再問一次 Claude
        Button Retry(string label, bool main = false) => (main ? Kit.Main(label, () => { }) : Kit.Button(label, () => { })).Busy(() => Act("retry", new { id = project.Id })).Left();

        IEnumerable<UIElement?> Body()
        {
            switch (project.Step)
            {
                case "ready":
                    if (project.Message.Length > 0) yield return Kit.Callout(project.Message).Muted();
                    yield return Kit.Item("第一步：到 ChatGPT 生圖", Kit.Main("準備好圖和 DNA，打開 ChatGPT", () => Ui.Run(() => Pack(project.Id))));
                    yield return Kit.Callout("提示詞會先複製好，參考圖和 DNA 會在檔案總管裡選好：一起拖進 ChatGPT，再按 Ctrl+V 貼上提示詞，送出。").Muted();
                    yield return Kit.Fold($"prompt-{project.Id}", project.Custom ? "看提示詞（Claude 依這張圖寫的）" : "看提示詞（固定的版本）", () =>
                    {
                        var wish = Kit.Field("想改什麼，例如：不要披風、換成短髮");
                        return Kit.Column(10, Kit.Copyable(project.Prompt), Kit.Row(8, wish.Fill(), Kit.Button("請 Claude 重寫", () => { }).Busy(() => Act("rewrite", new { id = project.Id, wish = wish.Text }))));
                    });
                    yield return Kit.Item("第二步：在同一個對話再要一張閉眼、閉嘴的", CopySecond(project.Second));
                    yield return Kit.Callout("第一張畫好之後，貼上這段提示詞再送出一次。有這一張，眨眼和閉嘴就是角色自己的樣子；沒有也能做，由程式推算。").Muted();
                    yield return Redraw("第三步：先把第一張（睜眼、張嘴）拖回來，接著會出現放第二張的地方");
                    break;
                case "rejected":
                    yield return Kit.Column(5, [Kit.Warn(project.Message), .. project.Problems.Select(p => Kit.Text($"• {p}"))]);
                    yield return Kit.Row(8, Kit.Main("複製修正指示", () => { if (Ui.Copy(project.Fix)) Service.Say("修正指示已複製，貼給 ChatGPT 請它改。"); }).With(b => b.IsEnabled = project.Fix.Length > 0),
                        project.Insist ? Kit.Button("還是用這張", () => { }).Busy(() => Act("draw", new { id = project.Id, anyway = true })) : null);
                    yield return Redraw("把改好的圖拖進來");
                    break;
                case "waiting":
                    if (project.Recovered)
                    {
                        yield return Kit.Label("切圖額度已經恢復，可以切了", Sign.Done, "Good");
                        yield return Retry("開始切圖", true);
                    }
                    else
                    {
                        yield return Kit.Label(project.Message + (project.RetryAt is { } time ? $"，{Show.Moment(time)} 恢復" : ""), Sign.Clock, "Warn");
                        yield return Kit.Callout("先停在這裡，不會自己切。恢復後這裡會變成「可以切了」，由你按開始。").Muted();
                    }
                    yield return Kit.Item("也可以自己在網站上切，用的是同一份額度", Kit.Button("打開切圖網站", () => Ui.Browse(Now.Page)));
                    yield return new Well("把下載的 PSD 拖進來", [".psd"], file => Act("psd", new { id = project.Id, picture = file }));
                    if (!project.Recovered) yield return Retry("現在再試一次");
                    break;
                case "failed":
                    yield return Kit.Warn(project.Message);
                    yield return Retry("再試一次");
                    yield return Redraw("或換一張圖，拖進來重做，會再用一次切圖額度");
                    break;
            }
        }

        var steps = new Stack { Across = true, Gap = 6 };
        for (var index = 0; index < Stages.Length; index++)
        {
            var reached = index <= project.Stage;
            if (index > 0) steps.Children.Add(new Border { Height = 2, VerticalAlignment = VerticalAlignment.Center }.Use(Border.BackgroundProperty, reached ? "Shade" : "Track").Fill());
            steps.Children.Add(Kit.Text(Stages[index], 12, index == project.Stage).Ink(reached ? "Shade" : "Muted"));
        }
        return Kit.Card([
            Kit.Row(14, Kit.Portrait(project.Picture, 60), Kit.Column(8,
                Kit.Row(8, Kit.Head(project.Name.Length == 0 ? "新角色" : project.Name).One().Fill(), Kit.Words("刪除", () => Dashboard.Ask("刪掉這次的製作？", "參考圖、提示詞和做到一半的檔案會刪掉，不能復原。已經做好的角色不受影響。",
                    ("刪除", true, () => Act("remove", new { id = project.Id })))).Muted()),
                steps).Fill()),
            project.Working ? Kit.Waiting(project.Message) : null,
            .. Body(),
            .. project.Step is "writing" or "ready" ? Array.Empty<UIElement?>() : [Kit.Line(), .. SecondPicture(project.Id, project.Second)],
            project.Expires is { } expires ? Kit.Caption($"一直沒動的話，{Show.Day(expires)} 會自動刪掉").Muted() : null,
        ]);
    }

    private record Packed(string Prompt, string[] Files);

    private static async Task Pack(string id)
    {
        var pack = Service.Read<Packed>(await Service.Post("/api/modeling/pack", new { id }));
        if (!Ui.Copy(pack.Prompt)) return;
        Ui.Browse("https://chatgpt.com/");
        await Task.Delay(1200); // 等瀏覽器先出來，檔案總管才會在上面，直接拖得到
        Explorer.Select(pack.Files);
    }

    // MARK: 備份、畫風、金鑰

    private static UIElement Copies()
    {
        var backup = Now.Backup;
        void Act(string action) => Ui.Run(() => Modeling.Act(action, new { }));
        return Kit.Card("人物備份", "做好的角色（連同個性和配的聲音）、做到一半的角色、畫風 DNA 和語音助教的設定，備份到你 GitHub 上單獨的私人 repo，跟程式分開。" + (Service.On("global_backup") ? "設定每天中午也會自動備份。" : "設定要每天中午自動備份的話，到「總覽」打開「全域備份」。"), null,
            backup.Pending.Length > 0 ? Kit.Warn($"還沒備份：{string.Join("、", backup.Pending)}")
                : backup.Time is not { } time ? Kit.Text("這台還沒有做好的角色。").Muted()
                : backup.Newer.Length + backup.Apart.Length == 0 ? Kit.Label($"都備份好了，上次備份是{Show.Ago(time)}", Sign.Done, "Good") : null,
            backup.Newer.Length == 0 ? null : Kit.Label($"備份裡比這台新：{string.Join("、", backup.Newer)}。按「從備份拿回來」換成新的，原本的會另外留一份。", Sign.Download, "Warn"),
            backup.Apart.Length == 0 ? null : Kit.Column(10, [.. backup.Apart.Select(Pick)]),
            backup.Missing.Length == 0 ? null : Kit.Text($"備份裡有、這台沒有：{string.Join("、", backup.Missing)}"),
            Kit.Row(9, Kit.Main("備份到 GitHub", () => Act("backup")).With(b => b.IsEnabled = !backup.Running && backup.Pending.Length > 0),
                Kit.Button("從備份拿回來", () => Act("restore")).With(b => b.IsEnabled = !backup.Running),
                backup.Running ? Kit.Spinner() : null, Kit.Callout(backup.Result).Ink(backup.Ok ? "Muted" : "Warn").Fill()));

        UIElement Pick(ModelingState.Copy.Split item)
        {
            Button Use(string label, string which) => Kit.Button(label, () => Ui.Run(() => Modeling.Act("choose", new { id = item.Id, use = which }))).With(b => b.IsEnabled = !backup.Running);
            return Kit.Item(Kit.Label($"「{item.Name}」這台和另一台都改過，要用哪一個？", Sign.Question, "Warn"), Use("用這台的", "here"), Use("用備份的", "backup"));
        }
    }

    private static UIElement StyleCard()
    {
        var style = Now.Style;
        Well Take(string title) => new(title, [.. Well.Pictures, ".md", ".txt"], file => Modeling.Act("style", new { file }));
        return Kit.Card("畫風 DNA", "每個角色都照這份畫，原封不動附給 ChatGPT，Claude 不會改寫。它只管畫法，角色的長相看參考圖。", null, style.Name.Length == 0
            ? [Take("把你的 DNA 文件拖進來（.md 或 .txt）")]
            : [
                Kit.Item(style.Title, Kit.Text(style.Name).Muted()),
                style.Pictures.Length == 0 ? null : Kit.Row(12, [.. style.Pictures.Select(picture => Kit.Column(5, Kit.Portrait(picture, 72),
                    Kit.Words("拿掉", () => Ui.Run(() => Modeling.Act("style/remove", new { name = Path.GetFileName(picture) }))).With(b => { b.HorizontalAlignment = HorizontalAlignment.Center; b.FontSize = 12; })))]),
                Take($"要換新版就拖新的文件進來；拖圖片會加成畫風示範（{style.Pictures.Length}／4），之後一起附給 ChatGPT"),
            ]);
    }
}

/// <summary>貼金鑰的兩張卡片。貼上的內容只送給這台電腦上的背景服務，送完就清掉。</summary>
static class KeyCard
{
    public static UIElement Build(bool saved)
    {
        const string note = "看參考圖寫提示詞、檢查生好的圖、照描述調個性時用，扣的是 Console 的 API 額度。沒設定也能建模，只是改用固定的提示詞、不檢查圖。key 只存在這台電腦。";
        if (saved) return Kit.Card("Claude 的 API key", note, null, Kit.Item("已經設定，可以用", Kit.Button("移除", () => Ui.Run(() => Modeling.Act("key", new { key = "" })))));
        var field = Kit.Secret("貼上 API key").Hinted();
        var trying = false;
        var problem = "";
        async Task Save()
        {
            if (trying || field.Password.Length == 0) return;
            trying = true;
            Ui.Refresh();
            try
            {
                await Service.Post("/api/modeling/key", new { key = field.Password });
                problem = "";
            }
            catch (Exception error)
            {
                problem = error.Message;
            }
            field.Clear();
            trying = false;
            await Modeling.Refresh();
        }
        return Kit.Card("Claude 的 API key", note, null,
            Kit.Row(8, field.Enter(() => Ui.Run(Save)).Fill(), new Live(() => trying, () => trying ? Kit.Spinner() : null),
                Kit.Main("試用並儲存", () => Ui.Run(Save)).Follow(b => { b.Content = trying ? "正在試" : "試用並儲存"; b.IsEnabled = !trying; })),
            new Live(() => problem, () => problem.Length == 0 ? null : Kit.Callout(problem).Ink("Warn")),
            Kit.Row(18, Kit.Words("建立 API key", () => Ui.Browse("https://platform.claude.com/keys/api-keys")), Kit.Words("確認每月附的額度領到哪個組織", () => Ui.Browse("https://claude.ai/settings/billing"))));
    }

    public static UIElement Token(bool saved)
    {
        const string note = "切圖用的是 Hugging Face 上免費的 See-through，圖會傳到那個網站處理。沒設定 token 大約切一次，設定免費帳號的 token 後大約兩次，從第一次切算起 24 小時恢復；自己在那個網站上切的也算在內。用完會先停著，恢復後由你按開始。token 只存在這台電腦。";
        if (saved) return Kit.Card("切圖的每日次數", note, null, Kit.Item("已經設定 Hugging Face 的 token", Kit.Button("移除", () => Ui.Run(() => Modeling.Act("token", new { token = "" })))));
        var field = Kit.Secret("Hugging Face token，hf_ 開頭").Hinted();
        void Save()
        {
            var token = field.Password;
            field.Clear();
            if (token.Length > 0) Ui.Run(() => Modeling.Act("token", new { token }));
        }
        return Kit.Card("切圖的每日次數", note, null, Kit.Row(8, field.Enter(Save).Fill(), Kit.Main("儲存", Save)),
            Kit.Words("到 Hugging Face 建立 token（權限選 Read）", () => Ui.Browse("https://huggingface.co/settings/tokens/new?tokenType=read")));
    }

    /// <summary>開始打字就把提示文字拿掉。</summary>
    private static PasswordBox Hinted(this PasswordBox box)
    {
        var hint = box.Tag;
        box.PasswordChanged += (_, _) => box.Tag = box.Password.Length == 0 ? hint : "";
        return box;
    }
}

/// <summary>可以拖檔案、從瀏覽器直接拖圖、選檔案或貼上。最後都變成一個檔案路徑。</summary>
sealed class Well : Border
{
    public static readonly string[] Pictures = [".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"];
    private const string Names = "FileGroupDescriptorW", Contents = "FileContents";

    private readonly string[] kinds;
    private readonly Func<string, Task> take;
    private readonly bool several;
    private readonly System.Windows.Shapes.Rectangle edge;

    /// <param name="several">一次可以給好幾個檔案，一個一個交出去。只收真的檔案，不收網頁上的圖。</param>
    public Well(string title, string[] kinds, Func<string, Task> take, string icon = Sign.Picture, bool several = false)
    {
        (this.kinds, this.take, this.several) = (kinds, take, several);
        AllowDrop = true;
        Background = Brushes.Transparent;
        edge = new() { StrokeThickness = 1.4, StrokeDashArray = [4.5, 3.5], RadiusX = 12, RadiusY = 12, IsHitTestVisible = false };
        edge.Use(System.Windows.Shapes.Shape.StrokeProperty, "Muted").Opacity = 0.6;
        var buttons = Kit.Row(8, Kit.Button("選檔案…", Pick), kinds.Contains(".png") ? Kit.Button("貼上圖片", Paste) : null);
        buttons.HorizontalAlignment = HorizontalAlignment.Center;
        var words = Kit.Column(9, Kit.Glyph(icon, 26, "Muted"), Kit.Text(title).With(t => { t.TextAlignment = TextAlignment.Center; t.FontWeight = FontWeights.Medium; }), buttons);
        Child = new Grid().Sized([edge, words.Space(16, 17, 16, 18)]);
        DragEnter += (_, e) => Over(e);
        DragOver += (_, e) => Over(e);
        DragLeave += (_, _) => Light(false);
        Drop += (_, e) =>
        {
            Light(false);
            e.Handled = true;
            if (several)
            {
                foreach (var one in e.Data.GetData(DataFormats.FileDrop) as string[] ?? []) Take(one, false);
                return;
            }
            // 放下的當下就要把內容讀完，之後來源可能已經不在了
            var (file, kept) = Read(e.Data);
            if (file is null) Service.Say("這個東西讀不出來，請先存成檔案再拖進來。");
            else Take(file, kept);
        };
    }

    private void Light(bool on) => edge.Use(System.Windows.Shapes.Shape.StrokeProperty, on ? "Shade" : "Muted").Opacity = on ? 1 : 0.6;

    private void Over(DragEventArgs e)
    {
        var fits = e.Data.GetDataPresent(DataFormats.FileDrop) || !several && (e.Data.GetDataPresent(Names) || e.Data.GetDataPresent(DataFormats.Bitmap));
        e.Effects = fits ? DragDropEffects.Copy : DragDropEffects.None;
        e.Handled = true;
        Light(fits);
    }

    private void Take(string file, bool kept) => Ui.Run(async () =>
    {
        try { await take(file); }
        finally { if (kept) Clear(file); } // 背景服務已經自己留了一份
    });

    /// <summary>刪不掉（例如防毒正在看）就留在暫存資料夾，不能說成剛才的事沒做成。</summary>
    private static void Clear(string file)
    {
        try { File.Delete(file); }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException) { }
    }

    private void Pick()
    {
        var dialog = new OpenFileDialog { Filter = $"可以用的檔案|{string.Join(";", kinds.Select(k => "*" + k))}|所有檔案|*.*", Multiselect = several };
        if (dialog.ShowDialog(Dashboard.Shown) != true) return;
        foreach (var file in dialog.FileNames) Take(file, false);
    }

    private void Paste()
    {
        try
        {
            if (Clipboard.ContainsFileDropList() && Clipboard.GetFileDropList() is { Count: > 0 } files && files[0] is { } first) Take(first, false);
            else if (Clipboard.GetDataObject() is { } data && Picture(data) is { } kept) Take(kept, true);
            else Service.Say("剪貼簿裡沒有圖片。");
        }
        catch (ExternalException)
        {
            Service.Say("剪貼簿被別的程式占著，請再試一次。");
        }
    }

    private static (string? File, bool Kept) Read(IDataObject data)
    {
        try
        {
            if (data.GetData(DataFormats.FileDrop) is string[] { Length: > 0 } files) return (files[0], false);
            return ((Browser(data) ?? Picture(data)), true);
        }
        catch (Exception error) when (error is ExternalException or IOException or NotSupportedException or ArgumentException)
        {
            return (null, false);
        }
    }

    /// <summary>剪貼簿裡的圖：網頁和截圖工具多半另外附一份 PNG，沒有才用點陣圖。</summary>
    private static string? Picture(IDataObject data)
    {
        if (data.GetData("PNG") is MemoryStream png) return Keep(png.ToArray(), ".png");
        if (data.GetData(DataFormats.Bitmap) is not BitmapSource image) return null;
        var encoder = new PngBitmapEncoder();
        encoder.Frames.Add(BitmapFrame.Create(image));
        using var stream = new MemoryStream();
        encoder.Save(stream);
        return Keep(stream.ToArray(), ".png");
    }

    /// <summary>從瀏覽器拖出來的圖：沒有檔案，只有檔名和內容。內容要指定第 0 個，WPF 自己的讀法拿不到。</summary>
    private static string? Browser(IDataObject data)
    {
        if (data.GetData(Names) is not MemoryStream names || data is not ComTypes.IDataObject source) return null;
        var group = names.ToArray();
        // FILEGROUPDESCRIPTORW：4 個位元組的數量，接著每個檔案 592 個位元組，檔名在第 72 個開始
        var name = group.Length < 4 + 592 ? "" : Encoding.Unicode.GetString(group, 4 + 72, 520).Split('\0')[0];
        var format = new ComTypes.FORMATETC
        {
            cfFormat = (short)DataFormats.GetDataFormat(Contents).Id, dwAspect = ComTypes.DVASPECT.DVASPECT_CONTENT, lindex = 0,
            tymed = ComTypes.TYMED.TYMED_ISTREAM | ComTypes.TYMED.TYMED_HGLOBAL,
        };
        source.GetData(ref format, out var medium);
        try
        {
            var kind = Path.GetExtension(name).ToLowerInvariant();
            var bytes = medium.tymed == ComTypes.TYMED.TYMED_ISTREAM ? Drain((ComTypes.IStream)Marshal.GetObjectForIUnknown(medium.unionmember)) : Lift(medium.unionmember);
            return Keep(bytes, Pictures.Contains(kind) ? kind : ".png"); // 檔名是網頁給的，只留認得的副檔名
        }
        finally
        {
            ReleaseStgMedium(ref medium);
        }
    }

    private static byte[] Drain(ComTypes.IStream stream)
    {
        using var all = new MemoryStream();
        var part = new byte[81920];
        var count = Marshal.AllocHGlobal(sizeof(int));
        try
        {
            while (true)
            {
                stream.Read(part, part.Length, count);
                if (Marshal.ReadInt32(count) is var read && read <= 0) return all.ToArray();
                all.Write(part, 0, read);
            }
        }
        finally
        {
            Marshal.FreeHGlobal(count);
        }
    }

    private static byte[] Lift(nint handle)
    {
        var bytes = new byte[(int)GlobalSize(handle)];
        var from = GlobalLock(handle);
        try { Marshal.Copy(from, bytes, 0, bytes.Length); }
        finally { GlobalUnlock(handle); }
        return bytes;
    }

    /// <summary>沒有檔案的圖先存起來；背景服務會再確認它是不是圖片。</summary>
    private static string Keep(byte[] bytes, string kind)
    {
        var file = Path.Combine(Path.GetTempPath(), $"picture-{Guid.NewGuid():N}{kind}");
        File.WriteAllBytes(file, bytes);
        return file;
    }

    [DllImport("ole32.dll")] private static extern void ReleaseStgMedium(ref ComTypes.STGMEDIUM medium);
    [DllImport("kernel32.dll")] private static extern nint GlobalLock(nint handle);
    [DllImport("kernel32.dll")] private static extern bool GlobalUnlock(nint handle);
    [DllImport("kernel32.dll")] private static extern nint GlobalSize(nint handle);
}

static class Explorer
{
    [DllImport("shell32.dll", CharSet = CharSet.Unicode)] private static extern int SHParseDisplayName(string name, nint context, out nint item, uint wanted, out uint found);
    [DllImport("shell32.dll")] private static extern int SHOpenFolderAndSelectItems(nint folder, uint count, nint[] items, uint flags);

    /// <summary>在檔案總管打開所在的資料夾，把這幾個檔案選起來。檔案要在同一個資料夾。</summary>
    public static void Select(IReadOnlyList<string> files)
    {
        var items = new List<nint>();
        try
        {
            foreach (var path in files.Prepend(Path.GetDirectoryName(files[0])!))
            {
                if (SHParseDisplayName(path, 0, out var item, 0, out _) != 0) throw new IOException($"找不到 {path}");
                items.Add(item);
            }
            Marshal.ThrowExceptionForHR(SHOpenFolderAndSelectItems(items[0], (uint)items.Count - 1, [.. items.Skip(1)], 0));
        }
        finally
        {
            foreach (var item in items) Marshal.FreeCoTaskMem(item);
        }
    }
}
