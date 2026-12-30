// 對話、排隊送話、問題與回答的規則，跟 src/chat.rs 的測試一一對應：改了一邊，兩邊都要改。
using System.Text.Json;
using System.Text.Json.Nodes;

namespace AssistantSpeakerForCDesktop;

[TestClass]
public class ChatTests
{
    private double time;
    private Chat chat = null!;
    private readonly List<string> sent = [];

    [TestInitialize]
    public void Begin() => chat = new(() => time);

    private static Request.Connect Info(string id) => new(id, $"/code/{id}", $"標題 {id}");
    private static Request.Ask Question(string tool, string input) => new("a", tool, JsonNode.Parse(input), "/code/a");

    private bool Send(string line)
    {
        sent.Add(line);
        return true;
    }

    private void Status(long connection, string status)
    {
        chat.Event(connection, new SessionEvent.State(status));
        chat.Pump();
    }

    private Delivery[] States => [.. chat.Queue.Select(q => q.State)];

    private static readonly HashSet<string> Nobody = [];

    [TestMethod]
    public void What_is_said_while_busy_waits_and_then_arrives_together()
    {
        chat.Open(1, Info("a"), Send);
        Status(1, "busy");
        chat.Say("a", "  第一句\n");
        chat.Say("a", "第二句");
        chat.Pump();
        Assert.IsEmpty(sent);
        Assert.HasCount(2, chat.Unsent());
        Assert.IsFalse(chat.Work("a", Work.Done, null)); // 這一輪不是從這裡問的
        Status(1, "idle");
        Assert.Contains(@"第一句\n\n第二句", sent.Single());
        chat.Say("a", "第三句"); // 前一批還沒確定送到，先等著
        chat.Pump();
        Assert.HasCount(1, sent);
        Assert.IsTrue(chat.Work("a", Work.Thinking, "第一句\r\n\r\n第二句")); // 換行的寫法不同也認得
        CollectionAssert.AreEqual(new[] { Delivery.Delivered, Delivery.Delivered, Delivery.Waiting }, States);
        Assert.IsTrue(chat.Work("a", Work.Done, null));
        Assert.IsFalse(chat.Work("a", Work.Thinking, "第一句\n\n第二句")); // 接著在 Claude 裡直接打的
        Assert.IsFalse(chat.ForgetDelivered());
        time = 301; // 送到一陣子的就不再顯示
        Assert.IsTrue(chat.ForgetDelivered());
        CollectionAssert.AreEqual(new[] { Delivery.Waiting }, States);
    }

    [TestMethod]
    public void A_command_goes_out_on_its_own()
    {
        chat.Open(1, Info("a"), Send);
        foreach (var text in new[] { "第一句", "看 /Users/a", "/speak on", "第二句", "/clear" }) chat.Say("a", text);
        Status(1, "idle");
        foreach (var expected in new[] { @"第一句\n\n看 /Users/a", "/speak on", "第二句", "/clear" })
        {
            Assert.Contains($"\"{expected}\"", sent.Single());
            if (expected == "/clear") break;
            sent.Clear();
            chat.Event(1, new SessionEvent.Sent(1, null));
            chat.Pump();
        }
        chat.Open(2, Info("b") with { From = "a" }, Send); // 對話換掉了，就是 /clear 執行了
        CollectionAssert.AreEqual(Enumerable.Repeat(Delivery.Delivered, 5).ToArray(), States);
    }

    [TestMethod]
    public void Nothing_is_lost_when_the_connection_or_the_app_goes_away()
    {
        chat.Open(1, Info("a"), Send);
        chat.Say("a", "一句話");
        Status(1, "idle");
        CollectionAssert.AreEqual(new[] { Delivery.Sending }, States);
        chat.Close(1);
        CollectionAssert.AreEqual(new[] { Delivery.Waiting }, States);
        Assert.IsTrue(chat.Asleep("a"));
        chat.Open(2, Info("a"), Send);
        CollectionAssert.AreEqual(new[] { Delivery.Waiting }, States); // 還不知道對方忙不忙
        chat.Close(2);

        // 重開 App：留著，但是不自己送，也不自己叫醒對話。使用者按了才送
        var saved = Saved();
        chat = new(() => time);
        chat.Restore(saved);
        Assert.AreEqual((Delivery.Unsure, "App 重開過，這句還沒有送"), (chat.Queue.Single().State, chat.Queue[0].Problem));
        Assert.IsFalse(chat.Asleep("a"));
        chat.Open(2, Info("a"), Send);
        Status(2, "idle");
        CollectionAssert.AreEqual(new[] { Delivery.Unsure }, States);
        chat.Again(chat.Queue[0].Id);
        chat.Pump();
        CollectionAssert.AreEqual(new[] { Delivery.Sending }, States);
        chat.Event(2, new SessionEvent.Sent(1));
        CollectionAssert.AreEqual(new[] { Delivery.Delivered }, States);
        Assert.IsEmpty(chat.Unsent());
    }

