// 狀態資料夾裡的東西：角色列表與這個 App 的設定。對應 src/store.rs。
using System.Text.Json;

namespace AssistantArthurDesktop;

/// <summary>一個角色：avatars/〈代號〉/ 裡有 character.p2lrt，個性寫在 profile.json（可省略）。Stamp 是角色檔的修改時間，沒變就不用重新載入。</summary>
record Avatar(string Id, string Name, string Model, Profile Profile, DateTime Stamp);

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

    private static Avatar? Load(string folder)
    {
        var id = Path.GetFileName(folder);
        var model = Path.Combine(folder, "character.p2lrt");
        if (id.StartsWith('.') || !File.Exists(model)) return null;
        var profile = Read<Profile>(Path.Combine(folder, "profile.json")) ?? new(); // 個性檔寫壞時照樣能用這個角色，只是回到預設個性
        return new(id, profile.Name.Length > 0 ? profile.Name : id, model, profile, File.GetLastWriteTimeUtc(model));
    }

    public static Preferences Preferences(string? folder = null) => Read<Preferences>(Path.Combine(folder ?? Folder, "desktop.json")) ?? new();
    public static void Save(Preferences preferences, string? folder = null) => Write(Path.Combine(folder ?? Folder, "desktop.json"), JsonSerializer.Serialize(preferences, Snake));

    /// <summary>還沒確定送到的話，App 重開之後接著送。</summary>
    public static List<T> Queue<T>(string? folder = null) => Read<List<T>>(Path.Combine(folder ?? Folder, "desktop-queue.json")) ?? [];
    public static void SaveQueue<T>(IEnumerable<T> queue, string? folder = null) => Write(Path.Combine(folder ?? Folder, "desktop-queue.json"), JsonSerializer.Serialize(queue, Snake));
}
