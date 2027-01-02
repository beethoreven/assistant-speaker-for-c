// 控制台視窗：總覽、Skill、用量、互動、建模、設定。對應 ui/Dashboard.swift。
using System.ComponentModel;
using System.Text.Json;
using System.Windows.Input;
using System.Windows.Media.Animation;
using System.Windows.Shell;

namespace AssistantSpeakerForCDesktop;

enum Page { Overview, Skills, Usage, Interaction, Modeling, Settings }

sealed class Dashboard : Window
{
    private static readonly (Page Page, string Name, string Icon)[] Pages =
    [
        (Page.Overview, "總覽", Sign.Grid), (Page.Skills, "Skill", Sign.Puzzle), (Page.Usage, "用量", Sign.Chart),
        (Page.Interaction, "互動", Sign.Chat), (Page.Modeling, "建模", Sign.AddPerson), (Page.Settings, "設定", Sign.Gear),
    ];

    private record Frame(double Left, double Top, double Width, double Height, bool Full);

    private static string Place => Path.Combine(Store.Folder, "desktop-window.json");
    private static Page page = Page.Overview;
    private static TaskCompletionSource waking = new();
    public static Dashboard? Shown { get; private set; }
    /// <summary>有沒有人可能在看：沒打開、縮到最小都不算。</summary>
    public static bool Seen => Shown is { WindowState: not WindowState.Minimized };

    private readonly ContentControl body = new() { Focusable = false };
    private readonly Grid over = new();
    private Action? closeSheet;
    private bool closed;

    /// <summary>打開控制台；已經開著就拉到前面。</summary>
    public static void Open(Page? to = null)
    {
        if (Setup.Refuse()) return;
        if (to is { } wanted) page = wanted;
        if (Shown is null)
        {
            Shown = new();
            Shown.Show();
        }
        else if (to is not null)
        {
            Shown.Turn(page);
        }
#if DEBUG
        if (Screenshots.Hidden(Shown)) return;
#endif
        if (Shown.WindowState == WindowState.Minimized) Shown.WindowState = WindowState.Normal;
        if (Shown.Activate() && Shown.IsActive) return;
        (Shown.Topmost, Shown.Topmost) = (true, false); // 別的程式叫我們打開時，系統不一定讓我們拿走鍵盤，至少要出現在最前面
    }

    private Dashboard()
    {
        Title = "語音助教";
        WindowStartupLocation = WindowStartupLocation.CenterScreen;
        Dress(this, 34);
        Remember();

        var side = new Border { Width = 200, BorderThickness = new(0, 0, 1, 0), Child = Sidebar() }.Use(BackgroundProperty, "Sidebar").Use(BorderBrushProperty, "Line");
        var main = new DockPanel();
        var bar = Offline();
        DockPanel.SetDock(bar, Dock.Top);
        main.Children.Add(bar);
        main.Children.Add(body);
        var split = new DockPanel();
        DockPanel.SetDock(side, Dock.Left);
        split.Children.Add(side);
        split.Children.Add(new Border { Child = main, Padding = new(0, 34, 0, 0) });
        var whole = new Grid();
        whole.Sized([split, over, Toast(), Buttons(this)]);
        Content = whole;
        // 放到最大時，Windows 會讓視窗超出螢幕一點，內容要縮回來
        StateChanged += (_, _) => whole.Margin = new(WindowState == WindowState.Maximized ? 8 : 0);
        StateChanged += (_, _) => { if (Seen) Wake(); };
        PreviewKeyDown += (_, e) => { if (e.Key == Key.Escape && closeSheet is { } close) { e.Handled = true; close(); } };
        Turn(page);
        Watch();
#if DEBUG
        Screenshots.Hidden(this);
#endif
    }

#if DEBUG
    public FrameworkElement Whole => (FrameworkElement)Content;
    /// <summary>這一頁從頭到尾的內容，不只看得到的那一段。</summary>
    public FrameworkElement? Scrolled => ((body.Content as Grid)?.Children.OfType<ScrollViewer>().FirstOrDefault())?.Content as FrameworkElement;
#endif

