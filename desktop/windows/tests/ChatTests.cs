// 對話、排隊送話、問題與回答的規則，跟 src/chat.rs 的測試一一對應：改了一邊，兩邊都要改。
using System.Text.Json;
using System.Text.Json.Nodes;

namespace AssistantArthurDesktop;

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

    /// <summary>從 App 叫醒一個休息中的對話。known 是那時候已經有的其他對話。</summary>
    private void Wake(string session, params string[] known) => chat.Starting(session, chat.Take(session)!, "", "/a", known.Append(session).ToHashSet());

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
    public void Nothing_is_lost_when_the_connection_or_the_app_goes_away()
    {
        chat.Open(1, Info("a"), Send);
        chat.Say("a", "一句話");
        Status(1, "idle");
        CollectionAssert.AreEqual(new[] { Delivery.Sending }, States);
        chat.Close(1);
        CollectionAssert.AreEqual(new[] { Delivery.Waiting }, States);
        CollectionAssert.AreEqual(new[] { "a" }, chat.Unreachable());
        chat.Open(2, Info("a"), Send);
        CollectionAssert.AreEqual(new[] { Delivery.Waiting }, States); // 還不知道對方忙不忙
        chat.Close(2);

        // 重開 App：留著，但是不自己送，也不自己叫醒對話。使用者按了才送
        var saved = Saved();
        chat = new(() => time);
        chat.Restore(saved);
        Assert.AreEqual((Delivery.Unsure, "App 重開過，這句還沒有送"), (chat.Queue.Single().State, chat.Queue[0].Problem));
        Assert.IsEmpty(chat.Unreachable());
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
        chat.PutBack("a", "");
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
    public void Waking_into_a_copy_moves_the_queue_along()
    {
        chat.Say("old", "醒來");
        Wake("old");
        Assert.IsTrue(chat.Work("copy", Work.Thinking, "醒來"));
        Assert.AreEqual(("copy", Delivery.Delivered), (chat.Queue[0].Session, chat.Queue[0].State));
        Assert.IsNull(chat.TakeStarted()!.First); // 不是新對話，正在開新對話的畫面不能跟著換
    }

    [TestMethod]
    public void The_same_words_typed_elsewhere_are_not_the_conversation_being_woken()
    {
        foreach (var id in new[] { "a", "b" }) chat.Say(id, "繼續");
        Wake("a", "b", "c");
        Wake("b", "a", "c");
        Assert.IsFalse(chat.Work("c", Work.Thinking, "繼續")); // 使用者自己在 Claude 打的
        Assert.IsNull(chat.TakeStarted());
        Assert.IsTrue(chat.Work("b", Work.Thinking, "繼續")); // 兩個都在等同一句時，看編號
        Assert.AreEqual("b", chat.TakeStarted()!.Id);
        CollectionAssert.AreEqual(new[] { ("a", Delivery.Sending), ("b", Delivery.Delivered) }, chat.Queue.Select(q => (q.Session, q.State)).ToArray());
        Assert.IsTrue(chat.Work("a", Work.Thinking, "繼續"));
    }

    [TestMethod]
    public void Words_nobody_reported_receiving_are_left_for_the_person_to_decide()
    {
        chat.Say("a", "/compact");
        Wake("a");
        chat.Say("a", "第二句");
        chat.Open(1, Info("a"), Send);
        Status(1, "busy");
        Status(1, "idle"); // 做完一輪不代表是這一句
        time = 500; // 指令自己花了很久，做完才開始算
        chat.Launched("a");
        time = 619;
        Assert.IsEmpty(chat.Late());
        time = 620;
        CollectionAssert.AreEqual(new[] { "a" }, chat.Late());
        Assert.IsEmpty(sent);
        chat.GiveUp("a");
        Assert.IsEmpty(chat.Late());
        chat.Pump();
        Assert.Contains("第二句", sent.Single()); // 不擋後面的話
        CollectionAssert.AreEqual(new[] { Delivery.Unsure, Delivery.Sending }, States);
        chat.Event(1, new SessionEvent.Sent(1));

        // 做完一輪、斷線重連、重開 App，都不會自己再送
        Status(1, "busy");
        Status(1, "idle");
        chat.Close(1);
        chat.Restore(Saved());
        chat.Open(2, Info("a"), Send);
        Status(2, "idle");
        Assert.HasCount(1, sent);
        CollectionAssert.AreEqual(new[] { Delivery.Unsure }, States);

        chat.Again(chat.Queue[0].Id);
        chat.Pump();
        Assert.Contains("/compact", sent[1]);
        chat.Restore(Saved());
        chat.Say("a", "不送的");
        Wake("a");
        chat.GiveUp("a");
        foreach (var one in chat.Queue.ToArray()) chat.Cancel(one.Id);
        Assert.IsEmpty(chat.Queue);
    }

    private List<Queued> Saved() => JsonSerializer.Deserialize<List<Queued>>(JsonSerializer.Serialize(chat.Unsent(), Store.Snake), Store.Snake)!;

    [TestMethod]
    public void A_command_that_never_ends_does_not_hold_the_words_for_ever()
    {
        chat.Say("a", "一句話");
        Wake("a");
        time = 599;
        Assert.IsEmpty(chat.Late());
        time = 600;
        CollectionAssert.AreEqual(new[] { "a" }, chat.Late());
    }

    [TestMethod]
    public void Words_that_arrive_after_all_count_as_delivered()
    {
        chat.Say("a", "一句話");
        Wake("a");
        chat.GiveUp("a");
        Assert.IsFalse(chat.Work("b", Work.Thinking, "一句話")); // 別的對話說的不算
        Assert.IsTrue(chat.Work("a", Work.Thinking, "一句話"));
        CollectionAssert.AreEqual(new[] { Delivery.Delivered }, States);
    }

    [TestMethod]
    public void Words_given_to_a_woken_conversation_are_not_sent_again_when_its_line_drops()
    {
        chat.Say("a", "一句話");
        Wake("a");
        chat.Open(1, Info("a"), Send);
        chat.Close(1);
        CollectionAssert.AreEqual(new[] { Delivery.Sending }, States);
        Assert.IsEmpty(chat.Unreachable());

        Chat later = new(() => time); // 這時候重開 App 也一樣
        later.Restore(Saved());
        later.Open(2, Info("a"), Send);
        later.Event(2, new SessionEvent.State("idle"));
        later.Pump();
        Assert.IsEmpty(sent);
        Assert.AreEqual(Delivery.Unsure, later.Queue[0].State);

        chat.CouldNotStart("a", "沒有成功"); // 指令說沒有成功，才確定沒送到
        Assert.AreEqual((Delivery.Waiting, "沒有成功"), (chat.Queue[0].State, chat.Queue[0].Problem));
    }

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
        CollectionAssert.AreEqual(new[] { "here" }, chat.Unreachable());
        chat.Open(2, Info("gone"), Send); // 取消封存之後又打開
        Status(2, "idle");
        Assert.IsEmpty(sent);
        Assert.Contains("封存", chat.Queue[0].Problem); // 停著的原因還在
        chat.Again(chat.Queue[0].Id);
        chat.Pump();
        Assert.HasCount(1, sent);
    }

    [TestMethod]
    public void A_turn_asked_from_here_counts_as_work_even_when_the_conversation_never_connected()
    {
        chat.Say("a", "一句話");
        Wake("a");
        chat.Work("a", Work.Thinking, "一句話");
        time = 7199;
        Assert.IsTrue(chat.Working("a"));
        time = 7200; // 被中斷的不會說做完，不能一直等
        Assert.IsFalse(chat.Working("a"));
        time = 100;
        chat.Work("a", Work.Done, null);
        Assert.IsFalse(chat.Working("a"));
        chat.Open(1, Info("a"), Send); // 接上的看它自己說的
        Status(1, "busy");
        Assert.IsTrue(chat.Working("a"));
        Status(1, "idle");
        Assert.IsFalse(chat.Working("a"));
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
            Queue = [One(1, "archived", Delivery.Waiting), One(2, "listed", Delivery.Waiting), One(3, "linked", Delivery.Waiting), One(4, Queued.New + "1", Delivery.Unsure), One(5, Queued.New + "2", Delivery.Sending), One(6, "archived", Delivery.Delivered)],
            Sessions = [new("linked", "", "", "", "idle")],
        };
        App.Pretend(state, [], browsed: false);
        Assert.IsEmpty(Talk.Stranded()); // 清單還沒讀完
        App.Pretend(state, [new("listed", "", "", false, 0, false)]);
        CollectionAssert.AreEqual(new[] { 1L, 4L }, Talk.Stranded().Select(q => q.Id).ToArray());
        App.Pretend(new(), []);
    }
