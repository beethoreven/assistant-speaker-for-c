// 狀態資料夾裡的東西：角色列表與這個 App 的設定。對應 src/store.rs。
using System.Text.Json;

namespace AssistantArthurDesktop;

/// <summary>一個角色：avatars/〈代號〉/ 裡有 character.p2lrt，個性寫在 profile.json（可省略）。Stamp 是角色檔的修改時間，沒變就不用重新載入。Problem 是個性檔讀不懂的原因。</summary>
record Avatar(string Id, string Name, string Model, Profile Profile, DateTime Stamp, string? Problem = null);

/// <summary>這個 App 的設定。Position 是視窗左下角在桌面上的位置；沒有就放在螢幕右下角。Width 是視窗寬度，高度依比例。</summary>
record Preferences
{
    public string Avatar { get; init; } = "";
    public bool Visible { get; init; } = true;
    public bool OnTop { get; init; } = true;
    public double[]? Position { get; init; }
    public double Width { get; init; } = 250;
}

static class Store
{
    public static readonly JsonSerializerOptions Snake = new() { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower, WriteIndented = true, Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping };

    /// <summary>家目錄：先看環境變數，跟背景服務（Python）同一個規則。</summary>
    public static string Home { get; } = Environment.GetEnvironmentVariable("USERPROFILE") is { Length: > 0 } home ? home : Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);

    private static readonly string? Elsewhere = Environment.GetEnvironmentVariable("XDG_STATE_HOME") is { Length: > 0 } state ? state : null;

    /// <summary>指定了別的狀態資料夾（測試、開發）：不動登錄檔、不做第一次設定，免得改到真正在用的那一份。avatar.py 也是同一個規則。</summary>
    public static bool Isolated => Elsewhere is not null;

    /// <summary>跟 assistant-arthur 其他程式共用的狀態資料夾。</summary>
    public static string Folder { get; } = Path.GetFullPath(Path.Combine(Elsewhere ?? Path.Combine(Home, ".local", "state"), "assistant-arthur"));

    public static string Avatars => Path.Combine(Folder, "avatars");

    /// <summary>從備份拿回來時，被換掉的舊檔案。背景服務放的，沒有換過就沒有這個資料夾。</summary>
    public static string Replaced => Path.Combine(Folder, "before-restore");

    /// <summary>之後不再寫狀態資料夾：使用者要移除，資料已經丟進回收筒了，再寫又會長出來。</summary>
    public static bool Closed { get; set; }

    /// <summary>先寫暫存檔再換名，寫到一半被中斷也不會留下壞掉的檔。別的程式剛好在讀時換不掉，等一下再試。</summary>
    public static void Write(string place, string text)
    {
        if (Closed) return;
        Directory.CreateDirectory(Path.GetDirectoryName(place)!);
        var temporary = $"{place}.{Environment.ProcessId}.tmp";
        File.WriteAllText(temporary, text);
        for (var round = 0; ; round++)
        {
            try
            {
                File.Move(temporary, place, overwrite: true);
                return;
            }
            catch (Exception error) when (round < 20 && error is IOException or UnauthorizedAccessException)
            {
                Thread.Sleep(25);
            }
        }
    }

    private static T? Read<T>(string place) where T : class
    {
        try
        {
            return JsonSerializer.Deserialize<T>(File.ReadAllText(place), Snake);
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException)
        {
            return null;
        }
    }

    public static List<Avatar> List(string? folder = null)
    {
        folder ??= Avatars;
        return !Directory.Exists(folder) ? [] : [.. Directory.EnumerateDirectories(folder).Select(Load).OfType<Avatar>().OrderBy(a => a.Id, StringComparer.Ordinal)];
    }

    /// <summary>個性檔讀不懂、上一次還沒說過的，一個角色一行。</summary>
    public static IEnumerable<string> Problems(List<Avatar> now, List<Avatar> before) =>
        now.Where(a => a.Problem is not null && before.Find(b => b.Id == a.Id)?.Problem != a.Problem).Select(a => $"角色 {a.Id} 的個性檔讀不懂，先用預設的個性：{a.Problem}");

    private static Avatar? Load(string folder)
    {
        var id = Path.GetFileName(folder);
        var model = Path.Combine(folder, "character.p2lrt");
        if (id.StartsWith('.') || !File.Exists(model)) return null;
        var (profile, problem) = Personality(Path.Combine(folder, "profile.json"));
        return new(id, profile.Name.Length > 0 ? profile.Name : id, model, profile, File.GetLastWriteTimeUtc(model), problem);
    }

    /// <summary>不能是空的欄位寫了 null，也算讀不懂。</summary>
    private static readonly JsonSerializerOptions Strict = new(Snake) { RespectNullableAnnotations = true };

    /// <summary>個性檔可以沒有。寫壞時照樣能用這個角色，只是回到預設個性。原因只說在哪一行，不帶檔案的內容：JsonException 的說明裡可能有。</summary>
    private static (Profile Profile, string? Problem) Personality(string place)
    {
        try
        {
            var profile = JsonSerializer.Deserialize<Profile>(File.ReadAllText(place), Strict) ?? throw new JsonException();
            // 上面的檢查不看表格裡面的值；放過去的話，算表情時會出錯，App 連打開都不行
            return profile.Limits.ContainsValue(null!) || profile.Replace.ContainsValue(null!) || profile.Expressions.ContainsValue(null!) ? (new(), "內容不對") : (profile, null);
        }
        catch (FileNotFoundException) { return (new(), null); }
        catch (JsonException error) { return (new(), $"第 {(error.LineNumber ?? 0) + 1} 行{(error.InnerException is JsonException ? "格式" : "內容")}不對"); }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException) { return (new(), error.Message); }
    }

    public static Preferences Preferences(string? folder = null) => Read<Preferences>(Path.Combine(folder ?? Folder, "desktop.json")) ?? new();
    public static void Save(Preferences preferences, string? folder = null) => Write(Path.Combine(folder ?? Folder, "desktop.json"), JsonSerializer.Serialize(preferences, Snake));

    /// <summary>還沒確定送到的話。App 重開之後列出來，由使用者決定要不要送。</summary>
    public static List<T> Queue<T>(string? folder = null) => Read<List<T>>(Path.Combine(folder ?? Folder, "desktop-queue.json")) ?? [];
    public static void SaveQueue<T>(IEnumerable<T> queue, string? folder = null) => Write(Path.Combine(folder ?? Folder, "desktop-queue.json"), JsonSerializer.Serialize(queue, Snake));

    /// <summary>這個 App 在背景開著的對話。這是執行狀態，不是設定，不用備份。</summary>
    public static List<string> Held(string? folder = null) => Read<List<string>>(Path.Combine(folder ?? Folder, "desktop-held.json")) ?? [];
    public static void SaveHeld(IEnumerable<string> ids, string? folder = null) => Write(Path.Combine(folder ?? Folder, "desktop-held.json"), JsonSerializer.Serialize(ids, Snake));

    /// <summary>正在載入的角色。一樣是執行狀態，不用備份。</summary>
    public static string? Loading(string? folder = null) => Read<string[]>(Path.Combine(folder ?? Folder, "desktop-loading.json"))?.FirstOrDefault();
    public static void SaveLoading(string? id, string? folder = null)
    {
        string[] ids = id is null ? [] : [id];
        Write(Path.Combine(folder ?? Folder, "desktop-loading.json"), JsonSerializer.Serialize(ids, Snake));
    }
}

/// <summary>正在載入哪個角色。有些角色檔會讓引擎整個當掉，App 跟著不見，每次打開都再當一次：載入前先記下來，打開時還留著的就是那一個。</summary>
/// <param name="left">上次留下來的。</param>
sealed class Loading(string? left)
{
    private string? now;

    /// <summary>上次載入到一半 App 就不見了的角色。使用者自己選角色之前，都不載入它。</summary>
    public string? Stuck { get; private set; } = left;

    /// <summary>要存起來的。</summary>
    public string? Id => now ?? Stuck;

    public void Begin(string id) => (now, Stuck) = (id, null);

    /// <summary>載入好了，或正常地說載入不了。後來又換了別的角色，就等那一個做完。</summary>
    public void Done(string id)
    {
        if (now == id) now = null;
    }

    /// <summary>App 正常結束：載入到一半的不算出錯。</summary>
    public void End() => now = null;

    public static string Told(string name) => $"上次載入「{name}」的時候，App 沒有正常結束，這次先不載入。要再試一次，就自己選它。";
}
