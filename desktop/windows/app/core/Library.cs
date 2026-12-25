// 這台電腦上已經有的對話：Claude 桌面版的清單，加上從這個 App 開的。對應 src/library.rs。
//
// 桌面版的清單檔沒有公開的格式說明，所以每個欄位都可能不見；讀不到就少列一個，不能影響其他功能。
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.Json.Serialization;

namespace AssistantArthurDesktop;

/// <summary>Folder 是所屬的專案資料夾；沒有專案的（臨時資料夾、已經不在的）是空字串。Used 是最後使用的時間（毫秒）。Live：已經有程式開著它，這時不能再另外叫醒。</summary>
record Conversation(string Id, string Title, string Folder, bool Starred, long Used, bool Live)
{
    [JsonIgnore] public string Cwd { get; init; } = "";
    /// <summary>桌面版的編號，用來在桌面版裡打開。</summary>
    [JsonIgnore] public string? Desktop { get; init; }
    /// <summary>原本使用的模式、模型和思考程度，叫醒時照樣使用。</summary>
    [JsonIgnore] public string[] Options { get; init; } = [];
    [JsonIgnore] public bool Archived { get; init; }
    public string Name => Title.Length == 0 ? "（還沒有標題）" : Title;
}

static class Conversations
{
    private const int Keep = 200;

    public record Own(string Id, string Title, string Folder, long Used);

    /// <summary>看起來是不是對話的編號。編號會變成 claude 指令的參數，而它是從檔案讀來的：「-」開頭的會被當成選項。</summary>
    public static bool Proper(string? id) => id is { Length: > 0 and <= 64 } && char.IsAsciiLetterOrDigit(id[0]) && id.All(letter => char.IsAsciiLetterOrDigit(letter) || letter is '-' or '_');

    private static string Chats(string state) => Path.Combine(state, "desktop-chats.json");

    /// <summary>桌面版放清單的地方：從商店格式安裝的在 Claude-Data 底下，每種安裝一個資料夾；早期的在 Roaming。</summary>
    public static string[] Places()
    {
        var data = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Claude-Data");
        return [.. Children(data).Append(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "Claude")).Select(p => Path.Combine(p, "claude-code-sessions"))];
    }

    /// <summary>所有沒封存的對話，最近用過的排前面；以及已經封存、不在清單上的。</summary>
    public static (List<Conversation> All, HashSet<string> Archived) Read(string home, string state, IEnumerable<string>? places = null)
    {
        var live = Running(home).Select(r => r.Id).ToHashSet();
        var found = new Dictionary<string, Conversation>();
        foreach (var own in Remembered(state)) found[own.Id] = new(own.Id, own.Title, Project(own.Folder), false, own.Used, live.Contains(own.Id)) { Cwd = own.Folder };
        var archived = new HashSet<string>();
        var files = (places ?? Places()).SelectMany(Children).SelectMany(Children).SelectMany(Children).Where(f => Path.GetFileName(f).StartsWith("local_") && f.EndsWith(".json"));
        foreach (var file in files)
        {
            if (Desktop(file) is not { } one) continue;
            if (one.Archived) archived.Add(one.Id);
            else found[one.Id] = one with { Live = live.Contains(one.Id) };
        }
        archived.ExceptWith(found.Keys);
        return ([.. found.Values.OrderByDescending(c => c.Used).ThenBy(c => c.Id, StringComparer.Ordinal)], archived);
    }

    private static Conversation? Desktop(string file)
    {
        if (Json(file) is not { } data) return null;
        string Text(string key) => data[key] is JsonValue value && value.TryGetValue<string>(out var text) ? text : "";
        bool Yes(string key) => data[key] is JsonValue value && value.TryGetValue<bool>(out var on) && on;
        var id = Text("cliSessionId");
        if (!Proper(id) || Text("scheduledTaskId").Length > 0) return null;
        var options = new List<string>();
        // 只沿用一般的模式；略過所有詢問的模式不替使用者帶過來
        if (Text("permissionMode") is "default" or "acceptEdits" or "plan" or "auto") options.AddRange(["--permission-mode", Text("permissionMode")]);
        foreach (var (key, flag) in new[] { ("model", "--model"), ("effort", "--effort") })
            if (Text(key).Length > 0 && !Text(key).StartsWith('-')) options.AddRange([flag, Text(key)]);
        return new(id, Text("title"), Project(Text("originCwd").Length == 0 ? Text("cwd") : Text("originCwd")), Yes("isStarred"),
            data["lastActivityAt"] is JsonValue time && time.TryGetValue<double>(out var used) ? (long)used : 0, false)
        {
            Cwd = Text("cwd"), Desktop = Text("sessionId").StartsWith("local_") ? Text("sessionId") : null, Options = [.. options], Archived = Yes("isArchived"),
        };
    }

    /// <summary>同一個資料夾只有一種寫法：反斜線、大寫的磁碟代號、結尾沒有斜線。Claude 的設定檔兩種斜線都有。</summary>
    public static string Tidy(string folder)
    {
        try
        {
            var full = Path.TrimEndingDirectorySeparator(Path.GetFullPath(folder));
            return full.Length > 1 && full[1] == ':' ? char.ToUpperInvariant(full[0]) + full[1..] : full;
        }
        catch (Exception error) when (error is ArgumentException or NotSupportedException or PathTooLongException)
        {
            return folder;
        }
    }

    /// <summary>沒有專案時桌面版會自動開一個臨時資料夾。</summary>
    private static string Project(string folder) => folder.Length == 0 || folder.Replace('\\', '/').Contains("/scratch-workspaces/") || !Directory.Exists(folder) ? "" : Tidy(folder);

    /// <summary>正在執行的對話，以及是不是桌面版開的。</summary>
    public static List<(string Id, bool Desktop)> Running(string home) =>
    [
        .. Children(Path.Combine(home, ".claude", "sessions")).Where(f => f.EndsWith(".json")).Select(Json).OfType<JsonObject>().Where(Alive)
            .Select(d => (d["sessionId"]?.ToString() ?? "", d["entrypoint"]?.ToString() == "claude-desktop")),
    ];

    /// <summary>當掉的程式會留下檔案，編號之後還可能給了別的程式，所以連開始的時間一起比。</summary>
    private static bool Alive(JsonObject data)
    {
        if (!int.TryParse(data["pid"]?.ToString(), out var pid)) return false;
        try
        {
            using var process = Process.GetProcessById(pid);
            return !long.TryParse(data["procStart"]?.ToString(), CultureInfo.InvariantCulture, out var began) || Math.Abs(process.StartTime.ToFileTimeUtc() - began) < TimeSpan.TicksPerSecond;
        }
        catch (Exception error) when (error is ArgumentException or InvalidOperationException)
        {
            return false;
        }
        catch (Win32Exception) // 看不到細節，但是真的有這支程式
        {
            return true;
        }
    }

    private static List<Own> Remembered(string state)
    {
        try { return [.. (JsonSerializer.Deserialize<List<Own>>(File.ReadAllText(Chats(state)), Store.Snake) ?? []).Where(own => Proper(own?.Id))]; }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException) { return []; }
    }

    /// <summary>記下從 App 開的對話，之後才找得回來；桌面版的清單裡沒有它們。</summary>
    public static void Remember(string state, Own own) =>
        Store.Write(Chats(state), JsonSerializer.Serialize(Remembered(state).Where(o => o.Id != own.Id).Prepend(own).Take(Keep), Store.Snake));

    /// <summary>Claude Code 已經信任的資料夾；新對話只能開在這些地方。</summary>
    public static HashSet<string> Trusted(string home)
    {
        var projects = Json(Path.Combine(home, ".claude.json"))?["projects"] as JsonObject ?? [];
        return projects.Where(p => p.Value?["hasTrustDialogAccepted"] is JsonValue on && on.TryGetValue<bool>(out var yes) && yes)
            .Select(p => p.Key).Where(p => p.Replace('\\', '/') is var path && !path.Contains("/scratch-workspaces/") && !path.Contains("/worktrees/") && Directory.Exists(p))
            .Select(Tidy).ToHashSet(StringComparer.OrdinalIgnoreCase);
    }

    private static string[] Children(string folder)
    {
        try { return Directory.GetFileSystemEntries(folder); }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException) { return []; }
    }

    private static JsonObject? Json(string file)
    {
        try
        {
            using var stream = new FileStream(file, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete); // 對方可能正在寫
            return JsonNode.Parse(stream) as JsonObject;
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException)
        {
            return null;
        }
    }
}

