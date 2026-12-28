// App 的主流程：把通道、人物、對話和介面接在一起，全部在主執行緒上。對應 src/mac/mod.rs。
using System.Diagnostics;
using System.Text.Json.Nodes;
using System.Windows.Threading;

namespace AssistantSpeakerForCDesktop;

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
    public static readonly string Version = typeof(App).Assembly.GetName().Version!.ToString(3);
    private static readonly Chat chat = new(() => Now);
    /// <summary>新對話的第一句由使用者在 Claude 送出：連結只能填好輸入框，不能替他按。</summary>
    private const string Placed = "放在 Claude 的輸入框裡了，在那裡確認資料夾、按 Enter 才會送出。";
    private const string Copied = "這句話太長，放不進 Claude 的輸入框，已經幫你複製。在 Claude 的新對話貼上、按 Enter 才會送出。";
    /// <summary>不在桌面版清單上的對話（在終端機開的、封存或刪掉的），沒有連結可以打開。</summary>
    private const string NotListed = "這個對話不在 Claude 的清單上，沒辦法從這裡打開。";
    private static Loading loading = new(null);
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
    /// <summary>原本在清單上，後來不見的：換掉、封存或刪掉了，說了也送不到。</summary>
    private static readonly HashSet<string> left = [];
    /// <summary>清單讀完過一次。在那之前找不到對話，不代表它不在了。</summary>
    public static bool Browsed { get; private set; }

    private static double Now => DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;

    private static void Relist(List<Conversation> all, bool browsed = true)
    {
        left.UnionWith(Library.Select(c => c.Id));
        left.ExceptWith(all.Select(c => c.Id));
        (Library, Browsed) = (all, browsed);
    }

