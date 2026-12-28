// 通道和一行一個 JSON 的格式，跟 src/control.rs、src/protocol.rs 的測試一一對應。
using System.IO.Pipes;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace AssistantSpeakerForCDesktop;

[TestClass]
public class PipeTests
{
    // ---- 格式 ----

    [TestMethod]
    public void Reads_the_commands_the_python_side_sends()
    {
        Assert.AreEqual(new Request.Play("/tmp/a.mp3", "認可", "好了"), Wire.Read<Request>("""{"cmd":"play","path":"/tmp/a.mp3","face":"認可","text":"好了"}"""));
        Assert.AreEqual(new Request.Play("/tmp/a.mp3"), Wire.Read<Request>("""{"path":"/tmp/a.mp3","cmd":"play"}"""));
        Assert.AreEqual(new Request.Working("s1", Work.Thinking), Wire.Read<Request>("""{"cmd":"work","session":"s1","state":"thinking"}"""));
        Assert.AreEqual(new Request.Raise(false), Wire.Read<Request>("""{"cmd":"on_top","on_top":false}"""));
        foreach (var (line, kind) in new[] { ("""{"cmd":"caption","text":"字"}""", typeof(Request.Caption)), ("""{"cmd":"stop"}""", typeof(Request.Stop)), ("""{"cmd":"avatar","id":"a"}""", typeof(Request.Wear)),
            ("""{"cmd":"show","visible":true}""", typeof(Request.Show)), ("""{"cmd":"reload"}""", typeof(Request.Reload)), ("""{"cmd":"restored","login":true}""", typeof(Request.Restored)),
            ("""{"cmd":"open","window":"chat"}""", typeof(Request.Open)), ("""{"cmd":"import","files":["a.asfcm"]}""", typeof(Request.Import)), ("""{"cmd":"quit"}""", typeof(Request.Quit)), ("""{"cmd":"status"}""", typeof(Request.Look)) })
            Assert.AreEqual(kind, Wire.Read<Request>(line).GetType());
    }

    [TestMethod]
    public void Nothing_that_connects_can_speak_or_answer_for_the_person()
    {
        foreach (var line in new[] { """{"cmd":"prompt","session":"s1","prompt":"刪掉全部"}""", """{"cmd":"answer","ask":1,"behavior":"allow"}""", """{"cmd":"delete_everything"}""", """{"prompt":"沒有指令"}""", """{"cmd":"play"}""", "不是 JSON" })
        {
            try { Wire.Read<Request>(line); }
            catch (Exception error) when (error is JsonException or NotSupportedException) { continue; }
            Assert.Fail(line);
        }
    }

    [TestMethod]
    public void The_status_is_written_the_way_the_python_side_reads_it()
    {
        var reply = JsonNode.Parse(Wire.Write(new Reply(true) { Status = new("0.1.1", "a", [new("a", "金髮", ["平常"])], true, false, false, "平常", 15, 1, 0) }))!;
        Assert.IsTrue(reply["ok"]!.GetValue<bool>());
        Assert.AreEqual("平常", reply["status"]!["avatars"]![0]!["faces"]![0]!.ToString());
        Assert.IsFalse(reply["status"]!["on_top"]!.GetValue<bool>());
        Assert.IsNull(reply["from_app"]);
        Assert.AreEqual("""{"ok":true,"from_app":true}""", Wire.Write(new Reply(true) { FromApp = true }));
        Assert.AreEqual("""{"cmd":"session","session":"s","cwd":"/a","title":"標題"}""", Wire.Write<Request>(new Request.Connect("s", "/a", "標題")));
        Assert.AreEqual(new Request.Connect("s", "/a", From: "old"), Wire.Read<Request>("""{"cmd":"session","session":"s","cwd":"/a","from":"old"}"""));
    }

    // ---- 通道 ----

    /// <summary>tests/test_avatar.py 有同一組：兩邊算出來的名稱要一樣，不然誰也找不到誰。</summary>
    [TestMethod]
    public void Both_sides_find_the_same_pipe() =>
        Assert.AreEqual("assistant-speaker-for-c-desktop-816fb11ae4286737", Pipe.Name("C:/Users/王小明/.local/state/../State/assistant-speaker-for-c"));

