// App 的主流程：把通道、人物、對話和介面接在一起，全部在主執行緒上。對應 src/mac/mod.rs。
using System.Diagnostics;
using System.Text.Json.Nodes;
using System.Windows.Threading;

namespace AssistantArthurDesktop;

/// <summary>給介面看的狀態。</summary>
record AppState
{
    public AvatarItem[] Avatars { get; init; } = [];
    public string Avatar { get; init; } = "";
    public bool Visible { get; init; }
    public bool OnTop { get; init; }
    public bool Login { get; init; }
    public string Version { get; init; } = App.Version;
    public string? Error { get; init; }
    public SessionItem[] Sessions { get; init; } = [];
    public AskItem[] Asks { get; init; } = [];
    public Queued[] Queue { get; init; } = [];
    /// <summary>「跟人物對話」打開了沒。</summary>
    public bool Connected { get; init; }
}

static class App
{
    /// <summary>背景裡的對話閒置這麼久（秒）就放掉，下次說話再叫醒。</summary>
    private const double Hold = 600;

    public static readonly string Version = typeof(App).Assembly.GetName().Version!.ToString(3);
    private static readonly Chat chat = new(() => Now);
    /// <summary>由這個 App 在背景開著的對話，以及從什麼時候開始沒事做。</summary>
    private static readonly Dictionary<string, double?> held = [];
    private static Preferences preferences = new();
    private static List<Avatar> avatars = [];
    private static Performer performer = null!;
    private static Tray? tray;
    private static SwitchWatch? watch;
    private static string? error;
    private static bool lit = true, browsing, again;

    public static Stage Stage { get; private set; } = null!;
    public static AppState State { get; private set; } = new();
    /// <summary>這台電腦上的對話，最近用過的排前面。</summary>
    public static List<Conversation> Library { get; private set; } = [];

    private static double Now => Environment.TickCount64 / 1000.0;

#if DEBUG
    /// <summary>截圖用的假資料。</summary>
    public static void Pretend(AppState state, List<Conversation> library)
    {
        (State, Library) = (state, library);
        Ui.Refresh();
    }
#endif

    // ---- 啟動與結束 ----

    /// <param name="alone">只讓人物出現，不打開控制台（登入時自動打開、從開關打開）。</param>
    /// <param name="files">要匯入的角色檔案。</param>
    public static int Run(bool alone, string[] files)
    {
        var app = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };
        if (!Pipe.Listen(Store.Folder, new Control(app.Dispatcher)))
        {
            // 已經在執行：請那一個匯入，或把控制台拉到前面
            return alone || Link.Tell(files.Length > 0 ? new Request.Import(files) : new Request.Open("dashboard"), Allow).GetAwaiter().GetResult() ? 0 : 1;
        }
        // 主迴圈開始之前就會有事要等（讀對話清單、連背景服務）：先說好等完回到這條執行緒，不然會從別的執行緒動到畫面，整個 App 就結束了
        SynchronizationContext.SetSynchronizationContext(new DispatcherSynchronizationContext(app.Dispatcher));
        app.DispatcherUnhandledException += (_, e) =>
        {
            e.Handled = true; // 一個畫面出錯不能讓人物跟著消失
            Log(e.Exception);
            Service.Say(e.Exception.Message);
        };
        AppDomain.CurrentDomain.UnhandledException += (_, e) => Log(e.ExceptionObject);
        app.Resources.MergedDictionaries.Add(Kit.Styles);
        Look.Reload();

