// 備份放在哪個 GitHub，以及拿回來之前的清單。對應 ui/Backup.swift。
using System.Text.Json.Serialization;

namespace AssistantSpeakerForCDesktop;

/// <summary>Repo 是放備份的那一個；Create：還沒有，按下去會新建。</summary>
record PlaceState(bool Git, string Login, string Problem, string Repo, bool Create, PlaceState.Work Job, PlaceState.Chosen? Place = null)
{
    public record Work(bool Running, string Code, string Error, string Page);
    public record Chosen(string Owner, string Repo);
}

static class BackupPlace
{
    public static PlaceState? State { get; private set; }
    public static string Problem { get; private set; } = "";
    private static int asked, shown;
    private static bool watching;

    /// <summary>登入好了、也查得到要用哪個 repo，可以按「用這個」。</summary>
    public static bool Ready => State is { Login.Length: > 0, Problem.Length: 0, Job.Running: false };

    public static async Task Refresh()
    {
        var mine = ++asked;
        var (now, problem) = ((PlaceState?)null, "");
        try { now = await Service.Get<PlaceState>("/api/github"); }
        catch (Exception error) { problem = Service.Explain(error); }
        if (mine < shown) return; // 比較早問的晚到了
        shown = mine;
        (State, Problem) = (now, problem);
        Ui.Refresh();
        if (State?.Job.Running == true) Ui.Run(Watch);
    }

    /// <summary>開始登入，等使用者在瀏覽器輸入代碼。</summary>
    public static async Task LogIn()
    {
        try
        {
            await Service.Post("/api/github/login", new { });
        }
        catch (Exception error)
        {
            Problem = Service.Explain(error);
            Ui.Refresh();
            return;
        }
        await Refresh();
        if (State?.Job is not { Running: false, Error.Length: > 0 } job) return;
        Problem = job.Error; // 一開始就失敗了，輪不到 Watch 說
        Ui.Refresh();
    }

    /// <summary>登入進行中就一直看到它做完。背景服務連續問不到就不等了。</summary>
    private static async Task Watch()
    {
        if (watching) return;
        watching = true;
        var error = "";
        try
        {
            for (var lost = 0; State?.Job.Running == true && lost < 30;)
            {
                await Task.Delay(1000);
                try
                {
                    var job = await Service.Get<PlaceState.Work>("/api/github/job");
                    (lost, error, State) = (0, job.Error, State is null ? null : State with { Job = job });
                    Ui.Refresh();
                }
                catch (Exception)
                {
                    lost++;
                }
            }
        }
        finally
        {
            watching = false;
        }
        await Refresh();
        if (error.Length > 0) Problem = error;
        Ui.Refresh();
    }

#if DEBUG
    /// <summary>截圖用的假資料。</summary>
    public static void Pretend(PlaceState state) => (State, Problem, shown) = (state, "", int.MaxValue);
#endif
}

/// <summary>從備份拿回來時會多出、會改到的東西。</summary>
/// <param name="Place">人物和語音助教的設定放在哪裡。</param>
/// <param name="SettingsProblem">這台的 settings.json 改不了的原因；沒問題是空的。</param>
/// <param name="Computers">同一種系統、備份過的每一台。</param>
/// <param name="From">現在列的是哪一台。</param>
/// <param name="Redo">備份裡沒有內容、這台還缺的。背景服務是舊版就是 null。</param>
record Restorable(Restorable.Item[] New, Restorable.Item[] Changed, string Place, string[] Characters, bool Settings, bool Empty,
    string SettingsProblem = "", Restorable.Computer[]? Computers = null, string From = "", Restorable.ByHand[]? Redo = null)
{
    public record Computer(string Key, string Name);

    /// <summary>How：怎麼重做。</summary>
    public record ByHand(string Title, string How, string[] Items);

    /// <summary>Newer：這台的在備份之後又改過。Place：要放在哪裡。Runs：放回來之後會自動執行、改變連線或放行權限，而這台原本沒有的。
    /// Diff：能決定之後執行什麼的那幾項，會改到哪幾行。</summary>
    public record Item(string Key, string Name, string Group, bool Newer, string[] Files, string Place, string[] Runs, string[] Diff);

    [JsonIgnore] public bool Nothing => New.Length == 0 && Changed.Length == 0 && Characters.Length == 0 && !Settings && Empty;
}