    [TestMethod]
    public void A_refused_message_says_why_and_goes_again_after_the_next_turn()
    {
        chat.Open(1, Info("a"), Send);
        chat.Say("a", "一句話");
        Status(1, "idle");
        chat.Event(1, new SessionEvent.Sent(1, "the session was stopped and nobody has sent input since"));
        chat.Pump();
        Assert.Contains("按過停止", chat.Queue[0].Problem);
        Assert.HasCount(1, sent);
        Status(1, "busy");
        Status(1, "idle");
        Assert.HasCount(2, sent);
        var id = chat.Queue[0].Id;
        chat.Cancel(id);
        Assert.HasCount(1, chat.Queue); // 正在送的不能反悔
        chat.Close(1); // 斷線退回來的可以
        chat.Cancel(id);
        Assert.IsEmpty(chat.Queue);
    }

    [TestMethod]
    public void A_line_that_already_broke_puts_the_words_back()
    {
        chat.Open(1, Info("a"), _ => false);
        chat.Say("a", "一句話");
        Status(1, "idle");
        CollectionAssert.AreEqual(new[] { Delivery.Waiting }, States);
    }

    [TestMethod]
    public void Words_for_a_resting_conversation_go_out_once_it_wakes_up()
    {
        chat.Say("a", "一句話");
        Assert.IsTrue(chat.Asleep("a"));
        Assert.IsFalse(chat.Asleep("b"));
        chat.CouldNotOpen("a", "打不開"); // 有原因的停著，使用者按了再試一次才再開
        Assert.IsFalse(chat.Asleep("a"));
        Assert.AreEqual("打不開", chat.Queue[0].Problem);
        chat.Retry("a");
        Assert.IsTrue(chat.Asleep("a"));
        chat.Open(1, Info("a"), Send);
        Assert.IsFalse(chat.Asleep("a"));
        Status(1, "idle");
        Assert.Contains("一句話", sent.Single());
        chat.CouldNotOpen("a", "打不開"); // 已經在送的不能退回來，會變成送兩次
        CollectionAssert.AreEqual(new[] { Delivery.Sending }, States);
    }

    [TestMethod]
    public void Old_words_do_not_suddenly_go_out_when_the_conversation_wakes_much_later()
    {
        chat.Say("a", "一句話");
        Assert.IsEmpty(chat.Late());
        time = 300;
        chat.Say("a", "第二句"); // 又說了一句，重新等
        time = 600;
        Assert.IsEmpty(chat.Late());
        time = 900;
        CollectionAssert.AreEqual(new[] { "a" }, chat.Late());
        chat.GiveUp("a");
        CollectionAssert.AreEqual(new[] { Delivery.Unsure, Delivery.Unsure }, States);
        Assert.Contains("沒有接上", chat.Queue[0].Problem);
        chat.Open(1, Info("a"), Send);
        Status(1, "idle");
        Assert.IsEmpty(sent);
        chat.Again(chat.Queue[0].Id);
        chat.Pump();
        Assert.Contains("一句話", sent.Single());

        Status(1, "busy"); // 接上了只是在忙的，等多久都可以
        chat.Say("a", "忙完再說");
        Assert.IsEmpty(chat.Late());
        time = 9999;
        Assert.IsEmpty(chat.Late());
    }

    /// <summary>睡著的時候沒有人整理，醒來之後對話可能先接上。</summary>
    [TestMethod]
    public void Words_from_before_the_computer_slept_do_not_go_out_when_it_wakes()
    {
        chat.Say("a", "睡著之前說的");
        time = 600;
        chat.Open(1, Info("a"), Send);
        Status(1, "idle");
        Assert.IsEmpty(sent);
        CollectionAssert.AreEqual(new[] { Delivery.Unsure }, States);

        chat = new(() => time);
        chat.Open(1, Info("a"), Send);
        chat.Say("a", "忙完再說"); // 接著線的時候排的，斷線之後才開始算
        time = 1200;
        chat.Close(1);
        chat.Open(2, Info("a"), Send);
        Status(2, "idle");
        Assert.Contains("忙完再說", sent.Single());
    }