    /// <summary>自己畫標題列。高度是可以拖著移動視窗的範圍。</summary>
    public static void Dress(Window window, double bar)
    {
        window.FontFamily = new(Kit.Letters);
        window.FontSize = 14;
        window.UseLayoutRounding = true;
        TextOptions.SetTextFormattingMode(window, TextFormattingMode.Display);
        window.SetResourceReference(ForegroundProperty, "Text");
        window.SetResourceReference(BackgroundProperty, "Page");
        window.Icon = System.Windows.Media.Imaging.BitmapFrame.Create(new Uri("pack://application:,,,/assistant-speaker-for-c-desktop;component/icon.ico"));
        WindowChrome.SetWindowChrome(window, new() { CaptionHeight = bar, ResizeBorderThickness = new(6), GlassFrameThickness = new(0, 0, 0, 1), UseAeroCaptionButtons = false });
    }

    /// <summary>右上角的縮小、放大、關閉。</summary>
    public static UIElement Buttons(Window window, bool sizes = true)
    {
        Button Part(string icon, string name, Action act, string tag = "") => new Button { Content = icon, Tag = tag, Style = (Style)Kit.Styles["Caption"] }
            .Named(name).With(b => { b.Click += (_, _) => act(); WindowChrome.SetIsHitTestVisibleInChrome(b, true); });
        var full = Part("\uE922", "放到最大", () => window.WindowState = window.WindowState == WindowState.Maximized ? WindowState.Normal : WindowState.Maximized);
        window.StateChanged += (_, _) => full.Content = window.WindowState == WindowState.Maximized ? "\uE923" : "\uE922";
        var row = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right, VerticalAlignment = VerticalAlignment.Top };
        if (sizes) row.Sized([Part("\uE921", "縮到最小", () => window.WindowState = WindowState.Minimized), full]);
        return row.Sized([Part("\uE8BB", "關閉", window.Close, "close")]);
    }

    private UIElement Sidebar()
    {
        var list = Kit.Column(5, Kit.Row(10, new Orb { Width = 30, Height = 30 }, Kit.Column(0, Kit.Text("語音助教", 16, true), Kit.Small($"版本 {App.State.Version}").Muted())).Space(8, 22, 8, 18));
        foreach (var (target, name, icon) in Pages)
        {
            list.Children.Add(new Live(() => new { on = page == target, shown = Has(target) }, () =>
            {
                if (!Has(target)) return null;
                var on = page == target;
                var words = Kit.Text(name, 14, on).Ink(on ? "OnAccent" : "Muted");
                var row = new Border { Height = 40, Padding = new(13, 0, 13, 1), Child = Kit.Row(12, Kit.Glyph(icon, 16, on ? "OnAccent" : "Muted").Wide(20), words) }.Use(Border.CornerRadiusProperty, "SmallRadius");
                if (on) row.Use(Border.BackgroundProperty, "Accent").Use(EffectProperty, "Halo");
                else row.Background = Brushes.Transparent;
                return Kit.Plain(row, () => Turn(target)).Named(name);
            }));
        }
        return list.Space(12, 0, 12, 18).Follow(_ => { if (!Has(page)) Turn(Page.Overview); });
    }

    /// <summary>用量紀錄關著，就沒有用量頁。</summary>
    private static bool Has(Page one) => one != Page.Usage || Service.On("usage");

    // 只有說明會跟著變：連按鈕一起重建的話，重新啟動到一半又可以按了
    private static UIElement Offline() => new Live(() => Service.Offline is null, () => Service.Offline is null ? null
        : new Border { Padding = new(26, 11, 20, 11), Child = Kit.Row(10, Kit.Glyph(Sign.Warning, 15, "Warn"), Kit.Say(() => Service.Offline ?? "", 13).Fill(), new Button { Content = "重新啟動背景服務", Style = (Style)Kit.Styles["Pill"] }.Busy(Service.Restart)) }
            .Use(Border.BackgroundProperty, "WarnSoft"));

    private static UIElement Toast()
    {
        var words = new TextBlock { FontSize = 13, FontWeight = FontWeights.SemiBold, TextWrapping = TextWrapping.Wrap }.Ink("OnAccent");
        var pill = new Border { Child = words, CornerRadius = new(19), Padding = new(20, 9, 20, 11), MaxWidth = 620, Margin = new(0, 0, 0, 22), VerticalAlignment = VerticalAlignment.Bottom, HorizontalAlignment = HorizontalAlignment.Center, IsHitTestVisible = false, Opacity = 0 }
            .Use(Border.BackgroundProperty, "Accent");
        return pill.Follow(p =>
        {
            var show = Service.Toast.Length > 0;
            if (show) words.Text = Service.Toast; // 消失的時候字還留著，跟著一起淡掉
            p.BeginAnimation(OpacityProperty, new DoubleAnimation(show ? 1 : 0, TimeSpan.FromMilliseconds(180)));
        });
    }

    /// <summary>換頁。每次都是新的一頁，打開才讀資料。</summary>
    public void Turn(Page to)
    {
        page = to;
        closeSheet?.Invoke();
        body.Content = to switch
        {
            Page.Overview => OverviewPage.Build(),
            Page.Skills => SkillsPage.Build(),
            Page.Usage => UsagePage.Build(),
            Page.Interaction => InteractionPage.Build(),
            Page.Modeling => ModelingPage.Build(),
            _ => SettingsPage.Build(),
        };
        Ui.Refresh();
        Wake();
    }

    /// <summary>蓋在這個視窗上面的一張面板，按 Esc 或背景會關掉。</summary>
    public static void Sheet(UIElement content, double width, double height = double.NaN, Action? closing = null)
    {
        if (Shown is not { } window) return;
        window.closeSheet?.Invoke();
        var card = Kit.Surface(content, 0);
        (card.Width, card.HorizontalAlignment, card.Margin) = (width, HorizontalAlignment.Center, new(20));
        // 指定高度的就用那麼高，視窗比較矮時跟著縮，不會切掉上下的按鈕
        (card.MaxHeight, card.VerticalAlignment) = double.IsNaN(height) ? (640, VerticalAlignment.Center) : (height, VerticalAlignment.Stretch);
        var shade = new Border { Background = Tone.Brush(0, 0.42) };
        shade.MouseLeftButtonDown += (_, _) => Dismiss();
        KeyboardNavigation.SetTabNavigation(window.over, KeyboardNavigationMode.Cycle);
        window.closeSheet = () =>
        {
            window.over.Children.Clear();
            window.closeSheet = null;
            closing?.Invoke();
        };
        window.over.Sized([shade, card]);
        window.over.BeginAnimation(OpacityProperty, new DoubleAnimation(0, 1, TimeSpan.FromMilliseconds(130)));
        card.Loaded += (_, _) => card.MoveFocus(new(FocusNavigationDirection.First));
    }

    public static void Dismiss() => Shown?.closeSheet?.Invoke();

    /// <summary>要使用者確認的事。每個選項是名稱、是不是危險的動作、要做什麼。</summary>
    public static void Ask(string title, string message, params (string Name, bool Danger, Func<Task> Act)[] choices)
    {
        Sheet(Kit.Column(12, [Kit.Head(title), Kit.Callout(message).Muted(), new FrameworkElement { Height = 2 }, .. choices.Select(Choice), Wide(Kit.Button("取消", Dismiss))]).Space(22, 20, 22, 22), 400);

        UIElement Choice((string Name, bool Danger, Func<Task> Act) choice)
        {
            void Pick()
            {
                Dismiss();
                Ui.Run(choice.Act);
            }
            return Wide(choice.Danger ? Kit.Danger(choice.Name, Pick) : Kit.Main(choice.Name, Pick));
        }
    }

    /// <summary>小面板裡的按鈕：一顆一排，跟面板一樣寬。</summary>
    public static Button Wide(Button button) => button.With(b => { b.HorizontalAlignment = HorizontalAlignment.Stretch; b.Height = 36; });

    /// <summary>多久更新一次（秒）：說話、備份中每秒；沒在看，或停在用不到這些資料的頁就放慢。連不上時照常試，恢復了才看得到。</summary>
    internal static int Pace(bool busy, bool seen, Page page, bool offline) => busy ? 1 : seen && (offline || page is Page.Overview or Page.Interaction) ? 5 : 60;

    /// <summary>該不該重新看各專案有沒有改過。要比對每個專案，所以一分鐘一次，沒在看、正在備份時不看。</summary>
    internal static bool Due(long elapsed, bool running, bool seen) => seen && !running && elapsed >= 60_000;

    /// <summary>等到下次該更新的時候。換頁、從縮小回來時會提早結束，視窗關掉也是。</summary>
    public static Task Rest(int seconds) => Task.WhenAny(waking.Task, Task.Delay(TimeSpan.FromSeconds(seconds)));

    internal static void Wake()
    {
        var resting = waking;
        waking = new();
        resting.SetResult();
    }

    /// <summary>視窗開著才更新。</summary>
    private async void Watch()
    {
        App.Browse();
        await Service.Refresh();
        await Service.CheckProjects();
        var (backing, looked) = (false, Environment.TickCount64);
        while (!closed)
        {
            if ((backing && !Service.BackingUp) || Due(Environment.TickCount64 - looked, Service.BackingUp, Seen)) // 剛備份完就重新看一次；視窗一直開著，也要看得到後來的改動
            {
                await Service.CheckProjects();
                looked = Environment.TickCount64;
            }
            backing = Service.BackingUp;
            await Rest(Pace(Service.BackingUp || Service.Speaking, Seen, page, Service.Offline is not null));
            if (!closed) await Service.Refresh();
        }
    }

    // 上次的大小和位置。螢幕換過、那個位置已經看不到時，就回到螢幕中間。放在中間的不能比螢幕高，不然標題列會在螢幕外面，拖不動也關不掉
    private void Remember()
    {
        var area = SystemParameters.WorkArea;
        (MinWidth, MinHeight) = (Math.Min(900, area.Width), Math.Min(580, area.Height));
        (Width, Height) = (Math.Min(1100, area.Width), Math.Min(760, area.Height));
        try
        {
            if (JsonSerializer.Deserialize<Frame>(File.ReadAllText(Place)) is not { } frame) return;
            var screen = new Rect(SystemParameters.VirtualScreenLeft, SystemParameters.VirtualScreenTop, SystemParameters.VirtualScreenWidth, SystemParameters.VirtualScreenHeight);
            var seen = screen.Contains(new Rect(frame.Left + 60, frame.Top, 120, 40));
            var most = seen ? screen : area;
            (Width, Height) = (Math.Clamp(frame.Width, MinWidth, most.Width), Math.Clamp(frame.Height, MinHeight, most.Height));
            if (seen)
            {
                WindowStartupLocation = WindowStartupLocation.Manual;
                (Left, Top) = (frame.Left, frame.Top);
            }
            if (frame.Full) WindowState = WindowState.Maximized;
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException or ArgumentException) { }
    }

    protected override void OnClosing(CancelEventArgs e)
    {
        base.OnClosing(e);
        var bounds = RestoreBounds;
        if (bounds.IsEmpty) return;
        try { Store.Write(Place, JsonSerializer.Serialize(new Frame(bounds.Left, bounds.Top, bounds.Width, bounds.Height, WindowState == WindowState.Maximized))); }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException) { App.Log(error); } // 記不住位置也要關得掉
    }

    /// <summary>關掉就整個放掉，沒在看的時候不佔記憶體，也不再更新。</summary>
    protected override void OnClosed(EventArgs e)
    {
        base.OnClosed(e);
        closed = true;
        closeSheet?.Invoke(); // 面板跟著視窗一起關，它的收尾也要做
        Content = null;
        Shown = null;
        Wake();
    }
}

