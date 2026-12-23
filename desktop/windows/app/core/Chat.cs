// 目前連著的對話、排隊要送的話，以及正在等使用者回答的問題。對應 src/chat.rs，規則兩邊要一樣。
//
// 送出的話和回答都只從這裡發出，呼叫的人只有視窗上的按鈕。
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.Json.Serialization;

namespace AssistantArthurDesktop;

enum Delivery { Waiting, Sending, Delivered }

/// <summary>使用者說的一句話。確定進到對話裡之前都留著，App 重開也不會不見。</summary>
sealed record Queued(long Id, string Session, string Text)
{
    [JsonConverter(typeof(JsonStringEnumConverter<Delivery>))] public Delivery State { get; init; }
    /// <summary>送不進去的原因；有原因的先停著，等情況變了再送。</summary>
    public string Problem { get; init; } = "";
    [JsonIgnore] public double? Arrived { get; init; }
}

/// <summary>剛從 App 開始（或叫醒）的對話。</summary>
record Started(string Id, string Title, string Folder);

/// <summary>使用者按下的回答。Answers 是選擇題：題目 → 選的答案。</summary>
record Answer(bool Allow, Dictionary<string, string> Answers, string Message);

/// <summary>給視窗顯示的對話。</summary>
record SessionItem(string Id, string Title, string Cwd, string Folder, string Status)
{
    public string Name => Title.Length == 0 ? "（還沒有標題）" : Title;
}

/// <summary>給視窗顯示的問題。Kind 是 question、plan 或 permission。</summary>
record AskItem(long Id, string Kind, string Tool, string Detail, AskItem.Quiz[] Questions, string Title, string Folder)
{
    public record Option(string Label, string? Description = null);
    public record Quiz(string Question, string? Header = null, Option[]? Options = null, bool? MultiSelect = null);
}

/// <summary>now 是現在的時間（秒），測試才不用真的等。</summary>
sealed class Chat(Func<double> now)
{
    /// <summary>送達的留在清單上這麼久，讓使用者看得到真的送到了。</summary>
    private const double ShowDelivered = 5 * 60;
    /// <summary>比對「剛送出的話」時只看開頭這麼多字，太長的內容不用整份傳來傳去。</summary>
    private const int Compare = 2000;

    private sealed class Session(long connection, Request.Connect info, long used, Func<string, bool> send)
    {
        public readonly long Connection = connection;
        public readonly Func<string, bool> Send = send;
        public Request.Connect Info = info;
        public string Status = "";
        public long Used = used;
        public string Id => Info.Session;
    }

    private sealed record Asked(long Id, Request.Ask Info, TaskCompletionSource<JsonNode?> Answer);

    private readonly List<Session> sessions = [];
    private readonly List<Asked> asks = [];
    private readonly List<Queued> queue = [];
    /// <summary>剛從 App 開的新對話的第一句話。對話的編號由 Claude Code 決定，只能靠這句話認出來。</summary>
    private readonly List<(string Text, string Title, string Folder)> fresh = [];
    /// <summary>正在處理的這一輪是從 App 問的。</summary>
    private readonly HashSet<string> mine = [];
    private Started? started;
    private long clock;

    public IReadOnlyList<Queued> Queue => queue;

    private void Change(Func<Queued, bool> which, Func<Queued, Queued> change)
    {
        for (var at = 0; at < queue.Count; at++) if (which(queue[at])) queue[at] = change(queue[at]);
    }

    public void Open(long connection, Request.Connect info, Func<string, bool> send)
    {
        sessions.RemoveAll(s => s.Id == info.Session); // 同一個對話重新連進來
        Retry(info.Session);
        sessions.Add(new(connection, info, ++clock, send)); // 對方馬上會說自己忙不忙，知道之前先不送
    }

    public void Close(long connection)
    {
        if (sessions.Find(s => s.Connection == connection) is not { } session) return;
        sessions.Remove(session);
        PutBack(session.Id, "");
    }