#endif

    [TestMethod]
    public void A_new_conversation_is_recognised_before_it_connects()
    {
        chat.Start("開始吧", "名字", "/a", new HashSet<string> { "known" });
        Assert.HasCount(1, chat.Unsent()); // 開始之前也留著
        Assert.IsFalse(chat.Work("other", Work.Thinking, "別的話"));
        Assert.IsFalse(chat.Work("known", Work.Thinking, "開始吧")); // 早就有的對話剛好說了同一句
        Assert.IsTrue(chat.Work("new", Work.Thinking, "開始吧"));
        Assert.AreEqual(new Started("new", "名字", "/a", "開始吧"), chat.TakeStarted());
        Assert.AreEqual(("new", Delivery.Delivered), (chat.Queue[0].Session, chat.Queue[0].State));
        Assert.IsNull(chat.TakeStarted());
        Assert.IsTrue(chat.Work("new", Work.Asking, null));
        Assert.IsFalse(chat.Work("later", Work.Thinking, "開始吧")); // 只認一次
        var failed = chat.Start("開不起來", "", "/a", Nobody);
        chat.CouldNotStart(failed, "原因");
        Assert.IsFalse(chat.Work("x", Work.Thinking, "開不起來"));
        Assert.AreEqual((Delivery.Waiting, "原因"), (chat.Queue[1].State, chat.Queue[1].Problem));
        chat.Cancel(chat.Queue[1].Id); // 還給使用者之後就不留了
        Assert.HasCount(1, chat.Queue);
    }

    [TestMethod]
    public void New_conversations_opened_together_do_not_mix_and_never_start_twice()
    {
        var (one, two) = (chat.Start("第一個", "", "/a", Nobody), chat.Start("第二個", "", "/b", Nobody));
        chat.GiveUp(one);
        CollectionAssert.AreEqual(new[] { Delivery.Unsure, Delivery.Sending }, States);
        Assert.IsTrue(chat.Work("new", Work.Thinking, "第二個"));
        chat.Start("第三個", "", "/c", Nobody);
        chat.Restore(Saved()); // 重開之後認不出來了，不能自己再開一個
        CollectionAssert.AreEqual(new[] { Delivery.Unsure, Delivery.Unsure }, States);
        Assert.IsEmpty(chat.Unreachable());
        Assert.AreNotEqual(one, two);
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
        return (chat.Ask(Question(tool, input), answer, []), answer.Task);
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
    [DataRow("background", 1)]
    [DataRow("scheduled", 0)]
    public void An_unattended_conversation_is_asked_about_only_when_the_app_started_it(string session, int asked)
    {
        var answer = new TaskCompletionSource<JsonNode?>();
        chat.Ask(Question("Bash", """{"command": "ls"}""") with { Session = session, Unattended = true }, answer, ["background"]);
        Assert.AreEqual(asked, chat.Counts.Asks);
        Assert.AreEqual(asked == 0, answer.Task.IsCompleted); // 不問的馬上放掉，不要讓它等
    }

    [TestMethod]
    [DataRow("background", true)]
    [DataRow("a", false)]
    public void Putting_away_a_question_nobody_else_can_ask_does_not_leave_claude_waiting(string session, bool told)
    {
        var answer = new TaskCompletionSource<JsonNode?>();
        var id = chat.Ask(Question("Bash", """{"command": "ls"}""") with { Session = session }, answer, []);
        Assert.AreEqual(told, chat.PutAway(id, ["background"]));
        Assert.AreEqual(told ? "deny" : null, (string?)answer.Task.Result?["hookSpecificOutput"]?["decision"]?["behavior"]);
        Assert.AreEqual(0, chat.Counts.Asks);
    }

    [TestMethod]
    public void Hiding_the_character_leaves_only_the_questions_nobody_else_can_ask()
    {
        var (_, answer) = Ask("Bash", """{"command": "ls"}""");
        var kept = new TaskCompletionSource<JsonNode?>();
        var id = chat.Ask(Question("Bash", """{"command": "ls"}""") with { Session = "background" }, kept, []);
        chat.Conceal(["background"]);
        Assert.IsTrue(answer.IsCompleted);
        Assert.IsNull(answer.Result); // 沒有回答，Claude 自己的畫面會問
        Assert.AreEqual(1, chat.Counts.Asks);
        chat.Answer(id, new(true, [], ""));
        Assert.IsNotNull(kept.Task.Result);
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

    [TestMethod]
    public void A_name_is_short_and_never_looks_like_an_option()
    {
        Assert.AreEqual("dangerously 幫我 看一下", Claude.Name("--dangerously 幫我\n看一下"));
        Assert.AreEqual(24, Claude.Name(new('字', 100)).Length);
        Assert.AreEqual(23, Claude.Name(new string('字', 23) + "😀後面").Length); // 表情符號不能切一半
    }

    [TestMethod]
    public void An_answer_it_cannot_read_does_not_mean_nobody_has_the_conversation_open()
    {
        Assert.IsTrue(Claude.Lists("""[null, 1, {"sessionId": null}, {"sessionId": "one"}]""", "one"));
        Assert.IsFalse(Claude.Lists("""[{"sessionId": "one"}]""", "two"));
        Assert.IsFalse(Claude.Lists("[]", "one"));
        foreach (var answer in new[] { "", "沒有對話", "null", "\"one\"", """{"agents": []}""" })
            Assert.Contains("查不到正在執行的對話", Assert.ThrowsExactly<ServiceError>(() => Claude.Lists(answer, "one"), answer).Message);
    }

    [TestMethod]
    public void A_program_that_takes_too_long_is_ended_but_what_it_started_goes_on()
    {
        var folder = Directory.CreateTempSubdirectory("aad-");
        var (said, after) = (Path.Combine(folder.FullName, "said.txt"), Path.Combine(folder.FullName, "after.txt"));
        Assert.ThrowsExactly<TimeoutException>(() => Command.Run(Path.Combine(Environment.SystemDirectory, "cmd.exe"), ["/c", "ping -n 5 127.0.0.1 > said.txt & echo done > after.txt"], folder.FullName, limit: TimeSpan.FromSeconds(1)).GetAwaiter().GetResult());
        Thread.Sleep(500);
        Assert.ThrowsExactly<IOException>(() => File.Delete(said)); // 它打開的那一個還在寫
        while (File.Exists(said))
        {
            try { File.Delete(said); }
            catch (IOException) { Thread.Sleep(100); }
        }
        Thread.Sleep(200);
        Assert.IsFalse(File.Exists(after)); // 它自己結束了，後面那一步沒有做
        for (var round = 0; folder.Exists; round++, folder.Refresh())
        {
            try { folder.Delete(true); }
            catch (IOException) when (round < 50) { Thread.Sleep(100); }
        }
    }
}