static class FeatureRow
{
    private static readonly Dictionary<string, string> Icons = new()
    {
        ["langcheck"] = Sign.Language, ["handoff"] = Sign.Sync, ["speak"] = Sign.Speaker, ["step_announce"] = Sign.List, ["avatar_chat"] = Sign.Message,
        ["avatar"] = Sign.Person, ["backup"] = Sign.Drive, ["global_backup"] = Sign.Clock, ["records_backup"] = Sign.Document, ["usage"] = Sign.Chart, ["token_weekly"] = Sign.Calendar, ["auto_block_credential"] = Sign.Lock,
    };

    private static Feature? Now(string key) => Service.State?.Features.FirstOrDefault(f => f.Key == key);

    private static UIElement Build(Feature feature, int depth, bool blocked)
    {
        var what = (feature.Locked.Length == 0 ? "" : $"要先打開「{feature.Locked}」。") + feature.What
            + (feature.Skills.Length == 0 ? "" : $"。連同 {string.Join("、", feature.Skills.Select(s => $"/{s}"))} 一起開關");
        var label = Kit.Row(12, Kit.Badge(Icons.GetValueOrDefault(feature.Key, Sign.Gear), feature.On), Kit.Column(2, Kit.Text(feature.Name).With(t => t.FontWeight = FontWeights.Medium), Kit.Caption(what).Muted()).Fill());
        var toggle = Kit.Toggle(label, () => Now(feature.Key)?.On == true,
            async on =>
            {
                if (feature.IsGuard && !on)
                {
                    await Service.Credential("off");
                    return;
                }
                await Service.Act("/api/feature", new { key = feature.Key, on }, $"{feature.Name}已{(on ? "開啟" : "關閉")}{(feature.IsGuard ? "。已經開著的對話如果沒有生效，重開一次。" : "")}");
                App.Browse(); // 「跟人物對話」開或關，人物旁邊的對話框要跟著變
                if (feature.Key == "backup") await Service.CheckProjects();
            }).Named(feature.Name);
        toggle.IsEnabled = feature.Locked.Length == 0 && !blocked;
        toggle.Tip(feature.LastRun is { } time ? $"上次執行 {Show.Ago(time)}" : "還沒執行過");
        toggle.Space(22 * depth, 0, 0, 0);
        return feature.IsGuard && feature.On ? Kit.Column(8, toggle, Timer(feature.OpenUntil ?? 0)) : toggle;
    }