    /// <summary>收到對話的消息。</summary>
    public void Event(long connection, SessionEvent what)
    {
        clock++;
        if (sessions.Find(s => s.Connection == connection) is not { } session) return;
        switch (what)
        {
            case SessionEvent.Renamed(var title):
                session.Info = session.Info with { Title = title };
                break;
            case SessionEvent.State(var status):
                var answered = session.Status == "waiting" && status != "waiting";
                var finished = session.Status != "idle" && status == "idle";
                if (status == "busy") session.Used = clock;
                session.Status = status;
                if (answered) Forget(a => a.Info.Session == session.Id); // 已經在 Claude 的視窗回答了
                if (finished) Retry(session.Id); // 又做完一輪，之前送不進去的現在可能可以了
                break;
            case SessionEvent.Sent({ } _, { } error):
                PutBack(session.Id, Explain(error));
                break;
            case SessionEvent.Sent:
                Arrive(session.Id);
                break;
        }
    }

    // ---- 排隊 ----

    /// <summary>使用者在 App 裡對某個對話說話：先排進去，能送的時候才送。</summary>
    public void Say(string session, string text) =>
        queue.Add(new(Math.Max(queue.Count == 0 ? 0 : queue.Max(q => q.Id) + 1, DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()), session, text.Trim()));

    /// <summary>還在排隊的可以反悔。</summary>
    public void Cancel(long id) => queue.RemoveAll(q => q.Id == id && q.State == Delivery.Waiting);

    /// <summary>上次關掉 App 時還沒送到的。</summary>
    public void Restore(IEnumerable<Queued> saved)
    {
        queue.Clear();
        queue.AddRange(saved.Where(q => q.State != Delivery.Delivered).Select(q => q with { State = Delivery.Waiting }));
    }

    /// <summary>要存起來的：還沒確定送到的。</summary>
    public Queued[] Unsent() => [.. queue.Where(q => q.State != Delivery.Delivered)];

    public void Retry(string session) => Change(q => q.Session == session, q => q with { Problem = "" });

    /// <summary>把某個對話正在排隊的合成一段，標成正在送。同一時間只送一批，才知道哪些真的到了。</summary>
    public string? Take(string session)
    {
        if (queue.Any(q => q.Session == session && q.State == Delivery.Sending)) return null;
        bool Ready(Queued q) => q.Session == session && q.State == Delivery.Waiting && q.Problem.Length == 0;
        var texts = queue.Where(Ready).Select(q => q.Text).ToArray();
        Change(Ready, q => q with { State = Delivery.Sending });
        return texts.Length == 0 ? null : string.Join("\n\n", texts);
    }

    /// <summary>送給有空的對話。</summary>
    public void Pump()
    {
        foreach (var session in sessions.Where(s => s.Status == "idle").ToArray())
            if (Take(session.Id) is { } prompt && !session.Send(Wire.Write(new Prompt(++clock, prompt)))) PutBack(session.Id, "");
    }

    /// <summary>有話要送、卻沒有接上的對話；要另外叫醒。</summary>
    public string[] Unreachable() => [.. queue.Where(q => q.State == Delivery.Waiting && q.Problem.Length == 0 && Status(q.Session) is null).Select(q => q.Session).Distinct()];

    public void PutBack(string session, string problem) =>
        Change(q => q.Session == session && q.State == Delivery.Sending, q => q with { State = Delivery.Waiting, Problem = problem });

    private void Arrive(string session) =>
        Change(q => q.Session == session && q.State == Delivery.Sending, q => q with { State = Delivery.Delivered, Arrived = now() });

    /// <summary>正在送的那一批，合起來的樣子。</summary>
    private string? Sending(string session)
    {
        var texts = queue.Where(q => q.Session == session && q.State == Delivery.Sending).Select(q => q.Text).ToArray();
        return texts.Length == 0 ? null : Opening(string.Join("\n\n", texts));
    }