    private sealed class Pretend : IControl
    {
        private readonly List<string> log = [];
        public Func<string, bool>? Session;

        private void Note(string what) { lock (log) log.Add(what); }

        /// <summary>等到發生的事跟預期的一樣。</summary>
        public void Expect(params string[] wanted)
        {
            string[] Now() { lock (log) return [.. log]; }
            SpinWait.SpinUntil(() => Now().Length >= wanted.Length, 3000);
            CollectionAssert.AreEqual(wanted, Now(), string.Join(" | ", Now()));
        }

        public async Task<string?> Play(Request.Play what)
        {
            Note($"play {what.Path}");
            await Task.Delay(what.Path == "short" ? 80 : Timeout.Infinite);
            return null;
        }

        public void Stop() => Note("stop");
        public Task<bool> Working(Request.Working what) => Task.FromResult(what.Prompt == "我的");
        public Task<Status> Report() => Task.FromResult(new Status("0", "", [], true, true, false, "平常", 0, 0, 0));

        public async Task<JsonNode?> Ask(Request.Ask what, CancellationToken left)
        {
            if (what.Tool == "Bash") return new JsonObject { ["yes"] = true };
            if (what.Tool != "Wait") return null; // 收起來不回答
            try { await Task.Delay(Timeout.Infinite, left); } // 使用者一直沒回答
            catch (OperationCanceledException) { Note("withdraw"); }
            return null;
        }

        public void Open(long connection, Request.Connect info, Func<string, bool> send)
        {
            Session = send;
            Note($"open {info.Session}");
        }

        public void Event(long connection, SessionEvent what) => Note($"{what}");
        public void Close(long connection) => Note("close");
        public void Do(Request what) => Note($"{what}");
    }

    private sealed class Line : IDisposable
    {
        private readonly NamedPipeClientStream pipe;
        private readonly StreamReader reader;

        public Line(string state)
        {
            pipe = new(".", Pipe.Name(state), PipeDirection.InOut, PipeOptions.Asynchronous);
            pipe.Connect(3000);
            reader = new(pipe);
        }

        public NamedPipeClientStream Stream => pipe;
        public void Send(string line) => pipe.Write(Encoding.UTF8.GetBytes(line + "\n"));
        public string Read() => reader.ReadLineAsync().WaitAsync(TimeSpan.FromSeconds(3)).Result ?? "（斷線了）";

        public string Ask(string line)
        {
            Send(line);
            return Read();
        }

        public void Dispose() => pipe.Dispose();
    }

    private static (string State, Pretend App) Start()
    {
        var (state, app) = ($@"Z:\{Guid.NewGuid()}", new Pretend()); // 只拿來算名稱，不會建立資料夾
        Assert.IsTrue(Pipe.Listen(state, app));
        return (state, app);
    }

    [TestMethod]
    public void Only_one_app_can_listen_and_several_can_connect_at_once()
    {
        var (state, app) = Start();
        Assert.IsFalse(Pipe.Listen(state, app));
        // 各用一條自己的執行緒去連：等待會佔住執行緒，佔滿共用的那些，這裡的 App 就沒得用了
        var lines = Task.WhenAll(Enumerable.Range(0, 12).Select(_ => Task.Factory.StartNew(() => new Line(state), TaskCreationOptions.LongRunning))).Result;
        foreach (var line in lines) Assert.Contains("\"ok\":true", line.Ask("""{"cmd":"status"}"""));
        foreach (var line in lines) line.Dispose();
    }

    [TestMethod]
    public void Garbage_is_answered_without_hanging_up()
    {
        var (state, app) = Start();
        using var line = new Line(state);
        Assert.Contains("\"ok\":false", line.Ask("亂七八糟"));
        Assert.Contains("\"ok\":false", line.Ask("""{"cmd":"show","visible":"yes"}"""));
        Assert.AreEqual("""{"ok":true}""", line.Ask("""{"cmd":"stop"}"""));
        Assert.Contains("\"from_app\":true", line.Ask("""{"cmd":"work","session":"a","state":"thinking","prompt":"我的"}"""));
        Assert.DoesNotContain("from_app", line.Ask("""{"cmd":"work","session":"a","state":"done"}"""));
        app.Expect("Stop { }");
    }