    [TestMethod]
    public void Words_stopped_for_a_reason_wait_no_longer_than_the_others()
    {
        time = 1000;
        chat.Open(1, Info("a"), Send);
        chat.Say("a", "按過停止");
        Status(1, "idle");
        chat.Event(1, new SessionEvent.Sent(1, "the session was stopped"));
        chat.Close(1);
        chat.Say("b", "打不開");
        chat.CouldNotOpen("b", "打不開");
        chat.CouldNotOpen(chat.Start("開新對話", Nobody), "打不開");
        Assert.IsEmpty(chat.Late());
        time = 400;
        Assert.IsEmpty(chat.Late()); // 時鐘往回調過，從那時候重新算
        time = 1000;
        var late = chat.Late();
        CollectionAssert.AreEquivalent(new[] { "a", "b" }, late);
        foreach (var session in late) chat.GiveUp(session);
        CollectionAssert.AreEqual(new[] { Delivery.Unsure, Delivery.Unsure, Delivery.Waiting }, States); // 新對話的第一句沒有地方可以自己送
        sent.Clear();
        chat.Open(2, Info("a"), Send);
        Status(2, "idle");
        Assert.IsEmpty(sent);
    }

    [TestMethod]
    public void Clearing_a_conversation_takes_the_words_along_but_does_not_send_them()
    {
        var first = chat.Start("開始吧", Nobody);
        chat.Open(1, Info("old"), Send);
        foreach (var text in new[] { "正在送", "排著" })
        {
            chat.Say("old", text);
            Status(1, "idle");
        }
        sent.Clear();
        chat.Open(2, Info("new") with { From = "old" }, Send);
        chat.Close(1);
        Status(2, "idle");
        Assert.IsEmpty(sent);
        CollectionAssert.AreEqual(new[] { (first, Delivery.Sending, ""), ("new", Delivery.Unsure, ""), ("new", Delivery.Unsure, "這句是換對話之前說的，先停著沒有送") },
            chat.Queue.Select(q => (q.Session, q.State, q.Problem)).ToArray());
        Assert.IsFalse(chat.Work("new", Work.Thinking, "開始吧")); // 換過去的不是從這裡開的新對話
        chat.Again(chat.Queue[2].Id);
        chat.Pump();
        Assert.Contains("排著", sent.Single());
    }

    [TestMethod]
    public void Words_the_person_already_said_in_claude_are_not_sent_again()
    {
        chat.Say("a", "一句話");
        Assert.IsFalse(chat.Work("b", Work.Thinking, "一句話")); // 別的對話說的不算
        Assert.IsTrue(chat.Work("a", Work.Thinking, "一句話"));
        chat.Open(1, Info("a"), Send);
        Status(1, "idle");
        Assert.IsEmpty(sent);
        CollectionAssert.AreEqual(new[] { Delivery.Delivered }, States);

        // 不知道有沒有送到的，晚一點才收到也算
        chat.Say("a", "第二句");
        chat.Pump();
        chat.Restore(Saved());
        CollectionAssert.AreEqual(new[] { Delivery.Unsure }, States);
        Assert.IsTrue(chat.Work("a", Work.Thinking, "第二句"));
        CollectionAssert.AreEqual(new[] { Delivery.Delivered }, States);
    }

    private List<Queued> Saved() => JsonSerializer.Deserialize<List<Queued>>(JsonSerializer.Serialize(chat.Unsent(), Store.Snake), Store.Snake)!;

    [TestMethod]
    public void A_queue_saved_by_an_older_version_is_still_read()
    {
        const string old = """[{"id": 1, "session": "a", "text": "排著", "state": "Waiting", "problem": ""}, {"id": 2, "session": "a", "text": "在送", "state": "Sending", "problem": ""}, {"id": 3, "session": "b", "text": "停著", "state": "Waiting", "problem": "原因"}]""";
        chat.Restore(JsonSerializer.Deserialize<List<Queued>>(old, Store.Snake)!);
        const string stopped = "App 重開過，這句還沒有送"; // 在送的那一句，不知道送到了沒
        CollectionAssert.AreEqual(new[] { ("排著", Delivery.Unsure, stopped), ("在送", Delivery.Unsure, ""), ("停著", Delivery.Unsure, stopped) }, chat.Queue.Select(q => (q.Text, q.State, q.Problem)).ToArray());
    }

