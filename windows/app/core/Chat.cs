// 目前連著的對話、排隊要送的話，以及正在等使用者回答的問題。對應 src/chat.rs，規則兩邊要一樣。
//
// 送出的話和回答都只從這裡發出，呼叫的人只有視窗上的按鈕。
using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.Json.Serialization;
using System.Text.RegularExpressions;

namespace AssistantSpeakerForCDesktop;

/// <summary>Unsure：不知道有沒有送到，或不知道還要不要送。不會自己送，也不擋後面的話，等使用者決定。</summary>
enum Delivery { Waiting, Sending, Delivered, Unsure }

/// <summary>使用者說的一句話。確定進到對話裡之前都留著，App 重開也不會不見。</summary>
sealed record Queued(long Id, string Session, string Text)
{
    /// <summary>新對話的編號由 Claude Code 決定，認出來之前 Session 先用這個開頭的代號。</summary>
    public const string New = "new-";

    [JsonConverter(typeof(JsonStringEnumConverter<Delivery>))] public Delivery State { get; init; }
    /// <summary>送不進去的原因；有原因的先停著，等情況變了再送。新對話的第一句則是說明要在 Claude 做什麼。</summary>
    public string Problem { get; init; } = "";
    [JsonIgnore] public double? Arrived { get; init; }
    /// <summary>新對話的第一句，還沒認出是哪一個對話。</summary>
    [JsonIgnore] public bool First => Session.StartsWith(New, StringComparison.Ordinal);
}

/// <summary>使用者按下的回答。Answers 是選擇題：題目 → 選的答案。</summary>
record Answer(bool Allow, Dictionary<string, string> Answers, string Message);

/// <summary>給視窗顯示的對話。</summary>
record SessionItem(string Id, string Title, string Cwd, string Folder, string Status)
{
    public string Name => Title.Length == 0 ? "（還沒有標題）" : Title;
}