#if DEBUG
    /// <summary>截圖用的假資料。</summary>
    public static void Pretend(AppState state, List<Conversation> library, bool browsed = true)
    {
        State = state;
        Relist(library, browsed);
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
        loading = new(Store.Loading());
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
        if (chat.Queue.Count > 0) Stage.Note($"上次有 {chat.Queue.Count} 句話還沒送出去，停在原本的對話裡，要不要送由你決定。");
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
            Mark(l => l.End());
            timer.Stop();
            watch.Dispose();
            tray.Dispose();
        }
    }

    [System.Runtime.InteropServices.DllImport("user32.dll")] private static extern bool AllowSetForegroundWindow(uint process);
    private static void Allow(uint process) => AllowSetForegroundWindow(process);

    /// <summary>要移除了：不再看著狀態資料夾，也不再寫。</summary>
    public static void Quiet()
    {
        Store.Closed = true;
        watch?.Dispose();
    }

    /// <summary>在檔案總管點兩下角色檔案，就打開「建模」頁並匯入。</summary>
    private static void Take(string[] files)
    {
        if (Setup.Refuse()) return; // Claude Code 還不能用，先處理那個
        if (!Setup.Waiting) Dashboard.Open(Modeling.Reporting ? null : Page.Modeling); // 一次點好幾個檔案會分開送來：前一個的結果還開著，不要換掉
        else if (!Setup.Showing) Setup.Open(); // 設定好就會接著匯入
        Ui.Run(() => Modeling.BringIn(files));
    }

    /// <summary>結束。念到一半和剛念完的，都要等「播完了」送出去：對方沒收到的話，會用系統的聲音把同一段從頭再念一次。正忙著載入角色時不會一直等。</summary>
    public static async void Quit()
    {
        var stopped = performer.End();
        if (await Task.WhenAny(stopped, Task.Delay(1000)) == stopped) await Task.Delay(200); // 通道把回覆寫出去的時間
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
            Avatars = [.. avatars.Select(a => new AvatarItem(a.Id, a.Name, new Faces(a.Profile).AllNames()))],
            Avatar = preferences.Avatar == loading.Stuck ? "" : preferences.Avatar, // 沒有載入的不算使用中，才有得選
            Visible = preferences.Visible, OnTop = preferences.OnTop,
            Login = Login.Enabled, Error = error, Sessions = chat.Sessions(), Asks = chat.Asks(), Queue = [.. chat.Queue],
            Connected = File.Exists(Path.Combine(Store.Home, ".claude", "skills", "assistant-speaker-for-c-desktop", "hooks", "register.ts")), // Claude Code 靠這個連結載入外掛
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
        if (!on) With(c => c.Conceal());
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

    public static async void SetAvatar(string id)
    {
        if (avatars.Find(a => a.Id == id) is not { } avatar) return;
        error = null;
        Mark(l => l.Begin(avatar.Id));
        Change(p => p with { Avatar = avatar.Id });
        performer.Load(avatar);
        await performer.Report(); // 照順序做的：輪到它，前面的就載入完了，成功或失敗都算
        Mark(l => l.Done(avatar.Id));
    }

    /// <summary>不是使用者選的，是 App 自己要載入：上次載入到一半就不見了的先不載入。</summary>
    private static void Wear(string id)
    {
        if (id != loading.Stuck) SetAvatar(id);
        else if (avatars.Find(a => a.Id == id) is { } avatar) Fail(Loading.Told(avatar.Name));
    }

    /// <summary>正在載入哪一個有變就存起來，載入到一半 App 不見了，下次打開才知道。</summary>
    private static void Mark(Action<Loading> work)
    {
        var before = loading.Id;
        work(loading);
        try { if (loading.Id != before) Store.SaveLoading(loading.Id); }
        catch (Exception problem) when (problem is IOException or UnauthorizedAccessException) { Log(problem); }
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
        var fresh = Store.List();
        foreach (var problem in Store.Problems(fresh, avatars)) Log(problem);
        avatars = fresh;
        var chosen = avatars.Find(a => a.Id == preferences.Avatar) ?? avatars.FirstOrDefault();
        if (chosen is null || (before is not null && before.Id == chosen.Id && before.Stamp == chosen.Stamp))
        {
            if (chosen is not null) performer.Restyle(chosen);
            Refresh();
            return;
        }
        Wear(chosen.Id);
    }

    /// <summary>設定檔被換成備份裡的：照著擺好，跟重新打開 App 一樣。</summary>
    private static void Restored(bool login)
    {
        preferences = Store.Preferences();
        Settle();
        Reload();
        Wear(preferences.Avatar); // 角色本來就在、只是沒在畫面上時，重新讀不會換過去
        SetOnTop(preferences.OnTop);
        SetVisible(preferences.Visible);
        SetLogin(login);
        Look.Reload();
    }

    // ---- 對話 ----

    /// <summary>接上的看對話自己回報的狀態；沒接上的只分得出有沒有人開著、還在不在。</summary>
    public static string Status(string session) => chat.Status(session)
        ?? (left.Contains(session) ? "gone" : Library.Find(c => c.Id == session)?.Live == true ? "elsewhere" : "asleep");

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
        Wake(session);
    }

    /// <summary>還在排隊的、不確定有沒有送到的，不送了。</summary>
    public static void Cancel(long id) => With(c => c.Cancel(id));

    /// <summary>不確定有沒有送到的，再送一次。</summary>
    public static void Again(long id)
    {
        With(c => c.Again(id));
        if (chat.Queue.FirstOrDefault(q => q.Id == id) is { } item) Wake(item.Session);
    }

    /// <summary>送不進去的再試一次。</summary>
    public static void Retry(string session)
    {
        With(c => c.Retry(session));
        Wake(session);
    }

    public static void Answer(long ask, Answer answer) => With(c => c.Answer(ask, answer));
    public static void Dismiss(long ask) => With(c => c.Dismiss(ask));

    /// <summary>有話要送、對話卻在休息：在 Claude 裡打開它，醒了就會接上，話自己送過去。
    /// 只在使用者按了之後叫：Claude 的視窗會跑到前面，不能自己一直跳出來。</summary>
    private static void Wake(string session)
    {
        if (!chat.Asleep(session)) return;
        if (!Conversations.Running(Store.Home).Contains(session)) Reveal(session);
        Browse(); // 清單可能是很久以前讀的，這個對話說不定已經不在了
    }

    /// <summary>在 Claude 裡打開。</summary>
    public static void Reveal(string id)
    {
        if (Library.Find(c => c.Id == id) is not { } conversation)
        {
            Stage.Note(NotListed);
            return;
        }
        try { Claude.Open(Claude.Existing(conversation)); }
        catch (ServiceError problem)
        {
            With(c => c.CouldNotOpen(id, problem.Message));
            Stage.Note(problem.Message);
        }
    }

    /// <summary>在 Claude 開一個新對話，話放在輸入框裡，由使用者在那裡送出；打不開就告訴使用者，並把那句話還給他。</summary>
    public static void Start(string folder, string text)
    {
        var known = Library.Select(c => c.Id).Concat(Conversations.Running(Store.Home)).ToHashSet();
        var session = With(c => c.Start(text, known));
        var (link, whole) = Claude.Begin(folder, text);
        try
        {
            Claude.Open(link);
            if (!whole && !Ui.Copy(text)) throw new ServiceError("Claude 打開了，可是這句話太長，要用複製的，剪貼簿卻被別的程式占著。請再送一次。");
            var how = whole ? Placed : Copied;
            With(c => c.Placed(session, how));
            Stage.Note(how);
        }
        catch (ServiceError problem)
        {
            With(c => c.CouldNotOpen(session, problem.Message));
            GiveBack(session, problem.Message);
        }
    }

    /// <summary>新對話沒有開成。輸入框放不回去的，那句話就留在排隊裡，在選分類的那一頁看得到。</summary>
    private static void GiveBack(string session, string reason)
    {
        Stage.Note(reason);
        if (chat.Queue.FirstOrDefault(q => q.Session == session) is { } first && Talk.GiveBack(first.Text)) With(c => c.Cancel(first.Id));
    }

    /// <summary>從 App 開的新對話，使用者在 Claude 送出第一句了。</summary>
    private static void Began()
    {
        if (chat.TakeStarted() is not { } id) return;
        Talk.Began(id, chat.Queue.FirstOrDefault(q => q.Session == id)?.Text ?? "");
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
                var (all, archived) = await Task.Run(() => Conversations.Read(Store.Home, Store.Folder));
                Relist(all);
                With(c => c.Shelve(archived)); // 介面也在這裡更新：「跟人物對話」剛打開時，畫面也要跟著變
            }
        }
        finally
        {
            browsing = false; // 這次讀不了，下次照樣能再讀
        }
    }

    /// <summary>整理：送到一陣子的不再顯示，對話一直沒接上的讓使用者決定。</summary>
    private static void Tidy()
    {
        if (chat.ForgetDelivered()) Refresh();
        foreach (var session in chat.Late()) With(c => c.GiveUp(session));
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
            var id = await main.InvokeAsync(() =>
            {
                var hidden = !preferences.Visible;
                return With(c =>
                {
                    var asked = c.Ask(what, answer);
                    if (hidden) c.Conceal();
                    return asked;
                });
            });
            await using (left.Register(() => main.BeginInvoke(() => With(c => c.Dismiss(id))))) return await answer.Task;
        }

        public void Open(long connection, Request.Connect info, Func<string, bool> send) => main.BeginInvoke(() =>
        {
            With(c => c.Open(connection, info, send));
            if (info.From is not { } old) return;
            Talk.Moved(old, info.Session);
            Browse();
        });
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