static class PlaceView
{
    public static UIElement Build()
    {
        _ = BackupPlace.Refresh();
        return Kit.Column(14, Kit.Head("備份要放在哪裡？"),
            Kit.Text("人物、設定、自己寫的 skill 和 Claude 的記憶，會備份到你自己 GitHub 的私人 repo，換電腦時一次拿回來。你填的金鑰不會備份，換電腦要重新填；skill、記憶裡看起來有金鑰的檔案會跳過。").Muted(),
            new Live(() => new { BackupPlace.State, BackupPlace.Problem }, () => Kit.Column(14, [
                .. BackupPlace.State is { } state ? Choices(state) : BackupPlace.Problem.Length == 0 ? [Kit.Waiting("正在看你的 GitHub…")] : [Again()],
                BackupPlace.Problem.Length == 0 ? null : Kit.Warn(BackupPlace.Problem),
            ])));
    }

    private static Button Again() => new Button { Content = "再檢查一次", Style = (Style)Kit.Styles["Pill"] }.Busy(BackupPlace.Refresh).Left();
    private static Button Other() => new Button { Content = "換一個帳號", Style = (Style)Kit.Styles["Pill"] }.Busy(BackupPlace.LogIn).Left();

    private static IEnumerable<UIElement?> Choices(PlaceState state)
    {
        if (state.Job.Running)
        {
            if (state.Job.Code.Length == 0) return [Kit.Waiting("正在跟 GitHub 要代碼…")];
            return [
                Kit.Text("到瀏覽器打開 GitHub，輸入這組代碼："),
                Kit.Row(16, Kit.Copyable(state.Job.Code, 26, true).With(t => t.FontWeight = FontWeights.Bold), Kit.Main("複製代碼並打開 GitHub", () => { if (Ui.Copy(state.Job.Code)) Ui.Browse(state.Job.Page); })),
                Kit.Row(10, Kit.Spinner(), Kit.Callout("在瀏覽器按完同意，這裡會自己接著做。").Muted().Fill()),
            ];
        }
        if (!state.Git)
            return [
                Kit.Text("備份要用到 Git，這台還沒有裝。下載之後一直按「下一步」就好。"),
                // 背景服務重新啟動，才看得到剛裝好的 Git
                Kit.Row(10, Kit.Main("下載 Git", () => Ui.Browse("https://git-scm.com/downloads/win")),
                    new Button { Content = "裝好了，再檢查一次", Style = (Style)Kit.Styles["Pill"] }.Busy(async () => { await Service.Restart(); await BackupPlace.Refresh(); })),
            ];
        if (state.Problem.Length > 0) return [Kit.Warn(state.Problem), Kit.Row(10, Again(), Other())];
        if (state.Login.Length == 0)
            return [new Button { Content = "用 GitHub 登入", Style = (Style)Kit.Styles["MainPill"] }.Busy(BackupPlace.LogIn).Left(),
                Kit.Callout("這個登入可以讀寫你帳號裡所有的 repo，語音助教只用來放備份。").Muted(), Kit.Words("還沒有帳號的話，先免費註冊一個", () => Ui.Browse("https://github.com/signup"))];
        var name = $"{state.Login}/{state.Repo}";
        return [Kit.Label(state.Create ? $"會建立私人的 {name}" : $"找到你原本的備份：{name}", state.Create ? Sign.Add : Sign.Done, state.Create ? "Text" : "Good"), Other()];
    }
}

static class RestoreList
{
    private static readonly string[] Groups = ["設定", "skill", "記憶", "專案", "專案檔案"];

