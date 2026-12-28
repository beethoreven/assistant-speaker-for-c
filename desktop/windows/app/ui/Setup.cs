// 從安裝檔裝的 App 第一次打開：把語音助教掛到這台電腦上，選備份放在哪個 GitHub，再把備份拿回來。移除也在這裡。對應 ui/Setup.swift。
// 真正做事的是跟 App 放在一起的程式（backend 資料夾）；開發時建置的 App 沒有附，這裡就什麼都不做。
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text.Json;
using Microsoft.VisualBasic.FileIO;

namespace AssistantSpeakerForCDesktop;

static class Setup
{
    public enum Stage { Locked, Checking, Features, Ask, Working, Place, Connecting, Ready, Listing, Choose, Restoring, Done, Failed }

    /// <summary>終端機版的安裝說明。</summary>
    internal const string Guide = "https://code.claude.com/docs/en/setup";
    internal const string Download = "https://claude.com/download";

    private record Build(string Built)
    {
        [System.Text.Json.Serialization.JsonPropertyName("build")] public string Built { get; init; } = Built;
    }

    private record Installed(string Program, string Build);
    private record Connected(bool Created, string Owner, string[] Repos);

    public static string Program { get; } = Path.Combine(Path.GetDirectoryName(Pipe.Own)!, "backend"); // Python 記下的也是真正的位置
    private static string Python => Path.Combine(Program, ".venv", "Scripts", "python.exe");
    private static readonly string? Now = Read<Build>(Path.Combine(Program, "build.json"))?.Built;
    /// <summary>按過「先不要」的是哪一版；同一版不再跳出來問。</summary>
    private static string Later => Path.Combine(Store.Folder, "setup-later.txt");

    public static Stage Step { get; private set; } = Stage.Ask;
    /// <summary>做完或失敗時，要給使用者看的話。</summary>
    public static string Said { get; private set; } = "";
    /// <summary>這台現在用的是別的地方的程式，例如開發用的 repo。</summary>
    public static string Other { get; private set; } = "";
    /// <summary>沒有能用的 Claude Code：missing 是沒裝，signed_out 是裝了沒登入。鎖住時控制台和對話都不能用，一打開就回到說明。</summary>
    public static string Lock { get; private set; } = "";
    /// <summary>備份裡有什麼可以拿回來，和使用者選了哪些。</summary>
    public static Restorable? Found { get; private set; }
    public static bool Settings { get; set; } = true;
    public static HashSet<string> Replace { get; private set; } = [];
    /// <summary>從哪一台的備份拿回來。</summary>
    private static string chosen = "";
    /// <summary>沒做成時，按「再試一次」要做的事。</summary>
    public static Func<Task> Again { get; private set; } = Install;
    /// <summary>第一次裝：設定完要選功能，再帶到「建模」頁。</summary>
    private static bool fresh;
    private static SetupWindow? window;

