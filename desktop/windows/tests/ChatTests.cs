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
        var saved = JsonSerializer.Deserialize<List<Queued>>(JsonSerializer.Serialize(chat.Unsent(), Store.Snake), Store.Snake)!;
        chat = new(() => time);
        chat.Restore(saved);
        CollectionAssert.AreEqual(new[] { "a" }, chat.Unreachable());
        chat.Open(2, Info("a"), Send);
        CollectionAssert.AreEqual(new[] { Delivery.Waiting }, States); // 還不知道對方忙不忙
        Status(2, "idle");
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
        chat.Starting(chat.Take("old")!, "", "/a");
        Assert.IsTrue(chat.Work("copy", Work.Thinking, "醒來"));
        Assert.AreEqual(("copy", Delivery.Delivered), (chat.Queue[0].Session, chat.Queue[0].State));
    }

    [TestMethod]
    public void A_new_conversation_is_recognised_before_it_connects()
    {
        chat.Starting("開始吧", "名字", "/a");
        Assert.IsFalse(chat.Work("other", Work.Thinking, "別的話"));
        Assert.IsTrue(chat.Work("new", Work.Thinking, "開始吧"));
        Assert.AreEqual(new Started("new", "名字", "/a"), chat.TakeStarted());
        Assert.IsNull(chat.TakeStarted());
        Assert.IsTrue(chat.Work("new", Work.Asking, null));
        Assert.IsFalse(chat.Work("later", Work.Thinking, "開始吧")); // 只認一次
        chat.Starting("開不起來", "", "/a");
        chat.CouldNotStart("開不起來");
        Assert.IsFalse(chat.Work("x", Work.Thinking, "開不起來"));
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
    public void Everything_being_approved_is_shown()
    {
        Assert.AreEqual("rm -rf build\n\n清掉", Chat.Detail(Question("Bash", """{"command": "rm -rf build", "description": "清掉"}""")));
        Assert.AreEqual("del build", Chat.Detail(Question("PowerShell", """{"command": "del build"}""")));
        // 多了沒看過的欄位（例如關掉沙箱）就整份列出來
        Assert.Contains("dangerouslyDisableSandbox", Chat.Detail(Question("Bash", """{"command": "ls", "dangerouslyDisableSandbox": true}""")));
        Assert.Contains("someone", Chat.Detail(Question("mcp__x__send", """{"to": "someone"}""")));
        Assert.Contains("[", Chat.Detail(Question("Bash", """{"command": ["ls"]}""")));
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
}