    /// <summary>送到一陣子的就不用再顯示；回傳有沒有變。</summary>
    public bool ForgetDelivered() => queue.RemoveAll(q => q.Arrived is { } time && now() - time >= ShowDelivered) > 0;

    public bool Busy => sessions.Any(s => s.Status == "busy");

    /// <summary>從 App 開了新對話或叫醒了一個，第一句話是 text。</summary>
    public void Starting(string text, string title, string folder) => fresh.Add((Opening(text), title, folder));

    public void CouldNotStart(string text) => fresh.RemoveAll(f => f.Text == Opening(text));

    /// <summary>對話開始或結束一輪；回傳這一輪是不是從 App 問的。</summary>
    public bool Work(string id, Work state, string? prompt)
    {
        if (state != AssistantArthurDesktop.Work.Thinking)
        {
            Forget(a => a.Info.Session == id);
            return mine.Remove(id);
        }
        var words = prompt is null ? null : Opening(prompt);
        if (words is not null && fresh.FindIndex(f => f.Text == words) is >= 0 and var at)
        {
            var (_, title, folder) = fresh[at];
            fresh.RemoveAt(at);
            // 叫醒時可能另外開了一份副本：排著的話跟著換過去
            if (queue.Where(q => q.State == Delivery.Sending).Select(q => q.Session).Distinct().FirstOrDefault(s => Sending(s) == words) is { } old)
            {
                Change(q => q.Session == old, q => q with { Session = id });
                Arrive(id);
            }
            started = new(id, title, folder);
            mine.Add(id);
            return true;
        }
        if (words is not null && Sending(id) == words)
        {
            Arrive(id);
            mine.Add(id);
            return true;
        }
        mine.Remove(id);
        return false;
    }

    // ---- 問題 ----

    /// <summary>沒有回答就收起來的，answer 會收到 null。</summary>
    public long Ask(Request.Ask info, TaskCompletionSource<JsonNode?> answer)
    {
        asks.Add(new(++clock, info, answer));
        return clock;
    }

    private void Forget(Func<Asked, bool> which)
    {
        foreach (var ask in asks.Where(which).ToArray())
        {
            asks.Remove(ask);
            ask.Answer.TrySetResult(null);
        }
    }

    /// <summary>不回答就收起來；Claude 的視窗仍然可以回答。</summary>
    public void Dismiss(long id) => Forget(a => a.Id == id);

    public void Answer(long id, Answer answer)
    {
        if (asks.Find(a => a.Id == id) is not { } ask) return;
        asks.Remove(ask);
        ask.Answer.TrySetResult(Decision(ask.Info, answer));
    }

    public Started? TakeStarted()
    {
        var found = started;
        started = null;
        return found;
    }

    /// <summary>目前的狀態；沒有接上就是 null。</summary>
    public string? Status(string id) => sessions.Find(s => s.Id == id)?.Status;

    public (int Sessions, int Asks) Counts => (sessions.Count, asks.Count);

    /// <summary>給視窗顯示的內容；最近用過的對話排前面。</summary>
    public SessionItem[] Sessions() => [.. sessions.OrderByDescending(s => s.Used).Select(s => new SessionItem(s.Id, s.Info.Title, s.Info.Cwd, Folder(s.Info.Cwd), s.Status))];

    public AskItem[] Asks() => [.. asks.Select(ask =>
    {
        var questions = Questions(ask.Info);
        var kind = questions is not null ? "question" : ask.Info.Tool == "ExitPlanMode" ? "plan" : "permission";
        return new AskItem(ask.Id, kind, ask.Info.Tool, questions is null ? Detail(ask.Info) : "", questions ?? [], sessions.Find(s => s.Id == ask.Info.Session)?.Info.Title ?? "", Folder(ask.Info.Cwd));
    })];

    private static readonly JsonSerializerOptions Camel = new() { PropertyNamingPolicy = JsonNamingPolicy.CamelCase };