    private static T? Read<T>(string place) where T : class
    {
        try { return JsonSerializer.Deserialize<T>(File.ReadAllText(place), Store.Snake); }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException) { return null; }
    }

    private static Installed? Record => Read<Installed>(Path.Combine(Store.Folder, "installed.json"));

    private static bool Same(string a, string b) => string.Equals(Path.TrimEndingDirectorySeparator(a), Path.TrimEndingDirectorySeparator(b), StringComparison.OrdinalIgnoreCase);

    /// <summary>這台用的就是跟這個 App 一起裝的程式。</summary>
    private static bool Mine => Now is not null && Record is { } record && Same(record.Program, Program);
    public static bool CanRemove => Mine;
    /// <summary>附了程式、但還沒設定：設定頁要有地方可以再打開。</summary>
    public static bool Waiting => Now is not null && !Mine;
    public static bool Showing => window is not null;

    private static void Turn(Stage step, string said = "")
    {
        (Step, Said) = (step, said);
        Ui.Refresh();
    }

    private static void Fail(string said, Func<Task> again)
    {
        Again = again;
        Turn(Stage.Failed, said);
    }

    /// <summary>打開 App 時看有沒有能用的 Claude Code、要不要設定。檢查要好幾秒，已經設定好的先打開控制台，不用對著空白等。</summary>
    public static async Task Check(Action ready)
    {
        if (Now is null || Store.Isolated)
        {
            ready();
            return;
        }
        var asks = !Mine && !Postponed();
        if (asks) Open(Stage.Checking);
        else ready();
        if (!await ClaudeWorks()) return;
        if (asks && window is not null) Open();
        else await Renew();
    }

    /// <summary>更新過就直接重做一次設定，不用再問。</summary>
    private static async Task Renew()
    {
        if (Mine && Record?.Build != Now) await Install(true);
    }

    /// <summary>查不出來就放行：只有確定沒裝或沒登入才鎖。</summary>
    private static async Task<bool> ClaudeWorks()
    {
        var said = "";
        try { said = await Run("claude"); }
        catch (Exception error) { App.Log(error); }
        Lock = said is "missing" or "signed_out" ? said : "";
        if (Lock.Length == 0) return true;
        Dashboard.Shown?.Close();
        App.Stage.CloseChat();
        Open(Stage.Locked);
        return false;
    }

    /// <summary>使用者裝好、登入之後按的。</summary>
    public static async Task CheckAgain()
    {
        Turn(Stage.Checking);
        if (!await ClaudeWorks()) return;
        if (Waiting)
        {
            Open();
            return;
        }
        Close();
        Dashboard.Open();
        await Renew();
    }

    /// <summary>鎖住時回傳 true，並把說明拿到最前面。</summary>
    public static bool Refuse()
    {
        if (Lock.Length == 0) return false;
        Open(Step == Stage.Checking ? Stage.Checking : Stage.Locked);
        return true;
    }

    public static void Open() => Open(Stage.Ask);

    public static void Open(Stage first)
    {
        if (Step is not (Stage.Working or Stage.Connecting or Stage.Restoring)) Turn(first);
        Raise();
        if (first != Stage.Ask) return;
        Ui.Run(async () =>
        {
            Other = await Task.Run(Elsewhere);
            Ui.Refresh();
        });
    }

    /// <summary>打開視窗，或把它拿到最前面；做到哪一步、要說的話都不變。</summary>
    private static void Raise()
    {
        if (window is null)
        {
            window = new();
            window.Closed += (_, _) => window = null;
            window.Show();
        }
#if DEBUG
        if (Screenshots.Hidden(window)) return;
#endif
        window.Activate();
    }

    /// <summary>還沒選功能的先去選；都好了就關掉。</summary>
    public static void Next(string note = "")
    {
        if (!fresh)
        {
            Close();
            return;
        }
        fresh = false;
        Turn(Stage.Features, note);
    }

    /// <summary>選好功能了。還沒有人物的帶到「建模」頁。</summary>
    public static async Task Finish()
    {
        Close();
        await Modeling.Refresh();
        if (Modeling.State is { Supported: true, Characters.Length: 0 }) Dashboard.Open(Page.Modeling);
    }

    private static bool Postponed()
    {
        try { return File.ReadAllText(Later).Trim() == Now; }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException) { return false; }
    }

#if DEBUG
    /// <summary>截圖用：直接看某一步的樣子，什麼都不做。</summary>
    public static Window Pretend(Stage stage, string said, string locked = "", Restorable? found = null)
    {
        (Lock, Found) = (locked, found);
        Raise();
        Other = @"D:\code\assistant-speaker-for-c";
        Turn(stage, said);
        return window!;
    }
