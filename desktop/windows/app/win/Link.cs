// 這支程式的另外幾種用法。前兩種由 Claude Code 啟動，對應 src/link.rs：
//
// - --bridge：一個對話開著的期間都在執行，把使用者在 App 裡說的話帶進那個對話。
// - --ask：Claude 要使用者選擇或允許時執行，等使用者在 App 裡回答。
// - --exit：給安裝程式用，請 App 和所有的 --bridge 結束，檔案才換得掉。
//
// App 沒開時，前兩種都不影響 Claude：--bridge 安靜地等 App 打開，--ask 立刻結束，由 Claude 自己的視窗詢問。
using System.Diagnostics;
using System.IO.Pipes;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace AssistantSpeakerForCDesktop;

static class Link
{
    private static readonly TimeSpan Again = TimeSpan.FromSeconds(5);
    /// <summary>不用等結果的指令，App 一收到就會回答。過了這麼久還沒有，就是卡住了。</summary>
    private static readonly TimeSpan Patience = TimeSpan.FromSeconds(3);
    private static readonly UTF8Encoding Utf8 = new(false);

    private static StreamReader Input() => new(Console.OpenStandardInput(), Utf8);

    private static void Output(string line)
    {
        using var output = Console.OpenStandardOutput();
        output.Write(Utf8.GetBytes(line + "\n"));
        output.Flush();
    }

    private static string Argument(string[] args, string name) => Array.IndexOf(args, name) is >= 0 and var at && at + 1 < args.Length ? args[at + 1] : "";

    /// <summary>連到 App，而且確定對方是同一支程式。</summary>
    private static NamedPipeClientStream? Connect()
    {
        if (Pipe.Connect() is not { } pipe) return null;
        if (Pipe.SameProgram(pipe)) return pipe;
        pipe.Dispose();
        return null;
    }

    public static async Task Bridge(string[] args)
    {
        var transcript = Argument(args, "--transcript");
        var hello = new Request.Connect(Argument(args, "--bridge"), Argument(args, "--cwd"), From: Argument(args, "--from") is { Length: > 0 } old ? old : null);
        NamedPipeClientStream? app = null;
        var sending = new SemaphoreSlim(1, 1);
        var (status, shown) = ("idle", "");

        async Task Send(SessionEvent what)
        {
            await sending.WaitAsync();
            try { if (app is { } pipe) await pipe.WriteAsync(Utf8.GetBytes(Wire.Write(what) + "\n")); }
            catch (Exception error) when (error is IOException or ObjectDisposedException) { } // 讀的那一邊會發現斷線
            finally { sending.Release(); }
        }

        // 對話 → App。標準輸入關閉代表對話結束了
        async Task Listen()
        {
            using var input = Input();
            while (await input.ReadLineAsync() is { } line)
            {
                SessionEvent what;
                try { what = Wire.Read<SessionEvent>(line); }
                catch (JsonException) { continue; }
                if (what is SessionEvent.State state) status = state.Status;
                await Send(what);
                if (what is SessionEvent.State { Status: "busy" } && Title(transcript) is { Length: > 0 } title && title != shown)
                {
                    shown = title;
                    await Send(new SessionEvent.Renamed(title));
                }
            }
        }

        // App → 對話
        async Task Speak()
        {
            for (; ; await Task.Delay(Again))
            {
                if (Connect() is not { } pipe) continue;
                await using (pipe)
                {
                    try
                    {
                        shown = Title(transcript);
                        await pipe.WriteAsync(Utf8.GetBytes(Wire.Write<Request>(hello with { Title = shown }) + "\n"));
                        app = pipe; // 先報上名字，才開始轉送消息
                        hello = hello with { From = null }; // 只說一次：之後舊的那個可能在別的視窗又打開了，對它說的話不能搬過來
                        await Send(new SessionEvent.State(status));
                        using var reader = new StreamReader(pipe, Utf8, leaveOpen: true);
                        while (await reader.ReadLineAsync() is { } line) Output(line); // 由對話裡的那一端讀取
                    }
                    catch (IOException) { }
                    await sending.WaitAsync();
                    app = null;
                    sending.Release();
                }
            }
        }

        await Task.WhenAny(Task.Run(Listen), Task.Run(Speak));
    }