        preferences = Store.Preferences();
        chat.Restore(Store.Queue<Queued>());
        Stage = new(preferences);
        performer = new(Stage.Figure)
        {
            Failed = message => app.Dispatcher.BeginInvoke(() => Fail(message)),
            Saying = (text, seconds) => app.Dispatcher.BeginInvoke(() => Stage.Caption.Say(text, seconds)),
            Silent = () => app.Dispatcher.BeginInvoke(Stage.Caption.Quiet),
        };
        Stage.Figure.Dropped = () =>
        {
            var box = Stage.Figure.Bounds;
            Change(p => p with { Position = [box.Left, box.Bottom] });
            if (Figure.Placement(preferences).Width != box.Width) Settle(); // 拖到縮放不同的螢幕
        };
        Stage.Figure.Rearranged = Settle;
        Stage.Figure.Lit = on =>
        {
            lit = on;
            Draw();
        };
        tray = new();
        Stage.Figure.Asked = tray.Menu;
        performer.Start();
        Reload();
        Stage.Show(preferences.Visible);
        Draw();
        Browse();
        watch = new();
        var timer = new DispatcherTimer(TimeSpan.FromSeconds(10), DispatcherPriority.Background, (_, _) => Tidy(), app.Dispatcher);
        app.Dispatcher.BeginInvoke(() =>
        {
            Ui.Run(() => Setup.Check(() => { if (!alone && files.Length == 0) Dashboard.Open(); }));
            if (files.Length > 0) Take(files);
        });
        try
        {
            return app.Run();
        }
        finally
        {
            timer.Stop();
            watch.Dispose();
            tray.Dispose();
        }
    }

    [System.Runtime.InteropServices.DllImport("user32.dll")] private static extern bool AllowSetForegroundWindow(uint process);
    private static void Allow(uint process) => AllowSetForegroundWindow(process);

    /// <summary>要移除了：不再看著狀態資料夾，也不再寫。沒移除成就恢復。</summary>
    public static void Quiet(bool on)
    {
        if (Store.Closed == on) return;
        Store.Closed = on;
        if (on) watch?.Dispose();
        else watch = new();
    }

    /// <summary>在檔案總管點兩下角色檔案，就打開「建模」頁並匯入。</summary>
    private static void Take(string[] files)
    {
        if (Setup.Refuse()) return; // Claude Code 還不能用，先處理那個
        if (!Setup.Waiting) Dashboard.Open(Modeling.Reporting ? null : Page.Modeling); // 一次點好幾個檔案會分開送來：前一個的結果還開著，不要換掉
        else if (!Setup.Showing) Setup.Open(); // 設定好就會接著匯入
        Ui.Run(() => Modeling.BringIn(files));
    }

    public static void Quit()
    {
        performer.Stop();
        Application.Current.Shutdown();
    }

    /// <summary>出錯時留一份紀錄，不然視窗程式的錯誤沒有地方看。</summary>
    public static void Log(object problem)
    {
        if (Store.Closed) return;
        try
        {
            var place = Path.Combine(Store.Folder, "desktop.log");
            if (new FileInfo(place) is { Exists: true, Length: > 256 * 1024 }) File.Delete(place);
            File.AppendAllText(place, $"{DateTime.Now:yyyy-MM-dd HH:mm:ss} {Version} {problem}\n");
        }
        catch (Exception failure) when (failure is IOException or UnauthorizedAccessException) { }
    }

    // ---- 狀態 ----

    /// <summary>把目前的狀態交給介面。</summary>
    private static void Refresh()
    {
        State = new()
        {
            Avatars = [.. avatars.Select(a => new AvatarItem(a.Id, a.Name, new Faces(a.Profile).AllNames()))], Avatar = preferences.Avatar, Visible = preferences.Visible, OnTop = preferences.OnTop,
            Login = Login.Enabled, Error = error, Sessions = chat.Sessions(), Asks = chat.Asks(), Queue = [.. chat.Queue],
            Connected = File.Exists(Path.Combine(Store.Home, ".claude", "skills", "assistant-arthur-desktop", "hooks", "register.ts")), // Claude Code 靠這個連結載入外掛
        };
        Stage.Changed();
    }

    private static void Change(Func<Preferences, Preferences> change)
    {
        preferences = change(preferences);
        try { Store.Save(preferences); }
        catch (Exception problem) when (problem is IOException or UnauthorizedAccessException) { Log(problem); }
        Refresh();
    }

    private static void Fail(string message)
    {
        Log(message);
        error = message;
        Refresh();
    }

    // ---- 人物 ----

    public static void SetVisible(bool on)
    {
        Change(p => p with { Visible = on });
        Stage.Show(on);
        Draw();
    }

    public static void SetOnTop(bool on)
    {
        Change(p => p with { OnTop = on });
        Stage.Raise(on);
    }

    public static void SetLogin(bool on)
    {
        try
        {
            Login.Set(on);
            Refresh();
        }
        catch (Exception problem) when (problem is IOException or UnauthorizedAccessException or System.Security.SecurityException)
        {
            Fail($"登入時自動打開設定失敗：{problem.Message}");
        }
    }

    public static void SetAvatar(string id)
    {
        if (avatars.Find(a => a.Id == id) is not { } avatar) return;
        error = null;
        Change(p => p with { Avatar = avatar.Id });
        performer.Load(avatar);
    }

    /// <summary>讓人物當場試做一種表情。</summary>
    public static void TryFace(string name) => performer.TryFace(name);

    private static void Draw() => performer.Visible(preferences.Visible && lit);

    /// <summary>照設定擺好人物；螢幕、縮放變了之後大小也會跟著變。</summary>
    private static void Settle()
    {
        var box = Figure.Placement(preferences);
        Stage.Figure.Place(box);
        performer.Resize(box.Width, box.Height);
        Stage.Place();
    }

    /// <summary>重新讀角色資料夾；目前的角色不見了就換成第一個。</summary>
    public static void Reload()
    {
        var before = avatars.Find(a => a.Id == preferences.Avatar);
        avatars = Store.List();
        var chosen = avatars.Find(a => a.Id == preferences.Avatar) ?? avatars.FirstOrDefault();
        if (chosen is null || (before is not null && before.Id == chosen.Id && before.Stamp == chosen.Stamp))
        {
            if (chosen is not null) performer.Restyle(chosen);
            Refresh();
            return;
        }
        SetAvatar(chosen.Id);
    }

    /// <summary>設定檔被換成備份裡的：照著擺好，跟重新打開 App 一樣。</summary>
    private static void Restored(bool login)
    {
        preferences = Store.Preferences();
        Settle();
        Reload();
        SetAvatar(preferences.Avatar); // 角色本來就在、只是沒在畫面上時，重新讀不會換過去
        SetOnTop(preferences.OnTop);
        SetVisible(preferences.Visible);
        SetLogin(login);
        Look.Reload();
    }

    // ---- 對話 ----

    /// <summary>接上的看對話自己回報的狀態；沒接上的只分得出有沒有人開著。</summary>
    public static string Status(string session) => chat.Status(session) ?? (Library.Find(c => c.Id == session)?.Live == true ? "elsewhere" : "asleep");

    public static string Name(string session) => Library.Find(c => c.Id == session)?.Name ?? State.Sessions.FirstOrDefault(s => s.Id == session)?.Name ?? "對話";

    /// <summary>對話的事都經過這裡：做完就把能送的送出去、把還沒送到的存起來、更新介面。</summary>
    private static T With<T>(Func<Chat, T> work)
    {
        var before = chat.Unsent();
        var result = work(chat);
        chat.Pump();
        var now = chat.Unsent();
        try { if (!now.SequenceEqual(before)) Store.SaveQueue(now); }
        catch (Exception problem) when (problem is IOException or UnauthorizedAccessException) { Log(problem); }
        performer.Busy(chat.Busy);
        Refresh();
        return result;
    }

    private static void With(Action<Chat> work) => With(c =>
    {
        work(c);
        return true;
    });

    public static void Say(string session, string text)
    {
        With(c => c.Say(session, text));
        Flush();
    }

    /// <summary>還在排隊的不送了。</summary>
    public static void Cancel(long id) => With(c => c.Cancel(id));

    /// <summary>送不進去的再試一次。</summary>
    public static void Retry(string session)
    {
        With(c => c.Retry(session));
        Flush();
    }

    public static void Answer(long ask, Answer answer) => With(c => c.Answer(ask, answer));
    public static void Dismiss(long ask) => With(c => c.Dismiss(ask));

    /// <summary>有話要送、對話卻沒在執行：叫醒它。正在 Claude 裡開著的不能叫，等它接上。</summary>
    private static void Flush()
    {
        if (chat.Unreachable() is not { Length: > 0 } waiting) return;
        var running = Conversations.Running(Store.Home).Select(r => r.Id).ToHashSet();
        foreach (var session in waiting)
            if (!running.Contains(session) && Library.Find(c => c.Id == session) is { } conversation) Wake(conversation);
    }

    private static async void Wake(Conversation conversation)
    {
        var text = With(c =>
        {
            var words = c.Take(conversation.Id);
            if (words is not null) c.Starting(words, conversation.Title, conversation.Cwd);
            return words;
        });
        if (text is null) return;
        try
        {
            await Claude.Wake(conversation, text);
        }
        catch (Exception problem)
        {
            With(c =>
            {
                c.CouldNotStart(text);
                c.PutBack(conversation.Id, problem.Message);
            });
        }
    }

    /// <summary>開一個新對話；送不出去就告訴使用者，並把那句話還給他。</summary>
    public static async void Start(string folder, string text)
    {
        With(c => c.Starting(text, Claude.Name(text), folder));
        try
        {
            await Claude.Start(folder, text);
        }
        catch (Exception problem)
        {
            With(c => c.CouldNotStart(text));
            Stage.Note(problem.Message);
            Talk.GiveBack(text);
        }
    }

    /// <summary>從 App 開始的對話真的動起來了。</summary>
    private static void Began()
    {
        if (chat.TakeStarted() is not { } started) return;
        held[started.Id] = null;
        if (Library.All(c => c.Id != started.Id))
        {
            try { Conversations.Remember(Store.Folder, new(started.Id, started.Title, started.Folder, DateTimeOffset.UtcNow.ToUnixTimeMilliseconds())); }
            catch (Exception problem) when (problem is IOException or UnauthorizedAccessException) { Log(problem); }
        }
        Talk.Began(started.Id);
        Browse();
    }

    /// <summary>重新讀一次有哪些對話。要開很多檔案，不放在主執行緒。</summary>
    public static async void Browse()
    {
#if DEBUG
        if (Stage is null) return; // 截圖時沒有人物，清單用假的
#endif
        again = true;
        if (browsing) return;
        browsing = true;
        try
        {
            while (again)
            {
                again = false;
                Library = await Task.Run(() => Conversations.Read(Store.Home, Store.Folder));
            }
        }
        finally
        {
            browsing = false; // 這次讀不了，下次照樣能再讀
        }
        Flush();
        Refresh(); // 「跟人物對話」剛打開時，畫面也要跟著變
    }

    /// <summary>放掉不需要再佔著的背景對話：閒置太久，或使用者已經在 Claude 裡打開同一個。</summary>
    private static void Tidy()
    {
        if (chat.ForgetDelivered()) Refresh();
        Flush();
        if (held.Count == 0) return;
        var running = Conversations.Running(Store.Home);
        foreach (var (id, idle) in held.ToArray())
        {
            if (running.All(r => r.Id != id))
            {
                held.Remove(id); // 已經自己結束了
            }
            else if (chat.Status(id) is { } status && status != "idle")
            {
                held[id] = null;
            }
            else if (running.Any(r => r.Id == id && r.Desktop) || Now - (idle ?? Now) > Hold)
            {
                held.Remove(id);
                Release(id);
            }
            else
            {
                held[id] = idle ?? Now;
            }
        }

        static async void Release(string id)
        {
            await Claude.Release(id);
            Browse();
        }
    }

    /// <summary>在 Claude 裡打開。</summary>
    public static async void Reveal(string id)
    {
        if (Library.Find(c => c.Id == id) is not { } conversation) return;
        if (held.ContainsKey(id) && chat.Status(id) is { } status && status != "idle")
        {
            Stage.Note("Claude 還在忙，等它說完再打開。");
            return;
        }
        try
        {
            if (held.Remove(id)) await Claude.Release(id); // 先放手，再交給 Claude
            await Claude.Reveal(conversation);
        }
        catch (Exception problem)
        {
            Stage.Note(problem.Message);
        }
    }

    // ---- 其他程式要它做的事 ----

    /// <summary>通道在別的執行緒收到的，一律照順序轉到主執行緒做。</summary>
    private sealed class Control(Dispatcher main) : IControl
    {
        public async Task<string?> Play(Request.Play what) => await await main.InvokeAsync(() => performer.Play(what.Path, what.Face, what.Text));
        public void Stop() => main.BeginInvoke(() => performer.Stop());

        public async Task<bool> Working(Request.Working what) => await main.InvokeAsync(() =>
        {
            var mine = With(c => c.Work(what.Session, what.State, what.Prompt));
            Began();
            performer.Work(what.Session, what.State);
            return mine;
        });

        public async Task<Status> Report()
        {
            var (now, count, report) = await main.InvokeAsync(() => (State, chat.Counts, performer.Report()));
            var (face, speaking, rate) = await report;
            // Claude 可以標註的只有這個角色真的會做的表情
            var all = await main.InvokeAsync(() => avatars.Select(a => new AvatarItem(a.Id, a.Name, new Faces(a.Profile).Names())).ToArray());
            return new(Version, now.Avatar, all, now.Visible, now.OnTop, speaking, face, rate, count.Sessions, count.Asks);
        }

        public async Task<JsonNode?> Ask(Request.Ask what, CancellationToken left)
        {
            var answer = new TaskCompletionSource<JsonNode?>(TaskCreationOptions.RunContinuationsAsynchronously);
            var id = await main.InvokeAsync(() => With(c => c.Ask(what, answer)));
            await using (left.Register(() => main.BeginInvoke(() => With(c => c.Dismiss(id))))) return await answer.Task;
        }

        public void Open(long connection, Request.Connect info, Func<string, bool> send) => main.BeginInvoke(() => With(c => c.Open(connection, info, send)));
        public void Event(long connection, SessionEvent what) => main.BeginInvoke(() => With(c => c.Event(connection, what)));

        public void Close(long connection) => main.BeginInvoke(() =>
        {
            With(c => c.Close(connection));
            Browse(); // 有沒有在執行跟著變了
        });

        public void Do(Request what) => main.BeginInvoke(() =>
        {
            switch (what)
            {
                case Request.Caption(var text): Stage.Caption.Read(text); break;
                case Request.Stop: performer.Stop(); break;
                case Request.Wear(var id): SetAvatar(id); break;
                case Request.Show(var visible): SetVisible(visible); break;
                case Request.Raise(var top): SetOnTop(top); break;
                case Request.Reload: Reload(); break;
                case Request.Restored(var login): Restored(login); break;
                case Request.Open("chat"): Stage.Note(""); break;
                case Request.Open(var name): Dashboard.Open(Enum.TryParse<Page>(name, true, out var page) ? page : null); break;
                case Request.Import(var files): Take(files); break;
                case Request.Quit: Quit(); break;
            }
        });
    }
}