/// <summary>由這個 App 在背景開著的對話，以及從什麼時候開始沒事做。名單存在狀態資料夾，App 重開之後才記得要放手。</summary>
sealed class Held(Func<double> now)
{
    /// <summary>閒置這麼久（秒）就放掉，下次說話再叫醒。</summary>
    private const double Idle = 600;

    private readonly Dictionary<string, double?> all = [];

    public string[] Ids => [.. all.Keys];

    /// <summary>放回上次關掉 App 時的名單，閒置時間從現在重新算。已經結束的，下一次整理就會拿掉。</summary>
    public void Restore(IEnumerable<string> saved)
    {
        foreach (var id in saved.Where(Conversations.Proper)) all[id] = now();
    }

    /// <summary>背景那一個還在。只剩桌面版開著的不是這個 App 開的，不能替使用者停掉。</summary>
    private static bool Behind(string id, List<(string Id, bool Desktop)> running) => running.Any(r => r.Id == id && !r.Desktop);

    public bool Has(string id) => all.ContainsKey(id);
    public void Add(string id) => all[id] = null;

    /// <summary>從名單拿掉；回傳背景那一個是不是還在、要不要放手。</summary>
    public bool Remove(string id, List<(string Id, bool Desktop)> running) => all.Remove(id) && Behind(id, running);

    /// <summary>現在該放手的，並從名單拿掉：閒置太久，或使用者已經在 Claude 裡打開同一個。</summary>
    public string[] Done(List<(string Id, bool Desktop)> running, Func<string, bool> busy)
    {
        var done = new List<string>();
        foreach (var (id, idle) in all.ToArray())
        {
            if (!Behind(id, running))
            {
                all.Remove(id); // 已經自己結束了
            }
            else if (busy(id))
            {
                all[id] = null;
            }
            else if (running.Any(r => r.Id == id && r.Desktop) || now() - (idle ?? now()) > Idle)
            {
                all.Remove(id);
                done.Add(id);
            }
            else
            {
                all[id] = idle ?? now();
            }
        }
        return [.. done];
    }
}