    /// <summary>對話的標題寫在對話紀錄裡，有改名就會再寫一次，所以取最後一個。</summary>
    internal static string Title(string transcript)
    {
        const int tail = 4 * 1024 * 1024;
        try
        {
            using var file = new FileStream(transcript, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
            file.Seek(-Math.Min(tail, file.Length), SeekOrigin.End);
            using var reader = new StreamReader(file, Utf8);
            var (own, ai) = ("", "");
            while (reader.ReadLine() is { } line)
            {
                if (line.Contains("custom-title")) own = Named(line, "custom-title", "customTitle") ?? own;
                if (line.Contains("ai-title")) ai = Named(line, "ai-title", "aiTitle") ?? ai;
            }
            return own.Length > 0 ? own : ai;
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or ArgumentException)
        {
            return "";
        }

        static string? Named(string line, string kind, string key)
        {
            try { return JsonNode.Parse(line) is JsonObject data && data["type"]?.ToString() == kind ? data[key]?.ToString() : null; }
            catch (JsonException) { return null; }
        }
    }

    public static async Task Ask()
    {
        try
        {
            using var input = Input();
            var data = JsonNode.Parse(await input.ReadToEndAsync());
            string Text(string key) => data?[key]?.ToString() ?? "";
            var ask = new Request.Ask(Text("session_id"), Text("tool_name"), data?["tool_input"]?.DeepClone(), Text("cwd"),
                Environment.GetEnvironmentVariable("CLAUDE_CODE_SESSION_ATTENDED") == "0");
            if (Connect() is not { } pipe) return;
            await using (pipe)
            {
                await pipe.WriteAsync(Utf8.GetBytes(Wire.Write<Request>(ask) + "\n"));
                using var reader = new StreamReader(pipe, Utf8);
                if (await reader.ReadLineAsync() is { } line && Wire.Read<Reply>(line).Answer is { } answer) Output(answer.ToJsonString());
            }
        }
        catch (Exception error) when (error is IOException or JsonException) { }
    }

    /// <summary>送一個不用等結果的指令給正在執行的 App；沒開、卡住不回答就是 false。</summary>
    public static async Task<bool> Tell(Request what, Action<uint>? before = null)
    {
        if (Pipe.Connect() is not { } pipe) return false;
        await using (pipe)
        {
            before?.Invoke(Pipe.ServerProcess(pipe));
            return await Tell(pipe, what, Patience);
        }
    }

    /// <summary>App 卡住時照樣連得上，只是不會回答：不能一直等，安裝程式也在等這支程式結束。</summary>
    internal static async Task<bool> Tell(PipeStream pipe, Request what, TimeSpan patience)
    {
        using var enough = new CancellationTokenSource(patience);
        try
        {
            await pipe.WriteAsync(Utf8.GetBytes(Wire.Write(what) + "\n"), enough.Token);
            using var reader = new StreamReader(pipe, Utf8, leaveOpen: true);
            return await reader.ReadLineAsync(enough.Token) is not null;
        }
        catch (Exception error) when (error is IOException or OperationCanceledException)
        {
            return false;
        }
    }

    /// <summary>請 App 結束，再結束其他還在執行的同一支程式。</summary>
    public static async Task<int> Exit()
    {
        var end = Environment.TickCount64 + 8000; // 等它回答的時間也算在裡面
        await Tell(new Request.Quit());
        while (true)
        {
            var others = Process.GetProcessesByName(Path.GetFileNameWithoutExtension(Pipe.Own))
                .Where(p => p.Id != Environment.ProcessId && string.Equals(Pipe.Program(p.Id), Pipe.Own, StringComparison.OrdinalIgnoreCase)).ToArray();
            if (others.Length == 0) return 0;
            if (Environment.TickCount64 > end - 5000) // 先給 App 三秒自己收尾
                foreach (var other in others)
                    try { other.Kill(); }
                    catch (Exception error) when (error is InvalidOperationException or System.ComponentModel.Win32Exception) { }
            if (Environment.TickCount64 > end) return 1;
            await Task.Delay(200);
        }
    }
}