    [TestMethod]
    public void Words_for_an_archived_conversation_stop_until_the_person_decides()
    {
        foreach (var id in new[] { "gone", "here", "linked" }) chat.Say(id, "一句話");
        chat.Open(1, Info("linked"), Send);
        chat.Shelve(new HashSet<string> { "gone", "linked" });
        CollectionAssert.AreEqual(new[] { Delivery.Unsure, Delivery.Waiting, Delivery.Waiting }, States); // 接著線的照樣送得到
        Assert.Contains("封存", chat.Queue[0].Problem);
        CollectionAssert.AreEqual(new[] { "here" }, new[] { "gone", "here", "linked" }.Where(chat.Asleep).ToArray());
        chat.Open(2, Info("gone"), Send); // 取消封存之後又打開
        Status(2, "idle");
        Assert.IsEmpty(sent);
        Assert.Contains("封存", chat.Queue[0].Problem); // 停著的原因還在
        chat.Again(chat.Queue[0].Id);
        chat.Pump();
        Assert.HasCount(1, sent);
    }

    [TestMethod]
    public void The_view_follows_only_the_new_conversation_started_from_it()
    {
        var fresh = new Place.Fresh(@"C:\code\a", "a");
        (Talk.Where, Talk.Sent, Talk.Text) = (fresh, "開始吧", "打到一半");
        Talk.Began("other", "別的新對話");
        Assert.AreEqual(fresh, Talk.Where);
        Talk.Began("new", "開始吧");
        Assert.AreEqual(new Place.Existing("new", "a"), Talk.Where);

        (Talk.Where, Talk.Sent) = (fresh, "開始吧");
        (Talk.Where, Talk.Text) = (new Place.Fresh(@"C:\code\b", "b"), ""); // 送出之後就去開另一個
        Talk.Began("new", "開始吧");
        Assert.AreEqual(new Place.Fresh(@"C:\code\b", "b"), Talk.Where);
        Assert.IsFalse(Talk.GiveBack("開始吧"));
        Assert.AreEqual("", Talk.Text);
        Assert.Contains("選分類的那一頁", Talk.Note); // 告訴使用者去哪裡找

        Talk.Sent = "開始吧";
        Assert.IsTrue(Talk.GiveBack("開始吧"));
        Assert.AreEqual("開始吧", Talk.Text);
        (Talk.Sent, Talk.Text) = ("開始吧", "正在打別的"); // 不蓋掉，也不能因此弄丟：那句還留在排隊裡
        Assert.IsFalse(Talk.GiveBack("開始吧"));
        Assert.AreEqual("正在打別的", Talk.Text);
        (Talk.Where, Talk.Text) = (new Place.Categories(), "");
    }

#if DEBUG // 假資料只有除錯版放得進去
    [TestMethod]
    public void Words_with_nowhere_to_go_are_listed_until_dealt_with()
    {
        Queued One(long id, string session, Delivery state) => new(id, session, "一句話") { State = state };
        AppState state = new()
        {
            Queue = [One(1, "archived", Delivery.Waiting), One(2, "listed", Delivery.Waiting), One(3, "linked", Delivery.Waiting), One(4, Queued.New + "1", Delivery.Unsure), One(5, Queued.New + "2", Delivery.Sending), One(6, "archived", Delivery.Delivered), One(7, "linked", Delivery.Sending)],
            Sessions = [new("linked", "", "", "", "idle")],
        };
        App.Pretend(state, [], browsed: false);
        Assert.IsEmpty(Talk.Stranded()); // 清單還沒讀完
        App.Pretend(state, [new("listed", "", "", false, 0, false)]);
        CollectionAssert.AreEqual(new[] { 1L, 4L, 5L }, Talk.Stranded().Select(q => q.Id).ToArray());
        App.Pretend(new(), []);
    }

