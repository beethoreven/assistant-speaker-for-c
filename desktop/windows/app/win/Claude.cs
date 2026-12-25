// 呼叫 claude 指令：開新對話、叫醒既有的對話、用完放手。對應 src/mac/claude.rs。
using System.Text.Json;
using System.Text.Json.Nodes;

namespace AssistantArthurDesktop;

static class Claude
{
    private const string AlreadyOpen = "這個對話正在 Claude 裡開著，但還沒接上人物。把 Claude 結束再重新打開一次，就能從這裡說話了。";
    /// <summary>安裝終端機版的說明。</summary>
    public const string Guide = "https://code.claude.com/docs/en/setup";
    /// <summary>只裝桌面版的人沒有這個指令。</summary>
    internal const string NotInstalled = $"這台沒有終端機版的 Claude Code（claude.exe），只能對已經打開的對話說話；要叫醒或開新對話請先安裝：{Guide}";

    /// <summary>只認 claude.exe：npm 裝的 claude.cmd 會經過命令提示字元，使用者說的話可能被當成指令執行。</summary>
    private static string? Find() => (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)
        .Append(Path.Combine(Store.Home, ".local", "bin")).Select(folder => Path.Combine(folder.Trim('"'), "claude.exe")).FirstOrDefault(File.Exists);

    private static Task<string> Run(string folder, params string[] arguments) => Call(folder, arguments, null);

    /// <summary>只查資料的可以有時限。送話的不行：時間到了也不知道送到了沒，再送會變成兩次。</summary>
    private static async Task<string> Query(string folder, params string[] arguments)
    {
        try { return await Call(folder, arguments, TimeSpan.FromSeconds(30)); }
        catch (TimeoutException) { throw new ServiceError("等了 30 秒，Claude 都沒有回應。"); }
    }

    /// <summary>參數分開傳，內容不會被當成指令。</summary>
    private static async Task<string> Call(string folder, string[] arguments, TimeSpan? limit)
    {
        if (Find() is not { } program) throw new ServiceError(NotInstalled);
        if (!Directory.Exists(folder)) throw new ServiceError($"找不到資料夾：{folder}");
        var done = await Command.Run(program, arguments, folder, limit: limit);
        if (done.Code == 0) return done.Out;
        throw new ServiceError(done.All.Contains("not trusted")
            ? "這個資料夾還沒有被 Claude Code 信任。請先在終端機進到那個資料夾、執行 claude，選擇信任，再回來試一次。"
            : $"Claude 沒有接下這句話：{done.All}");
    }

    public static Task Start(string folder, string text) => Run(folder, "--name", Name(text), "--bg", "--", text);

    /// <summary>新對話的名字用第一句話的開頭。</summary>
    public static string Name(string text)
    {
        var line = text.Trim().TrimStart('-').ReplaceLineEndings(" ");
        return line.Length > 24 ? line[..(char.IsHighSurrogate(line[23]) ? 23 : 24)] : line;
    }

    /// <summary>真的要放進指令之前再看一次編號，不管它是從哪裡來的。</summary>
    internal static string Number(string id) => Conversations.Proper(id) ? id : throw new ServiceError("這個對話的編號不對，沒有送出去。");

    /// <summary>在背景接著同一個對話說。先確認沒有別的程式開著它：兩邊同時寫同一份紀錄會漏掉訊息。</summary>
    public static async Task Wake(Conversation conversation, string text)
    {
        var id = Number(conversation.Id);
        if (Lists(await Query(conversation.Cwd, "agents", "--json"), id)) throw new ServiceError(AlreadyOpen);
        await Run(conversation.Cwd, ["--resume", id, .. conversation.Options, "--bg", "--", text]);
    }

    /// <summary>這個對話在不在執行中的清單上。回答不是清單就是沒查到，不能當成沒有人開著它。</summary>
    internal static bool Lists(string agents, string id)
    {
        try { return (JsonNode.Parse(agents) as JsonArray ?? throw new JsonException("回答不是清單")).Any(one => (one as JsonObject)?["sessionId"]?.ToString() == id); }
        catch (JsonException error) { throw new ServiceError($"查不到正在執行的對話：{error.Message}"); }
    }

    /// <summary>放掉背景裡的對話。內容都留著，之後在哪裡都能接著說。</summary>
    public static async Task Release(string id)
    {
        try { await Run(Store.Home, "stop", Number(id).Length > 8 ? id[..8] : id); }
        catch (ServiceError) { } // 已經自己結束了
    }

    /// <summary>在 Claude 裡打開。從 App 開的對話，桌面版還不知道，要請它接手。</summary>
    public static async Task Reveal(Conversation conversation)
    {
        if (conversation.Desktop is { } id) Ui.Browse($"claude://claude.ai/epitaxy/{id}");
        else await Run(conversation.Cwd, "--desktop", "--resume", Number(conversation.Id));
    }
}