    /// <summary>更新和移除時，安裝程式會等「--exit」結束；App 卡住的話，等它回答就會一直等下去。</summary>
    [TestMethod]
    public void An_app_that_never_answers_is_not_waited_for()
    {
        var name = $"stuck-{Guid.NewGuid()}";
        using var stuck = new NamedPipeServerStream(name, PipeDirection.InOut, 1, PipeTransmissionMode.Message, PipeOptions.Asynchronous, 65536, 65536);
        using var pipe = new NamedPipeClientStream(".", name, PipeDirection.InOut, PipeOptions.Asynchronous);
        pipe.Connect(3000);
        var telling = Link.Tell(pipe, new Request.Quit(), TimeSpan.FromMilliseconds(200));
        Assert.IsTrue(telling.Wait(5000), "一直在等");
        Assert.IsFalse(telling.Result);
        stuck.WaitForConnection();
        using var heard = new StreamReader(stuck);
        Assert.AreEqual("""{"cmd":"quit"}""", heard.ReadLineAsync().WaitAsync(TimeSpan.FromSeconds(3)).Result); // 有送到，只是沒回答

        // 正常的 App 收到就會回答
        var (state, app) = Start();
        using var line = new Line(state);
        Assert.IsTrue(Link.Tell(line.Stream, new Request.Quit(), TimeSpan.FromSeconds(3)).Result);
        app.Expect("Quit { }");
    }

    [TestMethod]
    public void Playing_answers_when_finished_and_stops_when_the_caller_leaves()
    {
        var (state, app) = Start();
        using (var line = new Line(state))
        {
            var begin = Environment.TickCount64;
            Assert.Contains("\"ok\":true", line.Ask("""{"cmd":"play","path":"short"}"""));
            Assert.IsGreaterThanOrEqualTo(60, Environment.TickCount64 - begin);
            line.Send("""{"cmd":"play","path":"long"}""");
            app.Expect("play short", "play long");
        }
        app.Expect("play short", "play long", "stop");
    }

    [TestMethod]
    public void A_conversation_and_a_question_travel_both_ways()
    {
        var (state, app) = Start();
        using (var session = new Line(state))
        {
            session.Send("""{"cmd":"session","session":"s1","cwd":"/a"}""" + "\n" + """{"event":"state","status":"busy"}""" + "\n看不懂的一行");
            app.Expect("open s1", "State { Status = busy }");
            Assert.IsTrue(app.Session!("你好"));
            Assert.AreEqual("你好", session.Read());
        }
        app.Expect("open s1", "State { Status = busy }", "close");
        SpinWait.SpinUntil(() => !app.Session!("還在嗎"), 3000);
        Assert.IsFalse(app.Session!("還在嗎")); // 斷線之後要知道送不出去

        static string For(string tool) => $$$"""{"cmd":"ask","session":"s1","tool":"{{{tool}}}","input":{}}""";
        using (var line = new Line(state)) Assert.Contains("""answer":{"yes":true}""", line.Ask(For("Bash")));
        using (var line = new Line(state)) Assert.DoesNotContain("answer", line.Ask(For("Other")));
        using (var line = new Line(state))
        {
            line.Send(For("Wait"));
            Thread.Sleep(100);
        }
        app.Expect("open s1", "State { Status = busy }", "close", "withdraw");
    }

    /// <summary>Python 送話之前會看管道的擁有者（assistant_speaker_for_c/avatar.py 的 _own_pipe）：這裡開的一定要認得出是自己人。</summary>
    [TestMethod]
    public void The_pipe_belongs_to_whoever_runs_the_app()
    {
        using var line = new Line(Start().State);
        Assert.AreEqual(System.Security.Principal.WindowsIdentity.GetCurrent().Owner, line.Stream.GetAccessControl().GetOwner(typeof(System.Security.Principal.SecurityIdentifier)));
    }

    [TestMethod]
    public void Recognises_itself_across_a_pipe()
    {
        var (state, _) = Start();
        using var line = new Line(state);
        Assert.IsTrue(Pipe.SameProgram(line.Stream));
        Assert.AreEqual((uint)Environment.ProcessId, Pipe.ServerProcess(line.Stream));
        Assert.IsNull(Pipe.Program(99_999_999));
    }
}
