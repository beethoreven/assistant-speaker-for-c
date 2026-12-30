// 建模頁、角色面板和聲音清單：沒送成、等很久、等的時候關掉面板，都不能弄丟使用者打的東西，也不能重做一次。
using System.Collections.Concurrent;
using System.Net;
using System.Net.Http;
using System.Reflection;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Threading;

namespace AssistantSpeakerForCDesktop;

/// <summary>假的背景服務，不經過網路。換上去就不換回來，測試怎麼寫都碰不到真正在用的那一個。</summary>
static class FakeService
{
    private static readonly JsonSerializerOptions Snake = new() { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower };
    public static ConcurrentQueue<(string Path, string Body)> Asked { get; } = [];
    /// <summary>每個網址要回什麼。丟出 ServiceError 就是背景服務說不行，別的錯誤就是連不上。</summary>
    public static Func<string, Task<string>> Answer { get; set; } = null!;

    static FakeService()
    {
        var client = typeof(Service).GetField("Client", BindingFlags.NonPublic | BindingFlags.Static)!.GetValue(null);
        typeof(HttpMessageInvoker).GetField("_handler", BindingFlags.NonPublic | BindingFlags.Instance)!.SetValue(client, new Handler());
    }

    public static void Start(Func<string, Task<string>> answer)
    {
        Asked.Clear();
        Answer = answer;
    }

    public static string Json(object data) => JsonSerializer.Serialize(data, Snake);
    public static string[] Sent(string path) => [.. Asked.Where(a => a.Path == path).Select(a => a.Body)];

    private sealed class Handler : HttpMessageHandler
    {
        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken token)
        {
            var path = request.RequestUri!.AbsolutePath;
            Asked.Enqueue((path, request.Content is null ? "" : await request.Content.ReadAsStringAsync(token)));
            try { return new(HttpStatusCode.OK) { Content = new StringContent(await Answer(path)) }; }
            catch (ServiceError error) { return new(HttpStatusCode.BadRequest) { Content = new StringContent(Json(new { error = error.Message })) }; }
        }
    }
}

[TestClass]
public class ModelingTests
{
    private static readonly Persona Green = new("a1", "小青", "很冷淡", new(), [], "", "");

    private static ModelingState.Project Project(string step, bool recovered = false) =>
        new("p1", "小青", step, "停在這裡", "", "請改這裡", "", false, recovered, true, new("", "", false), []);

    private static string State(params Persona[] characters) => FakeService.Json(new ModelingState(true, true, false, "", true, false, "", new("", "", []), [], characters, new(false, true, "", [], [], [], [])));

    private static IEnumerable<T> All<T>(DependencyObject from) where T : DependencyObject =>
        LogicalTreeHelper.GetChildren(from).OfType<DependencyObject>().SelectMany(child => All<T>(child).Prepend(child).OfType<T>()).Distinct();

    private static Button Find(DependencyObject from, string label) => All<Button>(from).Single(b => b.Content as string == label);
    private static void Press(Button button) => button.RaiseEvent(new RoutedEventArgs(ButtonBase.ClickEvent));

    private static void Until(Func<bool> done, string what)
    {
        for (var round = 0; !done(); round++)
        {
            if (round > 500) Assert.Fail($"等不到：{what}");
            Thread.Sleep(10);
        }
    }

    /// <summary>資料變了，畫面跟著更新一次。測試裡沒有主迴圈，要自己叫。</summary>
    private static void Redraw(DependencyObject from)
    {
        foreach (var part in All<Live>(from).ToArray())
        {
            part.RaiseEvent(new RoutedEventArgs(FrameworkElement.LoadedEvent));
            part.RaiseEvent(new RoutedEventArgs(FrameworkElement.UnloadedEvent));
        }
    }

    private static string Text(DependencyObject from) => string.Join("\n", All<TextBlock>(from).Select(t => t.Text));

    /// <summary>背景服務回的狀態。voice 是正在下載的聲音，舊的服務沒有這個欄位。</summary>
    private static void Serve(bool daily = false, VoiceChoices.Download? voice = null, bool old = false)
    {
        var state = JsonSerializer.SerializeToNode(new ServerState([new("global_backup", "全域備份", "", daily, null, "overview", "backup", "", [])],
            new(false, "", "", "", "a", "+0%", [], null, 200), new("", true, true, [], [], new(false, "", "", null)), [], [], [], VoiceJob: voice), new JsonSerializerOptions { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower })!;
        if (old) state.AsObject().Remove("voice_job");
        FakeService.Start(path => Task.FromResult(path == "/api/state" ? state.ToJsonString() : State()));
        Service.Refresh().Wait();
        Assert.IsNull(Service.Offline);
    }