    /// <summary>金鑰檔防護開著時，開關下面那一列：暫時開放多久，或開放到幾點。</summary>
    private static UIElement Timer(double until)
    {
        if (until > 0)
            return Kit.Row(8, Kit.Callout($"暫時開放到 {Show.Moment(until)}，Claude 要打開金鑰檔時會先問你。").Ink("Warn").Fill(), Kit.Button("提早結束", () => { }).Busy(() => Service.Credential("close"))).Space(48, 0, 0, 0);
        var unit = "m";
        var time = Kit.Field("時間", "60").Wide(56);
        var open = Kit.Button("暫時開放", () => { }).Busy(() => Service.Credential("open", time.Text.Trim() + unit));
        time.Enter(() => Ui.Run(() => Service.Credential("open", time.Text.Trim() + unit)));
        return Kit.Row(8, time, Kit.Segments([new("m", "分鐘"), new("h", "小時")], unit, picked => unit = picked), open).Left().Space(48, 0, 0, 0);
    }

    /// <summary>同一頁的開關，資料變了才重畫。屬於別的功能底下的，縮排接在它下面。blocked 是現在還不能打開的。</summary>
    public static UIElement List(Func<Feature, bool> wanted, Func<IEnumerable<UIElement>, UIElement> lay, Func<Feature, bool>? blocked = null) =>
        new Live(() => Service.State?.Features.Where(wanted).Select(f => new { row = f with { LastRun = null }, blocked = blocked?.Invoke(f) }), () =>
    {
        var all = (Service.State?.Features ?? []).Where(wanted).ToArray();
        IEnumerable<UIElement> Family(Feature top, int depth) => [Build(top, depth, blocked?.Invoke(top) == true), .. all.Where(f => f.Parent == top.Key).SelectMany(f => Family(f, depth + 1))];
        return lay(all.Where(f => all.All(p => p.Key != f.Parent)).Select(top => Kit.Column(16, [.. Family(top, 0)])));
    });
}