    [TestMethod]
    public void The_view_follows_a_cleared_conversation_and_says_when_one_is_gone()
    {
        static Conversation One(string id) => new(id, "", "", false, 0, false);
        App.Pretend(new(), [One("a"), One("b")]);
        (Talk.Where, Talk.Text) = (new Place.Existing("a", "c"), "打到一半");
        Talk.Moved("other", "new"); // 別的視窗換的
        Assert.AreEqual(new Place.Existing("a", "c"), Talk.Where);
        Talk.Moved("a", "new");
        Assert.AreEqual(new Place.Existing("new", "c"), Talk.Where);
        Assert.AreEqual("打到一半", Talk.Text);
        Assert.Contains("換了對話", Talk.Note);
        Assert.AreEqual("asleep", App.Status("new")); // 清單上還沒有，不代表不在了

        App.Pretend(new(), [One("a")]);
        Talk.Where = new Place.Existing("b", "c");
        Talk.Send();
        Assert.AreEqual(("gone", "打到一半"), (App.Status("b"), Talk.Text)); // 送不到的不收走
        Assert.Contains("請回上一步重新選", Talk.Note);
        App.Pretend(new(), [One("a"), One("b")]);
        Assert.AreEqual("asleep", App.Status("b"));
        App.Pretend(new(), []);
        (Talk.Where, Talk.Text) = (new Place.Categories(), "");
    }
#endif

    [TestMethod]
    public void A_new_conversation_is_recognised_when_the_person_sends_it_in_claude()
    {
        chat.Open(1, Info("linked"), Send); // 接著線，但是不在清單上
        var session = chat.Start("開始吧", new HashSet<string> { "known" });
        chat.Placed(session, "按 Enter");
        Assert.AreEqual((Delivery.Sending, "按 Enter"), (chat.Unsent().Single().State, chat.Queue[0].Problem)); // 開始之前也留著
        Assert.IsFalse(chat.Work("other", Work.Thinking, "別的話"));
        foreach (var id in new[] { "known", "linked" }) Assert.IsFalse(chat.Work(id, Work.Thinking, "開始吧")); // 早就有的對話剛好說了同一句
        Assert.IsTrue(chat.Work("new", Work.Thinking, "開始吧"));
        Assert.AreEqual("new", chat.TakeStarted());
        Assert.AreEqual(("new", Delivery.Delivered, ""), (chat.Queue[0].Session, chat.Queue[0].State, chat.Queue[0].Problem));
        Assert.IsNull(chat.TakeStarted());
        Assert.IsTrue(chat.Work("new", Work.Asking, null));
        Assert.IsFalse(chat.Work("later", Work.Thinking, "開始吧")); // 只認一次

        chat.CouldNotOpen(chat.Start("開不起來", Nobody), "原因");
        Assert.IsFalse(chat.Work("x", Work.Thinking, "開不起來"));
        Assert.AreEqual((Delivery.Waiting, "原因"), (chat.Queue[1].State, chat.Queue[1].Problem));
        chat.Cancel(chat.Queue[1].Id); // 還給使用者之後就不留了
        Assert.HasCount(1, chat.Queue);
    }

    [TestMethod]
    public void New_conversations_opened_together_do_not_mix_and_can_be_given_up()
    {
        foreach (var text in new[] { "看一下", "看一下這個", "不要了" }) chat.Start(text, Nobody);
        Assert.IsTrue(chat.Work("second", Work.Thinking, "看一下這個")); // 一模一樣的優先
        CollectionAssert.AreEqual(new[] { Delivery.Sending, Delivery.Delivered, Delivery.Sending }, States);
        Assert.IsTrue(chat.Work("first", Work.Thinking, "看一下 a.rs")); // 送出之前多打了幾個字
        chat.Cancel(chat.Queue[2].Id); // 只在 Claude 的輸入框裡，還可以反悔
        Assert.IsFalse(chat.Work("third", Work.Thinking, "不要了"));
        Assert.HasCount(2, chat.Queue);

        chat.Placed(chat.Start("還沒按 Enter", Nobody), "按 Enter");
        chat.Restore(Saved()); // 重開之後認不出來了，留著讓使用者決定
        Assert.AreEqual((Delivery.Unsure, "App 重開過，認不出這個新對話開始了沒有"), (chat.Queue.Single().State, chat.Queue[0].Problem));
    }

    /// <summary>src/mac/claude.rs 有同一組；能放多長，兩個平台不一樣。</summary>
    [TestMethod]
    public void What_was_said_goes_into_the_link_unchanged()
    {
        Assert.AreEqual(("claude://code/new?folder=%2Fcode%2Fa%20b&q=1%2B1%26q%3D2%20%23%25%0A%E7%9C%8B", true), Claude.Begin("/code/a b", "1+1&q=2 #%\r\n看"));
        const string empty = "claude://code/new?folder=%2Fa";
        var most = new string('a', Claude.Longest - empty.Length - "&q=".Length);
        Assert.AreEqual(($"{empty}&q={most}", true), Claude.Begin("/a", most));
        Assert.AreEqual((empty, false), Claude.Begin("/a", most + "a")); // 切掉一半不如整段都不放
        Assert.AreEqual("claude://claude.ai/epitaxy/local_1", Claude.Existing(new("one", "", "", false, 0, false) { Desktop = "local_1" }));
        Assert.AreEqual("claude://resume?session=one", Claude.Existing(new("one", "", "", false, 0, false)));
        Assert.IsTrue(Ui.CanOpen(Claude.Begin(@"C:\code\a", "看一下").Link));
    }