    // ---- 背景服務還沒好就按「打開」 ----

    /// <summary>按一次「打開」。answer 收到的是第幾次送，回傳過程中對話框下面寫過的字，最後一個是做完之後的。</summary>
    private static string[] TurnOn(Func<int, string> answer)
    {
        var (sent, before, notes) = (0, Service.Patience, new List<string>());
        Service.Patience = (TimeSpan.FromMilliseconds(5), TimeSpan.FromMilliseconds(200));
        Talk.Note = "";
        FakeService.Start(path =>
        {
            if (path != "/api/feature") return Task.FromException<string>(new HttpRequestException("沒有回應"));
            notes.Add(Talk.Note);
            return Task.FromResult(answer(++sent));
        });
        try { Talk.TurnOn("/api/feature", new { key = "avatar_chat", on = true }).Wait(); }
        finally { Service.Patience = before; }
        return [.. notes.Append(Talk.Note).Distinct()];
    }

    [TestMethod]
    public void Turning_something_on_waits_for_the_service_and_then_finishes_by_itself()
    {
        CollectionAssert.AreEqual(new[] { "", Service.Starting }, TurnOn(round => round < 4 ? throw new HttpRequestException("No connection could be made") : "{}"));
        Assert.AreEqual("", Talk.Note); // 好了就不能還寫著啟動中
        Assert.HasCount(4, FakeService.Sent("/api/feature"));
        Assert.HasCount(1, FakeService.Sent("/api/feature").Distinct());
    }

    [TestMethod]
    public void A_service_that_never_starts_is_explained()
    {
        Assert.Contains("一直沒有啟動", TurnOn(_ => throw new HttpRequestException("No connection could be made")).Last());
        Assert.IsGreaterThan(1, FakeService.Sent("/api/feature").Length);
    }

    [TestMethod]
    public void A_service_that_says_no_is_not_asked_again()
    {
        CollectionAssert.AreEqual(new[] { "", "要先打開「桌面人物」。" }, TurnOn(_ => throw new ServiceError("要先打開「桌面人物」。")));
        Assert.HasCount(1, FakeService.Sent("/api/feature"));
        Talk.Note = "";
    }

    // ---- 多久更新一次、什麼時候停 ----

    [TestMethod]
    [DataRow(true, true, 2)]
    [DataRow(false, true, 8)]
    [DataRow(true, false, 60)] // 縮到最小
    [DataRow(false, false, 60)]
    public void The_page_slows_down_when_nobody_is_looking(bool busy, bool seen, int seconds) => Assert.AreEqual(seconds, Modeling.Pace(busy, seen));

    [STATestMethod]
    [DataRow(true)]
    [DataRow(false)]
    public void The_page_catches_up_when_someone_looks_again_and_stops_once_it_is_gone(bool closing)
    {
        SynchronizationContext.SetSynchronizationContext(new DispatcherSynchronizationContext());
        void Pass(int milliseconds)
        {
            var frame = new DispatcherFrame();
            _ = Task.Delay(milliseconds).ContinueWith(_ => frame.Continue = false, TaskScheduler.FromCurrentSynchronizationContext());
            Dispatcher.PushFrame(frame);
        }
        int Reads() => FakeService.Sent("/api/modeling").Length;
        void Until(Func<bool> done, string what)
        {
            for (var round = 0; !done(); round++)
            {
                if (round > 100) Assert.Fail($"等不到：{what}");
                Pass(50);
            }
        }

        FakeService.Start(_ => Task.FromResult(State()));
        var window = new Window { Content = ModelingPage.Build(), WindowStartupLocation = WindowStartupLocation.Manual, Left = -9000, Top = -9000, ShowActivated = false, ShowInTaskbar = false };
        window.Show();
        Until(() => ((FrameworkElement)window.Content).IsLoaded && Reads() == 1, "這一頁打開");
        Dashboard.Wake(); // 從縮到最小回來
        Until(() => Reads() == 2, "馬上再讀一次");
        if (closing) window.Close();
        else window.Content = null; // 換到別頁
        Dashboard.Wake();
        Pass(300); // 剛離開的時候還會再讀一次
        var last = Reads();
        Dashboard.Wake();
        Pass(300);
        Assert.AreEqual(last, Reads());
        window.Close();
    }