#endif

    public static void Close() => window?.Close();

    public static void Postpone()
    {
        Store.Write(Later, Now ?? "");
        Close();
    }

    /// <summary>背景服務現在是從哪個資料夾執行的。沒裝過、或就是這個 App 裡的，都是空的。</summary>
    internal static string Elsewhere()
    {
        try
        {
            // 直接問工作排程器。schtasks.exe 的輸出用主控台的字碼頁，路徑有中文會變成亂碼
            dynamic scheduler = Activator.CreateInstance(Type.GetTypeFromProgID("Schedule.Service", true)!)!;
            scheduler.Connect();
            string? place = scheduler.GetFolder(@"\assistant-speaker-for-c").GetTask("dashboard").Definition.Actions[1].WorkingDirectory;
            return string.IsNullOrEmpty(place) || Same(place, Program) ? "" : place;
        }
        catch (Exception error) when (error is COMException or IOException or UnauthorizedAccessException) // 沒有這個工作是 FileNotFoundException
        {
            return "";
        }
    }

    /// <summary>執行一起裝的程式，回傳它說的話。測試時換成假的。</summary>
    internal static Func<string, Task<string>> Run { get; set; } = async command =>
    {
        var done = await Command.Run(Python, ["-m", "assistant_speaker_for_c.app_setup", command], Program, new Dictionary<string, string> { ["PYTHONUTF8"] = "1" });
        return done.Code == 0 ? done.Out : throw new ServiceError(done.All);
    };

    /// <summary>金鑰檔防護的開關。用這台正在用的那一份程式，跟 Claude Code 設定檔裡登記的是同一份。測試時換成假的。</summary>
    internal static Func<string[], Task<string>> Credential { get; set; } = async arguments =>
    {
        var program = Record?.Program ?? Program;
        var done = await Command.Run(Path.Combine(program, ".venv", "Scripts", "python.exe"), ["-m", "assistant_speaker_for_c.credentialctl", .. arguments], program, new Dictionary<string, string> { ["PYTHONUTF8"] = "1" });
        return done.Code == 0 ? done.Out : throw new ServiceError(done.All);
    };

    public static Task Install() => Install(false);

    internal static async Task Install(bool quietly)
    {
        Turn(Stage.Working);
        try
        {
            fresh = await Run("fresh") == "yes" || fresh; // 要在安裝之前問，裝完就不是第一次了；沒裝成再試一次的，還是第一次
            await Run("install");
            if (!await Answers()) throw new ServiceError($"背景服務裝好了，但一直連不上。{Service.Offline} 還是不行的話，重新開機再試一次。");
            await BackupPlace.Refresh();
            var chosen = BackupPlace.State?.Place is not null;
            Turn(chosen ? Stage.Ready : Stage.Place);
            // 從還不能選位置的版本更新上來的，不問的話備份會一直失敗
            if (quietly && !chosen && BackupPlace.State is not null && Service.On("backup")) Open(Stage.Place);
        }
        catch (Exception error)
        {
            Fail((quietly ? "更新後重新設定失敗：" : "") + error.Message, Install);
            if (quietly) Raise(); // 自己開始做的，沒有人在看，要跳出來說
        }
    }

    private static async Task<bool> Answers()
    {
        for (var round = 0; round < 60; round++)
        {
            await Service.Refresh();
            if (Service.Offline is null) return true;
            await Task.Delay(500);
        }
        return false;
    }

    private static string Why(Exception error) => error is ServiceError ? error.Message : $"背景服務沒有回應。（{Service.Explain(error)}）";

    /// <summary>把備份位置定下來。以前備份過的可以接著拿回來，新建的就不用。</summary>
    public static async Task Connect()
    {
        Turn(Stage.Connecting);
        try
        {
            var done = Service.Read<Connected>(await Service.Post("/api/github/connect", new { }));
            await BackupPlace.Refresh();
            await Service.Refresh();
            var note = $"已經在你的 GitHub 建立私人的 {done.Owner}/{string.Join("、", done.Repos)}，之後每天中午自動備份。";
            if (!done.Created) Turn(Stage.Ready);
            else if (fresh) Next(note);
            else Turn(Stage.Done, note);
        }
        catch (Exception error)
        {
            Fail(Why(error), () => { Turn(Stage.Place); return Task.CompletedTask; });
        }
    }

    /// <summary>先列出會新增、會改到什麼，使用者看過才真的拿回來。</summary>
    public static Task List() => List("");

    /// <param name="from">使用者選的那一台，空的是自動選。</param>
    public static async Task List(string from)
    {
        (Settings, Replace, chosen) = (true, [], from);
        Turn(Stage.Listing);
        try
        {
            var found = await Service.Get<Restorable>($"/api/restore?from={Uri.EscapeDataString(from)}");
            if (Step != Stage.Listing) return; // 等的時候又去做別的了
            (Found, chosen) = (found, found.From);
            Turn(Stage.Choose);
        }
        catch (Exception error)
        {
            if (Step == Stage.Listing) Fail(Why(error), () => List(from));
        }
    }

    /// <summary>人物、設定、紀錄和 Claude Code 的設定都從 GitHub 上的備份拿回來。</summary>
    public static async Task Restore()
    {
        Turn(Stage.Restoring);
        try
        {
            await Service.Post("/api/restore", new { settings = Settings, replace = Replace, from = chosen });
        }
        catch (Exception error) // 例如正在備份：那一次的結果不能當成這一次的
        {
            Fail(Why(error), () => List(chosen));
            return;
        }
        await Modeling.Refresh();
        // 背景服務中途停掉的話，就等不到結果了：連續問不到就不等
        for (var lost = 0; Modeling.State?.Backup.Running == true && lost < 30; lost = Modeling.Problem.Length == 0 ? 0 : lost + 1)
        {
            await Task.Delay(1000);
            await Modeling.Refresh();
        }
        if (Modeling.State?.Backup is not { Result.Length: > 0 } backup || Modeling.Problem.Length > 0)
        {
            Fail(Modeling.Problem.Length == 0 ? "沒有拿回來，請再試一次。" : Modeling.Problem, () => List(chosen));
            return;
        }
        if (backup.Ok)
        {
            fresh = false; // 功能照備份裡的，不用再選
            Turn(Stage.Done, backup.Result);
        }
        else
        {
            Fail(backup.Result, () => List(chosen));
        }
        Look.Reload();
        await Service.Refresh();
    }

    /// <summary>從這台電腦移除：先拿掉掛在 Claude Code 和系統上的，資料照使用者選的處理，最後交給解除安裝程式。</summary>
    public static async Task Remove(bool dataToo)
    {
        var uninstaller = Path.Combine(AppContext.BaseDirectory, "unins000.exe");
        try
        {
            if (!File.Exists(uninstaller)) throw new ServiceError("找不到解除安裝程式，請到 Windows 的「設定 → 應用程式」移除。");
            await Run("uninstall");
        }
        catch (Exception error)
        {
            Service.Say($"移除失敗：{error.Message}");
            return;
        }
        App.Quiet();
        if (dataToo) Discard(Store.Folder, () => FileSystem.DeleteDirectory(Store.Folder, UIOption.OnlyErrorDialogs, RecycleOption.SendToRecycleBin), Tell);
        Discard("App 本身，到 Windows 的「設定 → 應用程式」移除", () => Process.Start(new ProcessStartInfo(uninstaller, "/SILENT") { UseShellExecute = true })?.Dispose(), Tell);
        App.Quit();

        // App 馬上就要結束，要用會停住等使用者按的視窗
        static void Tell(string said) => MessageBox.Show(said, "移除語音助教", MessageBoxButton.OK, MessageBoxImage.Warning);
    }

    /// <summary>已經從 Claude Code 拿掉之後，刪掉剩下的一樣東西。沒刪掉不算移除失敗，請使用者自己刪，後面的照樣做。</summary>
    internal static void Discard(string what, Action delete, Action<string> tell)
    {
        try { delete(); }
        catch (Exception error) { tell($"已經從 Claude Code 拿掉了，但是下面的沒刪掉，請自己刪：\n\n{what}\n（{error.Message}）"); }
    }
}