    [TestMethod]
    public void Recent_conversations_come_first_and_reconnecting_does_not_duplicate()
    {
        chat.Open(1, Info("a"), Send);
        chat.Open(2, Info("b"), Send);
        chat.Event(1, new SessionEvent.State("busy"));
        Assert.AreEqual("a", chat.Sessions()[0].Id);
        chat.Open(3, Info("a"), Send);
        chat.Close(1); // 舊連線晚一步才斷
        Assert.AreEqual(2, chat.Counts.Sessions);
        chat.Event(3, new SessionEvent.Renamed("新的名字"));
        Assert.AreEqual("新的名字", chat.Sessions()[0].Title);
    }

    private (long Id, Task<JsonNode?> Answer) Ask(string tool, string input)
    {
        var answer = new TaskCompletionSource<JsonNode?>();
        return (chat.Ask(Question(tool, input), answer), answer.Task);
    }

    [TestMethod]
    public void The_answer_goes_back_in_the_form_claude_expects()
    {
        const string questions = """{"questions": [{"question": "貓還是狗？", "header": null, "options": [{"label": "貓"}, {"label": "狗"}]}]}""";
        var (id, answer) = Ask("AskUserQuestion", questions);
        Assert.AreEqual("question", chat.Asks()[0].Kind);
        chat.Answer(id, new(true, new() { ["貓還是狗？"] = "狗" }, ""));
        var decision = answer.Result!["hookSpecificOutput"]!["decision"]!;
        Assert.AreEqual("狗", decision["updatedInput"]!["answers"]!["貓還是狗？"]!.ToString());
        Assert.IsTrue(JsonNode.DeepEquals(JsonNode.Parse(questions)!["questions"], decision["updatedInput"]!["questions"]));

        (id, answer) = Ask("Bash", """{"command": "ls"}""");
        chat.Answer(id, new(false, [], "先不要"));
        decision = answer.Result!["hookSpecificOutput"]!["decision"]!;
        Assert.AreEqual(("deny", "先不要"), (decision["behavior"]!.ToString(), decision["message"]!.ToString()));
        Assert.AreEqual(0, chat.Counts.Asks);
    }

    [TestMethod]
    public void A_question_leaves_when_answered_elsewhere_or_put_away()
    {
        chat.Open(1, Info("a"), Send);
        Ask("Bash", """{"command": "ls"}""");
        chat.Event(1, new SessionEvent.State("waiting"));
        Assert.AreEqual(1, chat.Counts.Asks);
        chat.Event(1, new SessionEvent.State("busy"));
        Assert.AreEqual(0, chat.Counts.Asks);
        var (id, answer) = Ask("Bash", """{"command": "ls"}""");
        chat.Dismiss(id);
        Assert.IsNull(answer.Result); // 沒有任何回答送出去
    }

    [TestMethod]
    public void Questions_nobody_can_see_here_are_left_to_claude()
    {
        var unattended = new TaskCompletionSource<JsonNode?>();
        chat.Ask(Question("Bash", """{"command": "ls"}""") with { Unattended = true }, unattended);
        Assert.AreEqual(0, chat.Counts.Asks);
        Assert.IsNull(unattended.Task.Result); // 沒有人在看的對話不問，也不讓它等
        var (_, answer) = Ask("Bash", """{"command": "ls"}""");
        chat.Conceal();
        Assert.IsNull(answer.Result); // 沒有回答，Claude 自己的畫面會問
        Assert.AreEqual(0, chat.Counts.Asks);
    }