    // ---- 讀不到的原因 ----

    [STATestMethod]
    [DataRow("少了欄位", true)]
    [DataRow("另一個備份正在執行，稍後再試。", false)]
    [DataRow("連不上", false)]
    public void Only_an_answer_with_fields_missing_is_said_to_be_old(string what, bool old)
    {
        var state = typeof(Modeling).GetProperty(nameof(Modeling.State))!;
        var before = Modeling.State;
        state.SetValue(null, null); // 讀到過的話，畫面會留著上一次的
        try
        {
            FakeService.Start(_ => what switch
            {
                "少了欄位" => Task.FromResult("{}"),
                "連不上" => throw new HttpRequestException(what),
                _ => throw new ServiceError(what),
            });
            Modeling.Refresh().Wait();
            SynchronizationContext.SetSynchronizationContext(new DispatcherSynchronizationContext());
            var page = ModelingPage.Build();
            SynchronizationContext.SetSynchronizationContext(null);
            Assert.Contains(old ? "讀不到建模的資料，背景服務可能還是舊版。（" : $"讀不到建模的資料。（{what}）", Text(page));
        }
        finally
        {
            state.SetValue(null, before);
        }
    }

    // ---- 人物備份的說明 ----

    [STATestMethod]
    public void The_daily_backup_on_the_card_follows_its_switch()
    {
        Serve(daily: false);
        Modeling.Refresh().Wait();
        SynchronizationContext.SetSynchronizationContext(new DispatcherSynchronizationContext()); // 這一頁的更新迴圈停在這條執行緒，不會從別的執行緒碰畫面
        var page = ModelingPage.Build();
        SynchronizationContext.SetSynchronizationContext(null);
        Assert.Contains("到「總覽」打開「全域備份」", Text(page));
        Assert.DoesNotContain("設定每天中午也會自動備份", Text(page));
        Serve(daily: true);
        Redraw(page);
        Assert.Contains("設定每天中午也會自動備份", Text(page));
        Assert.DoesNotContain("打開「全域備份」", Text(page));
    }

    // ---- 做新角色 ----

    [STATestMethod]
    public void What_was_typed_for_a_new_character_stays_until_it_is_accepted()
    {
        var (name, details) = (new TextBox { Text = "小青" }, new TextBox { Text = "很長的一段角色資料" });
        FakeService.Start(path => path == "/api/modeling/new" ? throw new ServiceError("讀不懂這個檔案") : Task.FromResult(State()));
        ModelingPage.Begin(name, details, "壞掉的.png").Wait();
        Assert.AreEqual(("小青", "很長的一段角色資料"), (name.Text, details.Text));

        var slow = new TaskCompletionSource<string>();
        FakeService.Start(path => path == "/api/modeling/new" ? slow.Task : Task.FromResult(State()));
        var sending = ModelingPage.Begin(name, details, "好的.png");
        Assert.Contains("很長的一段角色資料", JsonSerializer.Deserialize<JsonElement>(FakeService.Sent("/api/modeling/new").Single()).GetProperty("details").GetString()!);
        name.Text = "下一個"; // 還在送，就已經在打下一個角色了
        slow.SetResult("{}");
        sending.Wait();
        Assert.AreEqual(("下一個", ""), (name.Text, details.Text));
    }

    // ---- 會用掉切圖額度的按鈕 ----

    [STATestMethod]
    [DataRow("waiting", true, "開始切圖")]
    [DataRow("waiting", false, "現在再試一次")]
    [DataRow("failed", false, "再試一次")]
    [DataRow("rejected", false, "還是用這張")]
    public void A_button_that_starts_work_cannot_be_pressed_again_before_the_answer(string step, bool recovered, string label)
    {
        var slow = new TaskCompletionSource<string>();
        FakeService.Start(path => path == "/api/modeling" ? Task.FromResult(State()) : slow.Task);
        var place = new Border { Child = ModelingPage.ProjectCard(Project(step, recovered)) };
        var button = Find(place, label);
        Press(button);
        Assert.IsFalse(button.IsEnabled);
        place.Child = null; // 等的時候，畫面可能已經把它換掉了
        slow.SetResult("{}");
        Assert.IsTrue(button.IsEnabled);
        Assert.IsTrue(FakeService.Asked.Any(a => a.Path == "/api/modeling")); // 重新讀過才放開
    }

    // ---- 請 Claude 調個性 ----

