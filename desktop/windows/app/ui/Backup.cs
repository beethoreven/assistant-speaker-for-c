// 備份放在哪個 GitHub，以及拿回來之前的清單。對應 ui/Backup.swift。
using System.Text.Json.Serialization;

namespace AssistantArthurDesktop;

/// <summary>Create：還沒有備份用的 repo，按下去會新建一個。</summary>
record PlaceState(bool Git, string Login, string Problem, string[] Found, bool Create, PlaceState.Work Job, PlaceState.Chosen? Place = null)
{
    public record Work(bool Running, string Code, string Error, string Page);
    public record Chosen(string Owner, string[] Repos);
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
record Restorable(Restorable.Item[] New, Restorable.Item[] Changed, string[] Characters, bool Settings, bool Empty)
{
    /// <summary>Newer：這台的在備份之後又改過。</summary>
    public record Item(string Key, string Name, string Group, bool Newer, string[] Files);

    [JsonIgnore] public bool Nothing => New.Length == 0 && Changed.Length == 0 && Characters.Length == 0 && !Settings && Empty;
}

static class PlaceView
{
    public static UIElement Build()
    {
        _ = BackupPlace.Refresh();
        return Kit.Column(14, Kit.Head("備份要放在哪裡？"),
            Kit.Text("人物、設定、自己寫的 skill 和 Claude 的記憶，會備份到你自己 GitHub 的私人 repo，換電腦時一次拿回來。金鑰不會備份。").Muted(),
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
            return [new Button { Content = "用 GitHub 登入", Style = (Style)Kit.Styles["MainPill"] }.Busy(BackupPlace.LogIn).Left(), Kit.Words("還沒有帳號的話，先免費註冊一個", () => Ui.Browse("https://github.com/signup"))];
        var names = string.Join("、", state.Found.Select(name => $"{state.Login}/{name}"));
        return [Kit.Label(state.Create ? $"會建立私人的 {names}" : $"找到你原本的備份：{names}", state.Create ? Sign.Add : Sign.Done, state.Create ? "Text" : "Good"), Other()];
    }
}

static class RestoreList
{
    private static readonly string[] Groups = ["設定", "skill", "記憶"];

    /// <param name="replace">這台已經有、使用者勾了要換成備份的。</param>
    public static UIElement Build(Restorable found, Func<bool> settings, Action<bool> set, HashSet<string> replace)
    {
        static Task Now(Action act)
        {
            act();
            return Task.CompletedTask;
        }
        UIElement Tick(Restorable.Item item)
        {
            var name = item.Group == "設定" ? item.Name : $"{item.Group}：{item.Name}";
            return Kit.Toggle(Kit.Row(8, Kit.Text(name).One().Tip(string.Join("\n", item.Files)), item.Newer ? Kit.Caption("這台的比較新").Ink("Warn") : null), () => replace.Contains(item.Key),
                on => Now(() => { if (on) replace.Add(item.Key); else replace.Remove(item.Key); })).Named(name);
        }
        static UIElement? Line(string title, string[] names) => names.Length == 0 ? null : Kit.Callout($"{title}（{names.Length}）：{string.Join("、", names)}");

        if (found.Nothing) return Kit.Text("備份裡沒有這種電腦可以拿回來的東西。");
        // 要使用者決定的放最上面，不用捲動就看得到
        var asks = found.Settings || found.Changed.Length > 0;
        var adds = found.Characters.Length > 0 || found.New.Length > 0;
        return Kit.Column(12, [
            asks || adds ? null : Kit.Text("這台跟備份一樣，沒有要換掉或補上的。"),
            asks ? Kit.Head("這台已經有、跟備份不一樣的") : null,
            asks ? Kit.Callout("打開的會換成備份的，原本的另外留一份。沒打開的不動。").Muted() : null,
            found.Settings ? Kit.Toggle("助教阿蛇的開關、聲音、外觀", settings, on => Now(() => set(on))) : null,
            .. found.Changed.Select(Tick),
            adds ? Kit.Head("會補上這台沒有的").Space(0, 6, 0, 0) : null,
            Line("人物", found.Characters),
            .. Groups.Select(group => Line(group, [.. found.New.Where(item => item.Group == group).Select(item => item.Name)])),
            Kit.Callout("做到一半的角色、交接和用量紀錄，備份裡有的也會補上。").Muted(),
        ]);
    }
}