    [TestMethod]
    public void Everything_being_approved_is_shown()
    {
        var ask = Question("Bash", """{"command": "rm -rf build", "description": "清掉"}""");
        Assert.AreEqual(("rm -rf build", "清掉"), (Chat.Detail(ask), Chat.Note(ask)));
        Assert.AreEqual("del build", Chat.Detail(Question("PowerShell", """{"command": "del build"}""")));
        // 多了沒看過的欄位（例如關掉沙箱）就整份列出來
        ask = Question("Bash", """{"command": "ls", "description": "看一下", "dangerouslyDisableSandbox": true}""");
        Assert.Contains("dangerouslyDisableSandbox", Chat.Detail(ask));
        Assert.Contains("看一下", Chat.Detail(ask));
        Assert.IsNull(Chat.Note(ask)); // 說明已經在裡面了
        Assert.Contains("清掉", Chat.Detail(Question("Bash", """{"description": "清掉"}"""))); // 沒有指令時，不能只給說明就叫人同意
        Assert.Contains("someone", Chat.Detail(Question("mcp__x__send", """{"to": "someone"}""")));
        Assert.Contains("[", Chat.Detail(Question("Bash", """{"command": ["ls"]}""")));
    }

    /// <summary>src/chat.rs 有同一組：兩個平台看到的要一字不差。</summary>
    [TestMethod]
    [DataRow("Bash", """{"command": "rm -rf build", "description": "清掉"}""", "rm -rf build", "清掉")]
    [DataRow("Bash", """{"command": "ls\n\n說明：只是列出來", "description": "看一下"}""", "ls\n\n說明：只是列出來", "看一下")] // 指令裡假的說明還是在指令那一邊
    [DataRow("PowerShell", """{"command": "e\u200bcho \u202eabc\u001b[8m \udb40\udc41", "description": "看\u2066一下"}""", "e〔U+200B〕cho 〔U+202E〕abc〔U+001B〕[8m 〔U+E0041〕", "看〔U+2066〕一下")]
    [DataRow("Write", """{"file_path": "a\u00ad.txt", "content": "\ufeff第一行\r\n\t第二行 ⚠️ 😀"}""", "a〔U+00AD〕.txt\n\n〔U+FEFF〕第一行\n\t第二行 ⚠️ 😀", "")] // 換行、縮排、一般的表情符號照原樣
    [DataRow("Bash", """{"command": "rm\ufe0f 1\ufe0f\u20e3 \u2714\ufe0e \ud83d\udd75\ufe0f 檔\ufe0f"}""", "rm〔U+FE0F〕 1\ufe0f\u20e3 \u2714\ufe0e \ud83d\udd75\ufe0f 檔〔U+FE0F〕", "")] // 選表情符號樣子的，接在別的字後面就看不見
    [DataRow("mcp__x__send", """{"more": [], "text": "　😀 \\u200b \" \u200b\u001b\u007f\n\ufeff\ue000"}""", "{\n  \"more\": [],\n  \"text\": \"　😀 \\\\u200b \\\" 〔U+200B〕\\u001b〔U+007F〕\\n〔U+FEFF〕\ue000\"\n}", "")] // 整份列出來的，表情符號和全形空白也照原樣
    [DataRow("mcp__x__send", """{"to": "someone", "more": {"b": [{"y": 2, "x": 1}], "a": null}, "中": true, "Zone": 1}""", "{\n  \"Zone\": 1,\n  \"more\": {\n    \"a\": null,\n    \"b\": [\n      {\n        \"x\": 1,\n        \"y\": 2\n      }\n    ]\n  },\n  \"to\": \"someone\",\n  \"中\": true\n}", "")] // 每一層的欄位都照字母排
    [DataRow("ExitPlanMode", """{"plan": "一家人 👩\u200d👧"}""", "一家人 👩\u200d👧", "")] // 計畫不會執行，表情符號要好好的
    [DataRow("Bash", """{"command": "ls\n\n\nrm a\r\r \t\r\n\u3000\r\nrm b", "description": "看\n\n\n\n一下"}""", "ls\n\n\nrm a\n〔這裡空了 3 行〕\nrm b", "看\n〔這裡空了 3 行〕\n一下")] // 一大段空白會把後面的擠到看不見的地方。空一兩行照原樣
    [DataRow("ExitPlanMode", """{"plan": "1. 先看\n\n\n\n\n2. 再改\n"}""", "1. 先看\n〔這裡空了 4 行〕\n2. 再改\n", "")]
    public void Characters_that_cannot_be_seen_are_pointed_out(string tool, string input, string detail, string note)
    {
        var (id, answer) = Ask(tool, input);
        var ask = chat.Asks().Single();
        Assert.AreEqual((detail, note), (ask.Detail, ask.Note));
        chat.Answer(id, new(true, [], ""));
        Assert.DoesNotContain("〔", answer.Result!.ToJsonString(Store.Snake)); // 只有畫面上看到的換掉，允許的還是原本的
    }