    private static readonly string Tuned = FakeService.Json(new { style = new { smile = 0.1, energy = 0.4, eyes = 0.6, mouth = -0.5 }, replace = new Dictionary<string, string> { ["開心"] = "平常" }, summary = "調得冷淡一點" });

    /// <summary>按下「請 Claude 照描述調整」，還沒等到回答就關掉面板。回傳的那個填上內容，就是等到了。</summary>
    private static TaskCompletionSource<string> TuneAndClose()
    {
        var slow = new TaskCompletionSource<string>();
        FakeService.Start(path => path == "/api/characters/tune" ? slow.Task : Task.FromResult(path == "/api/modeling" ? State(Green) : "{}"));
        Press(Find(CharacterEditor.Panel(Green), "請 Claude 照描述調整"));
        CharacterEditor.Closed(Green.Id).Wait();
        return slow;
    }

    private static JsonElement[] Saved => [.. FakeService.Sent("/api/characters/save").Select(body => JsonSerializer.Deserialize<JsonElement>(body))];

    [STATestMethod]
    public void An_answer_that_comes_after_closing_saves_only_what_was_tuned()
    {
        var slow = TuneAndClose();
        All<TextBox>(CharacterEditor.Panel(Green)).First().Text = "小綠"; // 等的時候又打開，改了名字再關掉
        CharacterEditor.Closed(Green.Id).Wait();
        Assert.HasCount(1, Saved); // 先存好才重讀，再打開才不會是舊的
        Assert.AreEqual("/api/modeling", FakeService.Asked.Last().Path);
        slow.SetResult(Tuned);
        Until(() => CharacterEditor.Tuned(Green.Id) is { Running: false }, "調好的結果存好");
        Assert.HasCount(2, Saved);
        var last = Saved[1];
        CollectionAssert.AreEquivalent(new[] { "id", "style", "replace" }, last.EnumerateObject().Select(p => p.Name).ToArray());
        Assert.AreEqual((0.1, "平常"), (last.GetProperty("style").GetProperty("smile").GetDouble(), last.GetProperty("replace").GetProperty("開心").GetString()));

        // 沒有人在看著面板，所以清單上要說，看過才不見
        string[] Said() => [.. All<TextBlock>(CharacterRows.Build()).Select(t => t.Text)];
        Assert.Contains("Claude 調好個性了：調得冷淡一點", Said());
        CharacterEditor.Panel(Green);
        CharacterEditor.Closed(Green.Id).Wait();
        Assert.DoesNotContain("Claude 調好個性了：調得冷淡一點", Said());
    }

    [STATestMethod]
    public void A_failed_answer_is_told_on_the_list_and_lets_the_button_go()
    {
        var slow = TuneAndClose();
        Assert.Contains("Claude 正在調整個性", All<TextBlock>(CharacterRows.Build()).Select(t => t.Text));
        Assert.IsFalse(Find(CharacterEditor.Panel(Green), "請 Claude 照描述調整").IsEnabled); // 重開也不能再問一次
        slow.SetException(new ServiceError("API 的額度用完了"));
        Until(() => CharacterEditor.Tuned(Green.Id) is { Running: false }, "知道沒有調成");
        Assert.Contains("個性沒有調成：API 的額度用完了", All<TextBlock>(CharacterRows.Build()).Select(t => t.Text));
        Assert.IsTrue(Find(CharacterEditor.Panel(Green), "請 Claude 照描述調整").IsEnabled);
        Assert.IsEmpty(Saved);
        CharacterEditor.Closed(Green.Id).Wait();
    }

    [STATestMethod]
    public void An_answer_that_could_not_be_saved_is_told_on_the_list()
    {
        var slow = TuneAndClose();
        var others = FakeService.Answer;
        FakeService.Answer = path => path == "/api/characters/save" ? throw new HttpRequestException("No connection could be made") : others(path);
        slow.SetResult(Tuned);
        Until(() => CharacterEditor.Tuned(Green.Id) is { Running: false }, "知道沒有存成");
        Assert.Contains("個性沒有調成：連不上", All<TextBlock>(CharacterRows.Build()).Select(t => t.Text));
        CharacterEditor.Closed(Green.Id).Wait();
    }

    [STATestMethod]
    public void An_answer_does_not_go_into_the_panel_of_another_character()
    {
        var slow = TuneAndClose();
        var other = CharacterEditor.Panel(Green with { Id = "b2", Name = "小紅" });
        slow.SetResult(Tuned);
        Until(() => CharacterEditor.Tuned(Green.Id) is { Running: false }, "調好的結果存好");
        CharacterEditor.Closed("b2").Wait();
        Assert.AreEqual("a1", Saved.Single().GetProperty("id").GetString());
        CharacterEditor.Panel(Green);
        CharacterEditor.Closed(Green.Id).Wait(); // 看過了
        GC.KeepAlive(other);
    }