// MARK: - 總覽

static class OverviewPage
{
    private static bool Backs => Service.On("backup");
    private static bool Hands => Service.On("handoff");
    private static IEnumerable<string> ChangedProjects => Backs ? Service.Check?.Projects.Where(p => p.State == "changed").Select(p => p.Name) ?? [] : [];

    public static UIElement Build() => Kit.Board("總覽", Summary, null, new Live(() => Service.State is null, () => Service.State is null ? Kit.Waiting("讀取中") : Body()));

    private static string Summary()
    {
        if (Service.State is not { } state) return "讀取中";
        var problems = new List<string>();
        if (state.Errors.Length > 0) problems.Add($"{state.Errors.Length} 筆錯誤");
        if (Backs && state.Backup.Last.Length > 0 && !state.Backup.Ok) problems.Add("上次備份沒有成功");
        if (ChangedProjects.Count() is > 0 and var count) problems.Add($"{count} 個專案改過還沒備份");
        return problems.Count == 0 ? "一切正常" : "要注意：" + string.Join("、", problems);
    }

    private static UIElement Body()
    {
        return Kit.Column(16,
            Numbers(),
            new Live(() => Service.State!.Errors, () => Service.State!.Errors.Length == 0 ? null : Kit.Card("最近一天的錯誤", "", null, [.. Service.State.Errors.Select(e => Kit.Copyable(e, 12, true))])),
            Kit.Card("功能開關", "會自己執行的功能。說話和人物的開關在「互動」。", null, FeatureRow.List(f => f.Tab == "overview", rows => new Tiles { Least = 310, Gap = 24 }.Sized(rows))),
            new Live(() => new { Backs, Hands }, () => Backs || Hands ? Kit.Row(16, // 左右各自往下排，長短不同也不會空一塊
                Backs ? Kit.Column(16, Global(), Projects()).Fill().Top() : null, Hands ? Kit.Column(16, Todos(), Today()).Fill().Top() : null) : null));
    }