/// <summary>給視窗顯示的問題。Kind 是 question、plan 或 permission。</summary>
record AskItem(long Id, string Kind, string Tool, string Detail, AskItem.Quiz[] Questions, string Title, string Folder, string Note = "")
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
    /// <summary>對話一直沒有接上，排著的話最多等這麼久。放久的話不能哪天突然自己送出去。</summary>
    private const double Patience = 10 * 60;

    private sealed class Session(long connection, Request.Connect info, long used, Func<string, bool> send)
    {
        public readonly long Connection = connection;
        public readonly Func<string, bool> Send = send;
        public Request.Connect Info = info;
        public string Status = "";
        public long Used = used;
        public string Id => Info.Session;
    }

    /// <summary>從 App 開的新對話，使用者還沒在 Claude 送出第一句。Session 是先用的代號；Known 是那時候已經有的對話。</summary>
    private sealed record Fresh(string Session, string Text, HashSet<string> Known);

    private sealed record Asked(long Id, Request.Ask Info, TaskCompletionSource<JsonNode?> Answer);

    private readonly List<Session> sessions = [];
    private readonly List<Asked> asks = [];
    private readonly List<Queued> queue = [];
    private readonly List<Fresh> fresh = [];
    /// <summary>正在處理的這一輪是從 App 問的。</summary>
    private readonly HashSet<string> mine = [];
    /// <summary>有話要送、還沒接上的對話，從什麼時候開始等。照時鐘算，電腦睡著的時間也算在裡面。</summary>
    private readonly Dictionary<string, double> since = [];
    /// <summary>剛認出來、還沒處理的那一個。</summary>
    private string? started;
    private long clock;

    public IReadOnlyList<Queued> Queue => queue;

    private void Change(Func<Queued, bool> which, Func<Queued, Queued> change)
    {
        for (var at = 0; at < queue.Count; at++) if (which(queue[at])) queue[at] = change(queue[at]);
    }

    public void Open(long connection, Request.Connect info, Func<string, bool> send)
    {
        foreach (var session in Late()) GiveUp(session); // 電腦剛睡醒時，對話可能比定時的整理先接上
        if (info.From is { } old) Follow(old, info.Session);
        sessions.RemoveAll(s => s.Id == info.Session); // 同一個對話重新連進來
        Retry(info.Session);
        sessions.Add(new(connection, info, ++clock, send)); // 對方馬上會說自己忙不忙，知道之前先不送
    }

    public void Close(long connection)
    {
        if (sessions.Find(s => s.Connection == connection) is not { } session) return;
        sessions.Remove(session);
        PutBack(session.Id, "");
        since[session.Id] = now();
    }

    /// <summary>同一個視窗換了對話（例如 /clear）：還沒送到的跟過去，但是先停著。那是對著換掉之前的內容說的，要不要再送由使用者決定。</summary>
    private void Follow(string old, string session)
    {
        Change(q => q.Session == old && q.State == Delivery.Sending && q.Text.StartsWith('/'), q => q with { Session = session, State = Delivery.Delivered, Problem = "", Arrived = now() }); // 換對話的就是這個指令
        Change(q => q.Session == old && q.State != Delivery.Delivered, q => q with
        {
            Session = session, State = Delivery.Unsure, Problem = q.State == Delivery.Waiting ? "這句是換對話之前說的，先停著沒有送" : q.Problem,
        });
        foreach (var one in fresh) one.Known.Add(session); // 編號雖然是新的，不是從這裡開的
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
                Arrive(session.Id, Delivery.Sending);
                break;
        }
    }

    // ---- 排隊 ----

    /// <summary>使用者在 App 裡對某個對話說話：先排進去，能送的時候才送。</summary>
    public void Say(string session, string text)
    {
        since[session] = now(); // 使用者剛說了話，重新等
        queue.Add(new(Math.Max(queue.Count == 0 ? 0 : queue.Max(q => q.Id) + 1, DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()), session, text.Trim()));
    }

    /// <summary>開新對話：第一句話放進 Claude 的輸入框，由使用者在那裡送出。回傳先用的代號。</summary>
    public string Start(string text, IReadOnlySet<string> known)
    {
        var session = Queued.New + Guid.NewGuid().ToString("N");
        Say(session, text);
        fresh.Add(new(session, Take(session) ?? "", [.. known, .. sessions.Select(s => s.Id)]));
        return session;
    }

    /// <summary>Claude 打開了；how 說明接下來要在那裡做什麼。</summary>
    public void Placed(string session, string how) => Change(q => q.Session == session && q.State == Delivery.Sending, q => q with { Problem = how });

    /// <summary>打不開 Claude，所以確定沒送到。已經接上的對話正在送的不能動，會變成送兩次。</summary>
    public void CouldNotOpen(string session, string problem)
    {
        fresh.RemoveAll(f => f.Session == session);
        Change(q => q.Session == session && (q.State == Delivery.Waiting || (q.State == Delivery.Sending && q.First)), q => q with { State = Delivery.Waiting, Problem = problem });
    }

    /// <summary>還沒送出去的、不確定有沒有送到的，使用者可以不送了。新對話的第一句還在 Claude 的輸入框裡，也可以。</summary>
    public void Cancel(long id)
    {
        if (queue.Find(q => q.Id == id) is not { } item || item.State == Delivery.Delivered || (item.State == Delivery.Sending && !item.First)) return;
        queue.Remove(item);
        fresh.RemoveAll(f => f.Session == item.Session);
    }

    /// <summary>不確定的那一句，使用者說再送一次。</summary>
    public void Again(long id)
    {
        if (queue.Find(q => q.Id == id && q.State == Delivery.Unsure) is not { } item) return;
        since[item.Session] = now();
        Change(q => q.Id == id, q => q with { State = Delivery.Waiting, Problem = "" });
    }

    /// <summary>對話封存了，還沒送的就停著：之後取消封存，過時的話才不會自己送出去。</summary>
    public void Shelve(IReadOnlySet<string> archived) =>
        Change(q => q.State == Delivery.Waiting && archived.Contains(q.Session) && Status(q.Session) is null, q => q with { State = Delivery.Unsure, Problem = "這個對話封存過，這句先停著沒有送" });

    /// <summary>上次關掉 App 時還沒送到的。一律停著等使用者決定，不自己送：送出去的會當成使用者親口說的，
    /// 而檔案裡的內容別的程式也寫得進去，只有他現在按下去的才算數。</summary>
    public void Restore(IEnumerable<Queued> saved)
    {
        queue.Clear();
        queue.AddRange(saved.Where(q => q.State != Delivery.Delivered)
            .Select(q => q with { State = Delivery.Unsure, Problem = q.State == Delivery.Waiting ? "App 重開過，這句還沒有送" : q.First ? "App 重開過，認不出這個新對話開始了沒有" : q.Problem }));
    }

    /// <summary>要存起來的：還沒確定送到的。</summary>
    public Queued[] Unsent() => [.. queue.Where(q => q.State != Delivery.Delivered)];

    public void Retry(string session)
    {
        since[session] = now();
        Change(q => q.Session == session && q.State == Delivery.Waiting, q => q with { Problem = "" });
    }

    /// <summary>把某個對話正在排隊的合成一段，標成正在送。同一時間只送一批，才知道哪些真的到了。
    /// 斜線指令自己送一次：跟別的話合在一起就不會執行。</summary>
    private string? Take(string session)
    {
        if (queue.Any(q => q.Session == session && q.State == Delivery.Sending)) return null;
        bool Ready(Queued q) => q.Session == session && q.State == Delivery.Waiting && q.Problem.Length == 0;
        var ready = queue.Where(Ready).ToArray();
        var batch = ready.TakeWhile((q, at) => at == 0 || !(q.Text.StartsWith('/') || ready[0].Text.StartsWith('/'))).ToArray();
        var ids = batch.Select(q => q.Id).ToHashSet();
        Change(q => ids.Contains(q.Id), q => q with { State = Delivery.Sending });
        return batch.Length == 0 ? null : string.Join("\n\n", batch.Select(q => q.Text));
    }

    /// <summary>送給有空的對話。</summary>
    public void Pump()
    {
        foreach (var session in sessions.Where(s => s.Status == "idle").ToArray())
            if (Take(session.Id) is { } prompt && !session.Send(Wire.Write(new Prompt(++clock, prompt)))) PutBack(session.Id, "");
    }

    /// <summary>有話要送，對話卻沒有接上。</summary>
    public bool Asleep(string session) => Status(session) is null && queue.Any(q => q.Session == session && q.State == Delivery.Waiting && q.Problem.Length == 0);

    /// <summary>等太久、還沒接上的對話。有原因停著的也算：不然哪天對話接上了，還是會自己送出去。</summary>
    public string[] Late()
    {
        var waiting = queue.Where(q => q.State == Delivery.Waiting && !q.First && Status(q.Session) is null).Select(q => q.Session).ToHashSet();
        foreach (var gone in since.Keys.Except(waiting).ToArray()) since.Remove(gone);
        foreach (var session in waiting) since[session] = Math.Min(since.GetValueOrDefault(session, now()), now()); // 時鐘往回調過，就從現在重新算
        return [.. waiting.Where(s => now() - since[s] >= Patience)];
    }

    /// <summary>不再等它接上：排著的話停下來，由使用者決定要不要再送。</summary>
    public void GiveUp(string session)
    {
        since.Remove(session);
        Change(q => q.Session == session && q.State == Delivery.Waiting, q => q with { State = Delivery.Unsure, Problem = "等了 10 分鐘，對話都沒有接上，這句先停著沒有送" });
    }

    private void PutBack(string session, string problem) =>
        Change(q => q.Session == session && q.State == Delivery.Sending, q => q with { State = Delivery.Waiting, Problem = problem });

    private void Arrive(string session, Delivery before) =>
        Change(q => q.Session == session && q.State == before, q => q with { State = Delivery.Delivered, Problem = "", Arrived = now() });

    /// <summary>某個對話在這個狀態的那一批，合起來的樣子。</summary>
    private string? Together(string session, Delivery state)
    {
        var texts = queue.Where(q => q.Session == session && q.State == state).Select(q => q.Text).ToArray();
        return texts.Length == 0 ? null : Opening(string.Join("\n\n", texts));
    }

    /// <summary>送到一陣子的就不用再顯示；回傳有沒有變。</summary>
    public bool ForgetDelivered() => queue.RemoveAll(q => q.Arrived is { } time && now() - time >= ShowDelivered) > 0;

    public bool Busy => sessions.Any(s => s.Status == "busy");

    /// <summary>對話開始或結束一輪；回傳這一輪是不是從 App 問的。</summary>
    public bool Work(string id, Work state, string? prompt)
    {
        if (state != AssistantSpeakerForCDesktop.Work.Thinking)
        {
            Forget(a => a.Info.Session == id);
            return mine.Remove(id);
        }
        mine.Remove(id);
        if (prompt is null) return false;
        var words = Opening(prompt);
        // 那時候已經有的對話，是使用者自己剛好說了同一句。送出之前在後面多打幾個字的也算
        Fresh? Find(Func<string, bool> same) => fresh.Find(f => !f.Known.Contains(id) && same(Opening(f.Text)));
        if ((Find(first => words == first) ?? Find(first => words.StartsWith(first, StringComparison.Ordinal))) is { } one)
        {
            fresh.Remove(one);
            Change(q => q.Session == one.Session, q => q with { Session = id });
            Arrive(id, Delivery.Sending);
            started = id;
            return mine.Add(id);
        }
        // 不確定的，晚一點才收到也算送到。還在排隊的，使用者自己在 Claude 說了同一句，就不用再送一次
        foreach (var before in new[] { Delivery.Sending, Delivery.Unsure, Delivery.Waiting })
        {
            if (Together(id, before) != words) continue;
            Arrive(id, before);
            return mine.Add(id);
        }
        return false;
    }

    // ---- 問題 ----

    /// <summary>沒有回答就收起來的，answer 會收到 null。沒有人在看的對話不問，不要讓它等。</summary>
    public long Ask(Request.Ask info, TaskCompletionSource<JsonNode?> answer)
    {
        asks.Add(new(++clock, info, answer));
        if (info.Unattended) Dismiss(clock);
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

    /// <summary>人物隱藏時，沒有人看得到這裡的問題：不回答就收起來，讓 Claude 自己的畫面去問。</summary>
    public void Conceal() => Forget(_ => true);

    public void Answer(long id, Answer answer)
    {
        if (asks.Find(a => a.Id == id) is not { } ask) return;
        asks.Remove(ask);
        ask.Answer.TrySetResult(Decision(ask.Info, answer));
    }

    public string? TakeStarted()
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
        var detail = questions is null ? Detail(ask.Info) : "";
        return new AskItem(ask.Id, kind, ask.Info.Tool, Gaps(kind == "permission" ? Reveal(detail) : detail), questions ?? [], sessions.Find(s => s.Id == ask.Info.Session)?.Info.Title ?? "", Folder(ask.Info.Cwd), Gaps(Reveal(Note(ask.Info) ?? "")));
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

    private static readonly JsonSerializerOptions Pretty = new() { WriteIndented = true, NewLine = "\n", Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping };

    /// <summary>整份列出來。內建的寫法連表情符號和全形空白都寫成代碼，要換回來才看得懂；只有控制字元留著。</summary>
    private static string Whole(JsonNode? input) => Regex.Replace(Sorted(input)?.ToJsonString(Pretty) ?? "null", @"\\(?:u(\w{4})|.)", found =>
        found.Groups[1] is { Success: true } code && Convert.ToChar(Convert.ToInt32(code.Value, 16)) is >= ' ' and var letter ? letter.ToString() : found.Value.ToLowerInvariant());

    /// <summary>每一層的欄位都照字母排，跟 Mac 版列出來的順序一樣。</summary>
    private static JsonNode? Sorted(JsonNode? node) => node switch
    {
        JsonObject fields => new JsonObject(fields.OrderBy(f => f.Key, StringComparer.Ordinal).Select(f => KeyValuePair.Create(f.Key, Sorted(f.Value)))),
        JsonArray items => new JsonArray([.. items.Select(Sorted)]),
        _ => node?.DeepClone(),
    };

    /// <summary>看不見的字元（零寬、改變方向、控制字元）換成看得見的記號：不然畫面上看起來一樣，實際執行的卻不同。
    /// 換行、縮排，和選表情符號樣子的 U+FE0E、U+FE0F 不算。計畫不用換：不會直接執行，有些表情符號又是靠看不見的字元接起來的。
    /// full_restore.py 的 _UNSEEN 是同一組規則，要一起改。</summary>
    private static string Reveal(string text)
    {
        var shown = new StringBuilder(text.Length);
        var letters = text.EnumerateRunes().ToArray();
        for (var at = 0; at < letters.Length; at++)
        {
            var letter = letters[at];
            // 選樣子的只會在表情符號後面，或 1️⃣ 這種的中間；接在別的字後面就看不見
            var style = letter.Value is 0xFE0E or 0xFE0F && (at > 0 && letters[at - 1].Value is >= 0x203C and <= 0x303D or >= 0x1F000 and <= 0x1FAFF || at + 1 < letters.Length && letters[at + 1].Value == 0x20E3);
            shown.Append(!style && letter.Value is <= 0x08 or 0x0B or 0x0C or >= 0x0E and <= 0x1F or >= 0x7F and <= 0x9F or 0xAD or 0x34F or 0x61C or 0x115F or 0x1160
                or 0x17B4 or 0x17B5 or >= 0x180B and <= 0x180F or >= 0x200B and <= 0x200F or >= 0x2028 and <= 0x202E or >= 0x2060 and <= 0x206F or 0x3164
                or >= 0xFE00 and <= 0xFE0F or 0xFEFF or 0xFFA0 or >= 0xFFF0 and <= 0xFFFB or >= 0x1BCA0 and <= 0x1BCA3 or >= 0x1D173 and <= 0x1D17A or >= 0xE0000 and <= 0xE0FFF
                ? $"〔U+{letter.Value:X4}〕" : letter.ToString());
        }
        return shown.ToString();
    }

    /// <summary>一大段空白寫成看得見的記號：窄窄的畫面上只剩一片空白，看不出後面還有內容。
    /// 段落之間空一兩行、縮排和對齊用的空格很平常，不換。</summary>
    private static string Gaps(string text)
    {
        const int lines = 3, spaces = 40;
        static bool Blank(char letter) => char.IsWhiteSpace(letter) || letter == '\u2800'; // 點字的空白不算空白字元，看起來卻一樣
        static string Within(string line)
        {
            var shown = new StringBuilder(line.Length);
            for (var at = 0; at < line.Length;)
            {
                var begin = at;
                while (at < line.Length && Blank(line[at])) at++;
                shown.Append(at - begin >= spaces ? $"〔這裡有 {at - begin} 個空白〕" : line[begin..at]);
                if (at < line.Length) shown.Append(line[at++]);
            }
            return shown.ToString();
        }
        var all = text.Replace("\r\n", "\n").Replace('\r', '\n').Split('\n');
        var shown = new List<string>();
        for (var at = 0; at < all.Length;)
        {
            var begin = at;
            while (at < all.Length && all[at].All(Blank)) at++;
            if (at - begin >= lines) shown.Add($"〔這裡空了 {at - begin} 行〕");
            else shown.AddRange(all[begin..at].Select(Within));
            if (at < all.Length) shown.Add(Within(all[at++]));
        }
        return string.Join("\n", shown);
    }

    /// <summary>指令旁邊的說明。它不會執行，所以跟指令分開放：接成一段的話，指令裡也能寫一段假的說明。整份列出來時已經在裡面，是 null。</summary>
    internal static string? Note(Request.Ask ask)
    {
        static string? Words(JsonNode? value) => value?.GetValueKind() == JsonValueKind.String ? value.GetValue<string>() : null;
        return ask.Tool is "Bash" or "PowerShell" && ask.Input is JsonObject { Count: 2 } input && Words(input["command"]) is not null ? Words(input["description"]) : null;
    }

    /// <summary>要使用者允許的內容，一字不漏：看不到全部就不能算是同意。</summary>
    internal static string Detail(Request.Ask ask)
    {
        string[] known = ask.Tool switch
        {
            "ExitPlanMode" => ["plan"],
            "Bash" or "PowerShell" => ["command"],
            "Write" => ["file_path", "content"],
            _ => [],
        };
        // 欄位不是文字就沒辦法照原樣顯示，整份列出來
        if (known.Length == 0 || ask.Input is not JsonObject input || input.Any(f => known.Contains(f.Key) && f.Value?.GetValueKind() != JsonValueKind.String)) return Whole(ask.Input);
        List<string> parts = [.. known.Select(key => input[key]?.GetValue<string>() ?? "").Where(text => text.Length > 0)];
        var others = input.DeepClone().AsObject();
        foreach (var key in known) others.Remove(key);
        if (Note(ask) is not null) others.Remove("description");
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