    [STATestMethod]
    public void An_answer_reaches_the_panel_that_was_opened_again()
    {
        var slow = TuneAndClose();
        var again = CharacterEditor.Panel(Green with { Name = "小綠" });
        slow.SetResult(Tuned);
        Until(() => Saved.Length > 0, "調好的結果存好");
        CharacterEditor.Closed(Green.Id).Wait();
        var last = Saved.Last();
        Assert.AreEqual(("小綠", 0.1), (last.GetProperty("name").GetString(), last.GetProperty("style").GetProperty("smile").GetDouble()));
        Assert.HasCount(1, Saved);
        GC.KeepAlive(again);
    }

    // ---- 下載聲音 ----

    private static string Voices(string downloading, string[] menu, string error = "") => FakeService.Json(new VoiceChoices([.. menu.Select(name => new Voice(name, name, "", ""))], [new("prime", "欣然", "", "", "約 160 MB")], "", new(downloading.Length > 0, downloading, error)));

    /// <summary>照順序回答，最後一個一直用。null 是沒讀到。</summary>
    private static VoiceList Read(string? starting, params string?[] answers)
    {
        VoiceList.Pause = TimeSpan.Zero;
        var round = 0;
        FakeService.Start(path => path != "/api/voices" ? throw new HttpRequestException("沒有回應") : Task.FromResult(answers[Math.Min(round++, answers.Length - 1)] ?? throw new HttpRequestException("沒有回應")));
        var list = new VoiceList { Fetching = starting };
        list.Load().Wait(10_000);
        return list;
    }

    [TestMethod]
    public void A_missed_reading_does_not_stop_following_the_download()
    {
        foreach (var list in new[] { Read(null, Voices("欣然", ["曉雨"]), null, null, Voices("欣然", ["曉雨"]), Voices("", ["曉雨", "欣然"])), Read("欣然", null, Voices("", ["曉雨", "欣然"])) }) // 剛按下去的第一次就沒讀到，也一樣
        {
            Assert.AreEqual((null, ""), (list.Fetching, list.Problem));
            Assert.HasCount(2, list.Choices!.Voices);
        }
    }

    [TestMethod]
    public void The_download_is_let_go_when_the_service_stays_silent()
    {
        var list = Read(null, Voices("欣然", ["曉雨"]), null);
        Assert.IsNull(list.Fetching); // 不放掉的話，按鈕一直不能按，也看不到原因
        Assert.Contains("欣然", list.Problem);
        Assert.HasCount(6, FakeService.Sent("/api/voices"));
    }

    [TestMethod]
    public void A_download_that_vanished_says_so()
    {
        Assert.Contains("中斷", Read(null, Voices("欣然", ["曉雨"]), null, Voices("", ["曉雨"])).Problem); // 背景服務重新啟動過
        Assert.AreEqual("欣然沒有加入：空間不夠", Read(null, Voices("欣然", ["曉雨"]), Voices("", ["曉雨"], "欣然沒有加入：空間不夠")).Problem);
        Assert.AreEqual("", Read(null, Voices("", ["曉雨"])).Problem); // 本來就沒有在下載
    }

    [STATestMethod]
    public void A_download_that_failed_later_is_told_on_the_page_until_it_is_read()
    {
        const string why = "欣然沒有加入：空間不夠";
        Serve(old: true);
        var card = VoiceCard.Build();
        Assert.DoesNotContain("知道了", All<Button>(card).Select(b => b.Content as string)); // 舊的服務沒有這個欄位，照舊
        void Now(bool running, string error)
        {
            Serve(voice: new(running, "欣然", error));
            Redraw(card);
        }
        Now(false, why);
        Assert.Contains(why, Text(card));
        Press(Find(card, "知道了"));
        Redraw(card);
        Assert.DoesNotContain(why, Text(card));
        Now(false, why);
        Assert.DoesNotContain(why, Text(card)); // 每幾秒會再讀一次，看過的不能又跑出來
        Now(true, "");
        Now(false, why);
        Assert.Contains(why, Text(card)); // 再下載一次，又沒成功
        Now(true, "");
        Assert.DoesNotContain(why, Text(card));
    }
}