    private static UIElement Numbers() => new Live(
        () => new { Backs, Hands, on = Service.State!.Features.Select(f => f.On), Service.CheckProblem, last = Show.Ago(LastBackup), ok = Service.State.Backup.Ok, projects = Service.Check?.Projects.Select(p => p.State), todos = Service.State.Todos.Sum(g => g.Items.Length) },
        () =>
        {
            var state = Service.State!;
            var changed = ChangedProjects.Count();
            return new Tiles { Columns = Backs && Hands ? 4 : 3, Gap = 14 }.Sized([
                Kit.Tile(Sign.Power, "開著的功能", $"{state.Features.Count(f => f.On)} / {state.Features.Length}"),
                .. Backs ? new[]
                {
                    Kit.Tile(Sign.Drive, "全域備份", Show.Ago(LastBackup), alert: state.Backup.Last.Length > 0 && !state.Backup.Ok),
                    Kit.Tile(Sign.Folder, "專案備份", Service.Check is null ? Service.CheckProblem.Length == 0 ? "檢查中" : "沒查到" : changed == 0 ? "都是最新" : $"{changed} 個有改動", alert: changed > 0),
                } : [],
                .. Hands ? new[] { Kit.Tile(Sign.Tasks, "待辦", $"{state.Todos.Sum(g => g.Items.Length)} 項") } : [],
            ]);
        });