/// <summary>第一次設定的視窗。沒設定好之前功能都是舊的，所以一直放在最前面，不會被控制台或別的程式蓋住。</summary>
sealed class SetupWindow : Window
{
    public SetupWindow()
    {
        Title = "設定語音助教";
        (Width, Height, ResizeMode, Topmost) = (560, 520, ResizeMode.NoResize, true);
        WindowStartupLocation = WindowStartupLocation.CenterScreen;
        Dashboard.Dress(this, 40);
#if DEBUG
        Screenshots.Hidden(this);
#endif
        var body = new DockPanel();
        var head = Kit.Row(12, new Orb { Width = 38, Height = 38 }, Kit.Text("設定語音助教", 22, true)).Space(0, 0, 0, 20);
        var foot = new Live(() => new { Setup.Step, ready = Setup.Step == Setup.Stage.Place && BackupPlace.Ready, BackupPlace.State?.Create, Setup.Found?.Nothing }, () => Kit.Row(10, [Kit.Spacer(), .. Choices()]).Space(0, 16, 14, 0));
        DockPanel.SetDock(head, Dock.Top);
        DockPanel.SetDock(foot, Dock.Bottom);
        body.Sized([head, foot, new ScrollViewer { Content = new Live(() => new { Setup.Step, Setup.Said, Setup.Other, Setup.Lock, Setup.Found }, () => Kit.Column(14, [.. Words()])).Space(0, 0, 14, 4), VerticalScrollBarVisibility = ScrollBarVisibility.Auto, Focusable = false }]);
        Content = new Grid().Sized([body.Space(30, 34, 16, 26), Dashboard.Buttons(this, false)]);
    }