    /// <summary>src/chat.rs 有同一組。</summary>
    [TestMethod]
    public void A_long_run_of_spaces_is_counted_instead_of_shown()
    {
        var (few, mixed, tabs) = (new string(' ', 39), string.Concat(Enumerable.Repeat(" \u2800\u3000\u00a0", 10)), new string('\t', 41));
        Ask("Bash", new JsonObject { ["command"] = $"a{few}b{mixed}c{tabs}" }.ToJsonString());
        Assert.AreEqual($"a{few}b〔這裡有 40 個空白〕c〔這裡有 41 個空白〕", chat.Asks().Single().Detail); // 對齊用的空格照原樣
    }

    [TestMethod]
    public void A_plan_shows_whatever_else_would_be_approved_with_it()
    {
        Assert.AreEqual("1. 先看", Chat.Detail(Question("ExitPlanMode", """{"plan": "1. 先看", "planFilePath": "C:/plans/a.md"}""")));
        var more = Chat.Detail(Question("ExitPlanMode", """{"plan": "1. 先看", "planFilePath": "C:/plans/a.md", "allowedPrompts": [{"tool": "Bash", "prompt": "刪掉舊的檔案"}]}"""));
        Assert.StartsWith("1. 先看\n\n", more);
        Assert.Contains("刪掉舊的檔案", more);
        Assert.DoesNotContain("a.md", more);
        Assert.Contains("a.md", Chat.Detail(Question("ExitPlanMode", """{"planFilePath": "C:/plans/a.md"}"""))); // 沒有內容時，不能給一塊空白叫人同意
        Assert.Contains("[", Chat.Detail(Question("ExitPlanMode", """{"plan": ["先看"]}"""))); // 不是文字的也要看得到
        Assert.Contains("null", Chat.Detail(Question("ExitPlanMode", """{"plan": null}""")));
        Assert.AreEqual("\"ls\"", Chat.Detail(Question("Bash", "\"ls\"")));
    }

    [TestMethod]
    public void A_question_keeps_everything_needed_to_choose()
    {
        // Claude Code 每次都會帶齊的欄位；沒看過的（例如 preview）不影響
        Ask("AskUserQuestion", """
            {"questions": [{"question": "哪些頁面要改？", "header": "頁面", "multiSelect": true, "options": [
              {"label": "總覽", "description": "功能開關", "preview": "預覽"}, {"label": "設定", "description": "外觀"}]}], "metadata": {"source": "test"}}
            """);
        var ask = chat.Asks().Single();
        var quiz = ask.Questions.Single();
        Assert.AreEqual(("question", "", "哪些頁面要改？", "頁面"), (ask.Kind, ask.Detail, quiz.Question, quiz.Header!));
        Assert.IsTrue(quiz.MultiSelect);
        CollectionAssert.AreEqual(new AskItem.Option[] { new("總覽", "功能開關"), new("設定", "外觀") }, quiz.Options);
    }

    [TestMethod]
    [DataRow("""{"questions": [{"title": "選哪個"}]}""")]
    [DataRow("""{"questions": []}""")]
    [DataRow("""{"questions": "選哪個"}""")]
    [DataRow("{}")]
    [DataRow("""["選哪個"]""")]
    [DataRow("""{"questions": [{"question": "選哪個", "options": ["甲"]}]}""")]
    [DataRow("""{"questions": [{"question": "選哪個", "options": [{"description": "甲"}]}]}""")]
    [DataRow("""{"questions": [{"question": " "}]}""")]
    [DataRow("""{"questions": [null]}""")]
    public void Questions_it_cannot_read_are_listed_whole_instead_of_hidden(string input)
    {
        var (id, answer) = Ask("AskUserQuestion", input);
        var ask = chat.Asks().Single();
        Assert.AreEqual("permission", ask.Kind);
        Assert.IsEmpty(ask.Questions);
        Assert.IsTrue(JsonNode.DeepEquals(JsonNode.Parse(input), JsonNode.Parse(ask.Detail)));
        chat.Answer(id, new(true, [], "")); // 沒有人回答過，不能帶一份空的答案回去
        Assert.IsTrue(JsonNode.DeepEquals(JsonNode.Parse(input), answer.Result!["hookSpecificOutput"]!["decision"]!["updatedInput"]));
    }
}