    /// <summary>能照選擇題顯示的問題；看不懂格式的是 null，跟一般的允許一樣把整份內容列出來。</summary>
    private static AskItem.Quiz[]? Questions(Request.Ask ask)
    {
        if (ask.Tool != "AskUserQuestion") return null;
        try
        {
            var found = (ask.Input as JsonObject)?["questions"].Deserialize<AskItem.Quiz[]>(Camel);
            return found is { Length: > 0 } && found.All(q => !string.IsNullOrWhiteSpace(q?.Question) && q.Options?.All(o => o?.Label is not null) != false) ? found : null;
        }
        catch (JsonException) { return null; }
    }

    /// <summary>送不進去的原因，說成使用者看得懂的話。</summary>
    private static string Explain(string error) => error.Contains("stopped") ? "你在 Claude 按過停止，要先在那裡打一句話，這句才送得進去" : $"還沒送進去：{error}";

    private static string Opening(string text)
    {
        // 對方經過的程式可能把換行換成另一種寫法，比對時一律當成同一種
        var trimmed = text.ReplaceLineEndings("\n").Trim();
        return trimmed.Length > Compare ? trimmed[..Compare] : trimmed;
    }

    private static string Folder(string cwd) => Path.GetFileName(cwd.TrimEnd('/', '\\')) is { Length: > 0 } name ? name : cwd;

    private static readonly JsonSerializerOptions Pretty = new() { WriteIndented = true, Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping };

    /// <summary>要使用者允許的內容，一字不漏：看不到全部就不能算是同意。</summary>
    internal static string Detail(Request.Ask ask)
    {
        static string Whole(JsonNode? input) => input?.ToJsonString(Pretty) ?? "null";
        string[] known = ask.Tool switch
        {
            "ExitPlanMode" => ["plan"],
            "Bash" or "PowerShell" => ["command", "description"],
            "Write" => ["file_path", "content"],
            _ => [],
        };
        // 欄位不是文字就沒辦法照原樣顯示，整份列出來
        if (known.Length == 0 || ask.Input is not JsonObject input || input.Any(f => known.Contains(f.Key) && f.Value?.GetValueKind() != JsonValueKind.String)) return Whole(ask.Input);
        List<string> parts = [.. known.Select(key => input[key]?.GetValue<string>() ?? "").Where(text => text.Length > 0)];
        var others = input.DeepClone().AsObject();
        foreach (var key in known) others.Remove(key);
        if (ask.Tool != "ExitPlanMode") return others.Count > 0 ? Whole(input) : string.Join("\n\n", parts);
        // 計畫照原樣顯示才好讀，其他會一起被允許的接在後面。計畫存在哪個檔案是 Claude Code 自己加的，內容就是上面的計畫
        if (parts.Count > 0) others.Remove("planFilePath");
        if (others.Count > 0) parts.Add(Whole(others));
        return string.Join("\n\n", parts);
    }

    /// <summary>Claude Code 的 PermissionRequest hook 要的回覆格式。</summary>
    private static JsonNode Decision(Request.Ask ask, Answer answer)
    {
        var decision = new JsonObject { ["behavior"] = answer.Allow ? "allow" : "deny" };
        if (!answer.Allow)
        {
            decision["message"] = answer.Message.Trim() is { Length: > 0 } words ? words : "使用者拒絕了。";
        }
        else if (ask.Tool is "AskUserQuestion" or "ExitPlanMode")
        {
            // 這兩種一定要把原本的內容帶回去，才算是使用者本人回答的。看不懂的問題沒有人回答過，不能帶一份空的答案
            var input = ask.Input?.DeepClone();
            if (Questions(ask) is not null) input!["answers"] = new JsonObject(answer.Answers.Select(a => KeyValuePair.Create(a.Key, (JsonNode?)a.Value)));
            decision["updatedInput"] = input;
        }
        return new JsonObject { ["hookSpecificOutput"] = new JsonObject { ["hookEventName"] = "PermissionRequest", ["decision"] = decision } };
    }
}