    private static IEnumerable<UIElement?> Words()
    {
        static UIElement Point(string icon, string text) => Kit.Row(12, Kit.Glyph(icon, 16, "Shade").Wide(22).Top().Space(0, 2, 0, 0), Kit.Text(text).Fill());
        switch (Setup.Step)
        {
            case Setup.Stage.Locked:
                foreach (var part in Locked(Setup.Lock == "missing")) yield return part;
                break;
            case Setup.Stage.Checking:
                yield return Kit.Waiting("正在檢查 Claude Code…");
                break;
            case Setup.Stage.Features:
                foreach (var part in Features()) yield return part;
                break;
            case Setup.Stage.Place:
                yield return PlaceView.Build();
                break;
            case Setup.Stage.Connecting:
                yield return Kit.Waiting("正在準備你的備份位置…");
                break;
            case Setup.Stage.Listing:
                yield return Kit.Waiting("正在看備份裡有什麼…");
                break;
            case Setup.Stage.Choose:
                yield return RestoreList.Build(Setup.Found!, () => Setup.Settings, on => Setup.Settings = on, Setup.Replace, from => Ui.Run(() => Setup.List(from)));
                break;
            case Setup.Stage.Ask:
                yield return Kit.Text("按下「開始設定」之後，會在這台電腦上做這幾件事：");
                yield return Kit.Column(11, Point(Sign.Puzzle, "把語音助教的 skill 連結到 Claude Code"), Point(Sign.Link, "在 Claude Code 的全域設定加上三個 hook，原本的設定檔會先備份"),
                    Point(Sign.Cogs, "裝好背景服務，登入時自動啟動"), Point(Sign.Drive, "裝好每天中午的備份排程，要打開開關才會真的備份"));
                if (Setup.Other.Length > 0) yield return Kit.Callout($"這台現在用的是 {Setup.Other}，設定後會改用這個 App 裡的。").Muted();
                break;
            case Setup.Stage.Working:
                yield return Kit.Waiting("正在設定，大約要半分鐘…");
                break;
            case Setup.Stage.Ready:
                yield return Kit.Label("設定好了，重新打開 Claude 之後生效。", Sign.Done, "Good");
                yield return Kit.Text("以前備份過的話，可以一次拿回來：人物、語音助教的設定和紀錄，還有自己寫的 skill、全域 CLAUDE.md 和 Claude 的記憶。會先列出來給你看，再決定要不要做。");
                yield return Kit.Callout("微軟語音、Claude API 和 Hugging Face 的金鑰沒有備份，不在這台的話要重新填。看起來有金鑰的檔案也沒有備份。").Muted();
                break;
            case Setup.Stage.Restoring:
                yield return Kit.Waiting("正在從 GitHub 拿回來。要重新下載本機聲音的話會久一點…");
                break;
            case Setup.Stage.Done:
                yield return Kit.Label("完成了", Sign.Done, "Good");
                yield return Kit.Copyable(Setup.Said, 14);
                break;
            default:
                yield return Kit.Warn("沒有成功");
                yield return Kit.Copyable(Setup.Said);
                break;
        }
    }