    private static double? LastBackup => Service.State?.Features.FirstOrDefault(f => f.Key == "global_backup")?.LastRun;

    /// <summary>開關關著的話，排程有裝也不會備份。</summary>
    internal static string Daily(bool on, bool scheduled) => !on ? "每天的自動備份沒有打開，要用的話到上面的「功能開關」打開「全域備份」。"
        : scheduled ? "每天中午 12:00 自動備份，有變更才推上 GitHub。" : "還沒設定每天的自動備份。";

    private static UIElement Global() => new Live(() => { var b = Service.State!.Backup; return new { on = Service.On("global_backup"), b.Last, b.Ok, b.Scheduled, b.Skipped, b.Job }; }, () =>
    {
        var backup = Service.State!.Backup;
        return Kit.Card("全域備份", Daily(Service.On("global_backup"), backup.Scheduled),
            Kit.Button("立刻備份", () => Ui.Run(() => Service.Act("/api/backup", new { what = "global" }, "開始備份全域設定"))).With(b => b.IsEnabled = !backup.Job.Running),
            Kit.Label(backup.Last.Length == 0 ? "還沒備份過。" : backup.Last, backup.Ok ? Sign.Done : Sign.Warning, backup.Ok ? "Good" : "Warn"),
            backup.Job.Running ? Kit.Waiting($"正在備份：{backup.Job.What}") : backup.Job.Result.Length > 0 ? Kit.Copyable(backup.Job.Result) : null,
            backup.Skipped.Length == 0 ? null : Kit.Fold("backup-skipped", Kit.Callout($"{backup.Skipped.Length} 個檔案因為疑似祕密或本機資訊沒有備份"),
                () => Kit.Column(4, [.. backup.Skipped.Select(s => Kit.Copyable(s, 12))])));
    });

    private static UIElement Projects()
    {
        var names = Kit.Field("其他專案名稱，用空白分隔");
        void Send()
        {
            var list = names.Text.Split([' ', '\t', '\r', '\n', ',', '，', '、', '\u3000'], StringSplitOptions.RemoveEmptyEntries);
            if (list.Length == 0 || Service.BackingUp) return;
            names.Text = "";
            Back(list);
        }
        var send = Kit.Button("備份", Send).Unless(() => Service.BackingUp);
        return Kit.Card("", "", null,
            new Live(() => new { Service.State!.Backup.Projects, Service.BackingUp, Service.Check, Service.CheckProblem, now = Show.Ago(Service.State.Backup.Projects.Max(p => p.Time)) }, () =>
            {
                var changed = ChangedProjects.ToArray();
                var all = Service.State!.Backup.Projects;
                var fine = all.Where(p => Found(p)?.State == "same").ToArray();
                return Kit.Column(14, [
                    Kit.Row(8, Kit.Column(3, Kit.Head("專案備份"), Kit.Caption(Service.Check is { } check ? $"剛才檢查過 {check.Projects.Length} 個專案，花了 {check.Seconds:0.0} 秒。"
                        : Service.CheckProblem.Length == 0 ? "正在檢查有沒有改動。" : $"沒查到有沒有改動（{Service.CheckProblem}），等一下會再查。").Muted()).Fill().Top(),
                        changed.Length == 0 ? null : Kit.Main($"備份有改動的 {changed.Length} 個", () => Back(changed)).With(b => b.IsEnabled = !Service.BackingUp).Top()),
                    Kit.Caption("備份的是 CLAUDE.md、自己寫的 skill 和 hook；沒有用 git 的專案，整個資料夾都會備份。").Muted(),
                    .. all.Except(fine).Select(Line), // 要處理的才攤開
                    fine.Length == 0 ? null : Kit.Fold("backup-fine", Kit.Label($"{fine.Length} 個都是最新的", Sign.Done, "Good"), () => Kit.Column(10, [.. fine.Select(Line)])),
                ]);
            }),
            Kit.Row(8, names.Enter(Send).Fill(), send));
    }