    /// <param name="replace">這台已經有、使用者勾了要換成備份的。</param>
    /// <param name="pick">換成看另一台的備份。</param>
    public static UIElement Build(Restorable found, Func<bool> settings, Action<bool> set, HashSet<string> replace, Action<string> pick)
    {
        static Task Now(Action act)
        {
            act();
            return Task.CompletedTask;
        }
        UIElement Tick(Restorable.Item item)
        {
            var name = item.Group == "設定" ? item.Name : $"{item.Group}：{item.Name}";
            var toggle = Kit.Toggle(Kit.Row(8, Kit.Text(name).One().Tip(string.Join("\n", item.Files)), item.Newer ? Kit.Caption("這台的比較新").Ink("Warn") : null), () => replace.Contains(item.Key),
                on => Now(() => { if (on) replace.Add(item.Key); else replace.Remove(item.Key); })).Named(name);
            return Kit.Column(4, toggle, Kit.Caption(item.Place).Muted(), Details(item));
        }
        static UIElement? Details(Restorable.Item item) => item.Runs.Length + item.Diff.Length == 0 ? null : Kit.Column(4, [
            item.Diff.Length == 0 ? null : Kit.Fold($"diff-{item.Key}", Kit.Caption("看會改到哪幾行"), () => Kit.Copyable(string.Join("\n", item.Diff), 12, true)).Named("看會改到哪幾行"),
            item.Runs.Length == 0 ? null : Kit.Caption("還原後會自動執行、改變連線或放行權限的：").Ink("Warn"),
            .. item.Runs.Select(line => Kit.Copyable(line, 12, true)),
        ]);
        UIElement? Group(string group)
        {
            var items = found.New.Where(item => item.Group == group).ToArray();
            return items.Length == 0 ? null : Kit.Column(4, [Kit.Callout($"{group}（{items.Length}）"), .. items.SelectMany(item => new[] { Kit.Caption($"{item.Name}：{item.Place}").Muted(), Details(item) })]);
        }

        UIElement?[] top = [
            found.Computers is { Length: > 1 } all ? Kit.Row(8, Kit.Text("用哪一台的備份"), Kit.Picker("用哪一台的備份", all.Select(one => new Kit.Choice(one.Key, one.Name)), found.From, pick))
                : found.Computers is [var only] ? Kit.Callout($"用的是{only.Name}").Muted() : null,
            found.SettingsProblem.Length > 0 ? Kit.Warn(found.SettingsProblem) : null,
        ];
        var redo = found.Redo is not { Length: > 0 } groups ? [] : new UIElement?[] { Kit.Head("備份裡沒有、要自己重做的").Space(0, 6, 0, 0) }.Concat(groups.Select(group =>
            Kit.Fold($"redo-{group.Title}", Kit.Callout($"{group.Title}（{group.Items.Length}）"), () => Kit.Column(4, Kit.Caption(group.How), Kit.Copyable(string.Join("\n", group.Items), 12))).Named(group.Title))).ToArray();
        if (found.Nothing) return Kit.Column(12, [.. top, Kit.Text("備份裡沒有這種電腦可以拿回來的東西。"), .. redo]);
        // 要使用者決定的放最上面，不用捲動就看得到
        var asks = found.Settings || found.Changed.Length > 0;
        var adds = found.Characters.Length > 0 || found.New.Length > 0;
        return Kit.Column(12, [
            .. top,
            asks || adds ? null : Kit.Text("這份備份跟這台一樣，沒有要換掉或補上的。"),
            asks ? Kit.Head("這台已經有、跟備份不一樣的") : null,
            asks ? Kit.Callout("打開的會換成備份的，原本的另外留一份。沒打開的不動。").Muted() : null,
            found.Settings ? Kit.Column(4, Kit.Toggle("語音助教的開關、聲音、外觀", settings, on => Now(() => set(on))), Kit.Caption(found.Place).Muted()) : null,
            .. found.Changed.Select(Tick),
            adds ? Kit.Head("會補上這台沒有的").Space(0, 6, 0, 0) : null,
            found.Characters.Length > 0 ? Kit.Column(4, Kit.Callout($"人物（{found.Characters.Length}）：{string.Join("、", found.Characters)}"), Kit.Caption(found.Place).Muted()) : null,
            .. Groups.Select(Group),
            .. redo,
            Kit.Callout($"做到一半的角色、交接和用量紀錄，備份裡有的也會補上，放在 {found.Place}。").Muted(),
        ]);
    }
}