    private static IEnumerable<UIElement?> Locked(bool missing)
    {
        yield return Kit.Row(10, Kit.Glyph(Sign.Lock, 16, "Shade"), Kit.Head(missing ? "這台還沒有 Claude Code" : "Claude Code 還沒有登入").Fill());
        yield return Kit.Text("語音助教要跟 Claude Code 一起用，只有 Claude 的聊天不行。弄好之前，這裡的功能都不能用。").Muted();
        if (missing)
        {
            yield return Kit.Text("下面兩種挑一種就好：");
            yield return Kit.Text("1. 桌面版：安裝 Claude，登入之後打開「Code」頁，隨便說一句話。");
            yield return Kit.Words("下載 Claude 桌面版", () => Ui.Browse(Setup.Download));
            yield return Kit.Text("2. 終端機：照官方說明安裝，打開 PowerShell 輸入 claude，照畫面登入。");
            yield return Kit.Words("Claude Code 安裝說明", () => Ui.Browse(Setup.Guide));
            yield break;
        }
        yield return Kit.Text("1. 打開 PowerShell，輸入 claude auth login，照畫面在瀏覽器登入。");
        yield return Kit.Text("2. 只用桌面版的話，打開 Claude 登入，到「Code」頁隨便說一句話。");
    }

    private static IEnumerable<UIElement?> Features()
    {
        if (Setup.Said.Length > 0) yield return Kit.Label(Setup.Said, Sign.Done, "Good");
        yield return Kit.Head("你的專案放在哪個資料夾？");
        yield return CodebasePicker.Build();
        yield return Kit.Head("還想用哪些功能？").Space(0, 4, 0, 0);
        yield return Kit.Callout("小助手已經開好了。下面的要用再開，之後在「總覽」隨時可以改。").Muted();
        yield return FeatureRow.List(f => f.Tab == "overview" && f.Parent.Length == 0, rows => Kit.Column(16, [.. rows]), f => f.Key == "backup" && BackupPlace.State?.Place is null);
        yield return new Live(() => Service.Toast, () => Service.Toast.Length == 0 ? null : Kit.Callout(Service.Toast).Ink("Shade"));
    }

    private static IEnumerable<UIElement> Choices()
    {
        static Button Pill(string name, Func<Task> act) => new Button { Content = name, Style = (Style)Kit.Styles["Pill"] }.Busy(act);
        static Button Go(string name, Func<Task> act) => Kit.Main(name, () => Ui.Run(act));
        return Setup.Step switch
        {
            Setup.Stage.Ask => [Kit.Button("先不要", Setup.Postpone), Go("開始設定", Setup.Install)],
            Setup.Stage.Locked => [Go("再檢查一次", Setup.CheckAgain)],
            Setup.Stage.Features => [Go("開始使用", Setup.Finish)],
            Setup.Stage.Place when BackupPlace.Ready => [Kit.Button("先不要備份", () => Setup.Next()), Go(BackupPlace.State!.Create ? "建立並開始備份" : "用這個", Setup.Connect)],
            Setup.Stage.Place => [Kit.Button("先不要備份", () => Setup.Next())],
            Setup.Stage.Ready => [Kit.Button("不用，直接開始", () => Setup.Next()), Go("從備份拿回來", Setup.List)],
            Setup.Stage.Choose => [Kit.Button("不用", () => Setup.Next()), Go("拿回來", Setup.Restore).With(b => b.IsEnabled = !Setup.Found!.Nothing)],
            Setup.Stage.Done => [Kit.Main("完成", () => Setup.Next())],
            Setup.Stage.Failed => [Kit.Button("關閉", Setup.Close), Pill("再試一次", Setup.Again)],
            _ => [],
        };
    }
}