    private static BackupCheck.Item? Found(Backup.Project project) => Service.Check?.Projects.FirstOrDefault(p => p.Name == project.Name);

    private static UIElement Line(Backup.Project project)
    {
        var check = Found(project);
        var changed = check?.State == "changed";
        var says = check?.State switch
        {
            "changed" => $"有改動：{string.Join("、", check.Files)}",
            "gone" => "找不到這個專案資料夾",
            "same" => $"最新，上次備份 {Show.Ago(project.Time)}",
            _ => $"上次備份 {Show.Ago(project.Time)}",
        };
        var dot = new System.Windows.Shapes.Ellipse { Width = 8, Height = 8 }.Use(System.Windows.Shapes.Shape.FillProperty, changed ? "Warn" : check?.State == "same" ? "Good" : "Muted");
        return Kit.Row(10, dot, Kit.Column(1, Kit.Callout(project.Name).One().With(t => t.FontWeight = FontWeights.SemiBold), Kit.Caption(says).One().Ink(changed ? "Warn" : "Muted").Tip(says)).Fill(),
            changed ? Kit.Button("備份", () => Back([project.Name])).With(b => b.IsEnabled = !Service.BackingUp) : null);
    }

    private static void Back(string[] names) => Ui.Run(() => Service.Act("/api/backup", new { what = "projects", names }, $"開始備份 {string.Join("、", names)}"));

    private static UIElement Todos() => new Live(() => Service.State!.Todos, () => Kit.Card("待辦", "", null,
        [Service.State!.Todos.Length == 0 ? Kit.Text("沒有待辦，全部清空了。").Muted() : null, .. Service.State.Todos.SelectMany(Group)]));

    private static IEnumerable<UIElement> Group(TodoGroup group)
    {
        yield return Kit.Caption(group.Project).Muted().With(t => t.FontWeight = FontWeights.SemiBold);
        for (var at = 0; at < group.Items.Length; at++)
        {
            var (index, text) = (at, group.Items[at]);
            var ring = new System.Windows.Shapes.Ellipse { Width = 16, Height = 16, StrokeThickness = 1.6, Fill = Brushes.Transparent }.Use(System.Windows.Shapes.Shape.StrokeProperty, "Muted");
            yield return Kit.Row(10, Kit.Plain(ring, () => Dashboard.Ask("把這項標記完成？", text.Length > 160 ? text[..160] + "…" : text,
                    ("標記完成", false, () => Service.Act("/api/todo/done", new { folder = group.Folder, index, text }, "已標記完成")))).Tip("標記完成").Named($"標記完成：{text}").Top().Space(0, 2, 0, 0),
                Kit.Callout(text).Lines(4).Tip(text).Fill());
        }
    }

    private static UIElement Today() => new Live(() => new { Service.State!.Today, now = Service.State.Today.Select(t => Show.Ago(t.Time)) }, () => Kit.Card("今天的工作", "", null,
        [Service.State!.Today.Length == 0 ? Kit.Text("今天還沒有工作紀錄。").Muted() : null, .. Service.State.Today.Reverse().Select(item => Kit.Column(3,
            Kit.Row(8, Kit.Callout(item.Project).One().With(t => t.FontWeight = FontWeights.SemiBold).Fill(), Kit.Caption(Show.Ago(item.Time)).Muted()),
            item.Summary.Length == 0 ? null : Kit.Caption(item.Summary).Muted().Lines(3).Tip(item.Summary)))]));
}
