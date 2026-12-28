// 其他程式跟這個 App 說話的格式：一行一個 JSON，跟 src/protocol.rs 相同。
//
// 播放（play）會等到播完才回覆；送出播放的那條連線一斷，就停止播放。
// 使用者輸入的話和回答只會從 App 往外送：沒有任何指令可以替使用者說話或回答。
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.Json.Serialization;

namespace AssistantSpeakerForCDesktop;

[JsonPolymorphic(TypeDiscriminatorPropertyName = "cmd")]
[JsonDerivedType(typeof(Play), "play")]
[JsonDerivedType(typeof(Caption), "caption")]
[JsonDerivedType(typeof(Stop), "stop")]
[JsonDerivedType(typeof(Working), "work")]
[JsonDerivedType(typeof(Wear), "avatar")]
[JsonDerivedType(typeof(Show), "show")]
[JsonDerivedType(typeof(Raise), "on_top")]
[JsonDerivedType(typeof(Reload), "reload")]
[JsonDerivedType(typeof(Restored), "restored")]
[JsonDerivedType(typeof(Open), "open")]
[JsonDerivedType(typeof(Import), "import")]
[JsonDerivedType(typeof(Quit), "quit")]
[JsonDerivedType(typeof(Look), "status")]
[JsonDerivedType(typeof(Connect), "session")]
[JsonDerivedType(typeof(Ask), "ask")]
abstract record Request
{
    /// <summary>播一段聲音並對嘴。Face 是說這段話時的表情，Text 是同步顯示的字幕。</summary>
    public sealed record Play(string Path, string? Face = null, string? Text = null) : Request;
    /// <summary>不出聲，只用字幕顯示。</summary>
    public sealed record Caption(string Text) : Request;
    public sealed record Stop : Request;
    /// <summary>Claude 的工作狀態，用來決定表情。Prompt 是剛送出的話，用來認出是不是從這裡送的。</summary>
    public sealed record Working(string Session, Work State, string? Prompt = null) : Request;
    /// <summary>換角色。</summary>
    public sealed record Wear(string Id) : Request;
    public sealed record Show(bool Visible) : Request;
    public sealed record Raise(bool OnTop) : Request;
    /// <summary>角色資料夾有變動，重新讀。</summary>
    public sealed record Reload : Request;
    /// <summary>設定檔從備份拿回來了：重新讀，並照備份開關「登入時自動打開」。</summary>
    public sealed record Restored(bool Login) : Request;
    /// <summary>打開視窗：chat（對話框）、dashboard（控制台），或控制台的某一頁。</summary>
    public sealed record Open(string Window) : Request;
    /// <summary>在檔案總管點兩下角色檔案：匯入。只有 Windows 有，Mac 由系統直接交給執行中的 App。</summary>
    public sealed record Import(string[] Files) : Request;
    public sealed record Quit : Request;
    public sealed record Look : Request;
    /// <summary>一個對話連進來，之後這條連線雙向使用：App 送 Prompt，對方送 SessionEvent。</summary>
    /// <param name="From">同一個視窗換過對話（例如 /clear）：換之前是哪一個。第一次連上時說一次。</param>
    public sealed record Connect(string Session, string Cwd, string Title = "", string? From = null) : Request;
    /// <summary>Claude 在等使用者選擇或允許；使用者回答後才回覆。</summary>
    /// <param name="Unattended">Claude Code 說這個對話沒有人在看。</param>
    public sealed record Ask(string Session, string Tool, JsonNode? Input = null, string Cwd = "", bool Unattended = false) : Request;
}

/// <summary>對話那邊送來的消息。</summary>
[JsonPolymorphic(TypeDiscriminatorPropertyName = "event")]
[JsonDerivedType(typeof(State), "state")]
[JsonDerivedType(typeof(Renamed), "title")]
[JsonDerivedType(typeof(Sent), "sent")]
abstract record SessionEvent
{
    /// <summary>busy、waiting（等使用者）或 idle。</summary>
    public sealed record State(string Status) : SessionEvent;
    public sealed record Renamed(string Title) : SessionEvent;
    /// <summary>送過去的話有沒有真的送進對話。</summary>
    public sealed record Sent(long Id, string? Error = null) : SessionEvent;
}

/// <summary>使用者在 App 裡輸入的話。</summary>
record Prompt(long Id, [property: JsonPropertyName("prompt")] string Words);

record Reply(bool Ok, string? Error = null)
{
    public Status? Status { get; init; }
    /// <summary>這一輪是使用者在 App 裡問的，回覆要在這裡說出來。</summary>
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] public bool FromApp { get; init; }
    /// <summary>使用者的回答，照 Claude Code 的 hook 格式。沒有回答就省略。</summary>
    public JsonNode? Answer { get; init; }
}

record Status(string Version, string Avatar, AvatarItem[] Avatars, bool Visible, bool OnTop, bool Speaking, string Face, float FramesPerSecond, int Sessions, int Asks);

/// <summary>Faces 是這個角色的表情。</summary>
record AvatarItem(string Id, string Name, string[] Faces);

static class Wire
{
    private static readonly JsonSerializerOptions Format = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower, RespectRequiredConstructorParameters = true, AllowOutOfOrderMetadataProperties = true,
        DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull, Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
        Converters = { new JsonStringEnumConverter(JsonNamingPolicy.SnakeCaseLower, false) },
    };

    public static T Read<T>(string line) => JsonSerializer.Deserialize<T>(line, Format) ?? throw new JsonException("是空的");
    public static string Write<T>(T item) => JsonSerializer.Serialize(item, Format);
}
