// 給同一個使用者的其他程式連進來的通道（named pipe）。不開網路埠；只有自己連得到。對應 src/control.rs。
using System.ComponentModel;
using System.Diagnostics;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.Win32.SafeHandles;

namespace AssistantSpeakerForCDesktop;

/// <summary>連進來的程式要 App 做的事。都在別的執行緒呼叫，App 自己轉到主執行緒。</summary>
interface IControl
{
    /// <summary>播完才結束；回傳沒播成的原因。</summary>
    Task<string?> Play(Request.Play what);
    void Stop();
    /// <summary>回傳這一輪是不是從 App 問的。</summary>
    Task<bool> Working(Request.Working what);
    Task<Status> Report();
    /// <summary>等使用者回答；left 代表對方已經不等了（例如在 Claude 的視窗回答）。沒有回答就是 null。</summary>
    Task<JsonNode?> Ask(Request.Ask what, CancellationToken left);
    /// <summary>對話連進來；send 送出的每一行都會到那個對話。</summary>
    void Open(long connection, Request.Connect info, Func<string, bool> send);
    void Event(long connection, SessionEvent what);
    void Close(long connection);
    /// <summary>其他不用等結果的。</summary>
    void Do(Request what);
}

static class Pipe
{
    /// <summary>同時在等人連進來的數量：剛接起一個、下一個還沒準備好的空檔也連得上。</summary>
    private const int Waiting = 4;
    private static long next;

    /// <summary>名稱跟著狀態資料夾走：隔離的環境（例如測試）不會連到真正的 App。assistant_speaker_for_c/avatar.py 用同一個算法。</summary>
    public static string Name(string state) =>
        "assistant-speaker-for-c-desktop-" + Convert.ToHexStringLower(SHA256.HashData(Encoding.UTF8.GetBytes(Path.GetFullPath(state).ToLowerInvariant())))[..16];

    /// <summary>開始接受連線。已經有一個 App 在執行時回傳 false。</summary>
    public static bool Listen(string state, IControl app)
    {
        // Message：一次寫入就是一則，Python 的 multiprocessing.connection 才接得上
        NamedPipeServerStream Make(PipeOptions first = PipeOptions.None) => new(Name(state), PipeDirection.InOut, NamedPipeServerStream.MaxAllowedServerInstances,
            PipeTransmissionMode.Message, PipeOptions.Asynchronous | PipeOptions.CurrentUserOnly | first, 65536, 65536);

        async Task Accept(NamedPipeServerStream pipe)
        {
            while (true)
            {
                try { await pipe.WaitForConnectionAsync(); }
                catch (IOException) // 對方連上又馬上斷線
                {
                    await pipe.DisposeAsync();
                    pipe = Make();
                    continue;
                }
                var now = pipe;
                pipe = Make();
                _ = Task.Run(() => Serve(now, app));
            }
        }

        NamedPipeServerStream one;
        try { one = Make(PipeOptions.FirstPipeInstance); }
        catch (Exception error) when (error is UnauthorizedAccessException or IOException) { return false; }
        _ = Accept(one);
        for (var count = 1; count < Waiting; count++) _ = Accept(Make());
        return true;
    }

    private static async Task Serve(NamedPipeServerStream pipe, IControl app)
    {
        try
        {
            await using (pipe)
            {
                var reader = new StreamReader(pipe, new UTF8Encoding(false));
                var line = reader.ReadLineAsync();
                while (await line is { } text)
                {
                    line = null!;
                    Request request;
                    try { request = Wire.Read<Request>(text); }
                    catch (Exception error) when (error is JsonException or NotSupportedException or InvalidOperationException)
                    {
                        await Say(pipe, new(false, $"看不懂的指令：{error.Message}"));
                        line = reader.ReadLineAsync();
                        continue;
                    }
                    if (request is Request.Connect or Request.Ask && !SameProgram(pipe))
                    {
                        await Say(pipe, new(false, "不是這個 App 的程式"));
                        line = reader.ReadLineAsync();
                        continue;
                    }
                    if (request is Request.Connect info)
                    {
                        await Converse(info, pipe, reader, app);
                        return;
                    }
                    line = reader.ReadLineAsync(); // 一邊做一邊等下一行：讀到結尾就是對方斷線了
                    if (await Answer(request, line, app) is not { } reply) return;
                    await Say(pipe, reply);
                }
            }
        }
        catch (Exception error) when (error is IOException or ObjectDisposedException or OperationCanceledException) { } // 對方斷線
    }

    private static ValueTask Say(PipeStream pipe, Reply reply) => pipe.WriteAsync(Encoding.UTF8.GetBytes(Wire.Write(reply) + "\n"));

    private static async Task<bool> Gone(Task<string?> line)
    {
        try { return await line is null; }
        catch (IOException) { return true; }
    }

    /// <summary>做一件事並回覆；對方先斷線（例如朗讀被打斷）就是 null。</summary>
    private static async Task<Reply?> Answer(Request request, Task<string?> line, IControl app)
    {
        var gone = Gone(line);
        // 對方已經送來下一個指令：留著等這件事結束再處理
        async Task<bool> Left(Task work) => await Task.WhenAny(work, gone) != work && await gone;

        switch (request)
        {
            case Request.Play play:
                var played = app.Play(play);
                if (await Left(played))
                {
                    app.Stop();
                    return null;
                }
                return await played is { } problem ? new(false, problem) : new(true);
            case Request.Ask ask:
                using (var leave = new CancellationTokenSource())
                {
                    var answered = app.Ask(ask, leave.Token);
                    if (!await Left(answered)) return new(true) { Answer = await answered };
                    await leave.CancelAsync();
                    return null;
                }
            case Request.Working working:
                var mine = app.Working(working);
                return new(true) { FromApp = await Task.WhenAny(mine, Task.Delay(1000)) == mine && await mine };
            case Request.Look:
                var report = app.Report();
                return await Task.WhenAny(report, Task.Delay(3000)) == report ? new(true) { Status = await report } : new(false, "沒有回應");
            default:
                app.Do(request);
                return new(true);
        }
    }

    /// <summary>一個對話連著的期間：它送來的消息交給 App，使用者說的話送過去。</summary>
    private static async Task Converse(Request.Connect info, PipeStream pipe, StreamReader reader, IControl app)
    {
        var connection = Interlocked.Increment(ref next);
        var outgoing = System.Threading.Channels.Channel.CreateUnbounded<string>();
        var writing = Task.Run(async () =>
        {
            await foreach (var line in outgoing.Reader.ReadAllAsync()) await pipe.WriteAsync(Encoding.UTF8.GetBytes(line + "\n"));
        });
        app.Open(connection, info, line => !writing.IsCompleted && outgoing.Writer.TryWrite(line));
        try
        {
            while (await reader.ReadLineAsync() is { } line)
            {
                try { app.Event(connection, Wire.Read<SessionEvent>(line)); }
                catch (Exception error) when (error is JsonException or NotSupportedException or InvalidOperationException) { } // 看不懂的一行就略過
            }
        }
        catch (IOException) { }
        finally
        {
            outgoing.Writer.Complete();
            app.Close(connection);
        }
    }

    // ---- 確認對方是誰 ----

    /// <summary>這支程式自己的路徑。跟別人的用同一種問法：安裝資料夾是目錄連結時，問到的都是真正的位置，才比得起來。</summary>
    public static readonly string Own = Program(Environment.ProcessId) ?? Environment.ProcessPath!;

    /// <summary>連線的另一端是不是同一支程式。能送話、回答的連線只給自己人，別的程式不能冒充 App 或對話。</summary>
    public static bool SameProgram(PipeStream pipe)
    {
        uint pid;
        var known = pipe is NamedPipeServerStream ? GetNamedPipeClientProcessId(pipe.SafePipeHandle, out pid) : GetNamedPipeServerProcessId(pipe.SafePipeHandle, out pid);
        return known && Program((int)pid) is { } other && string.Equals(other, Own, StringComparison.OrdinalIgnoreCase);
    }

    public static uint ServerProcess(NamedPipeClientStream pipe) => GetNamedPipeServerProcessId(pipe.SafePipeHandle, out var pid) ? pid : 0;

    /// <summary>某個執行中的程式的完整路徑；看不到就是 null。</summary>
    public static string? Program(int pid)
    {
        using var process = OpenProcess(0x1000 /* 只問基本資訊 */, false, (uint)pid);
        if (process.IsInvalid) return null;
        var path = new StringBuilder(1024);
        var length = (uint)path.Capacity;
        return QueryFullProcessImageName(process, 0, path, ref length) ? path.ToString() : null;
    }

    /// <summary>連到正在執行的 App；沒開就是 null。</summary>
    public static NamedPipeClientStream? Connect(int patience = 100)
    {
        var pipe = new NamedPipeClientStream(".", Name(Store.Folder), PipeDirection.InOut, PipeOptions.Asynchronous | PipeOptions.CurrentUserOnly);
        try
        {
            pipe.Connect(patience);
            return pipe;
        }
        catch (Exception error) when (error is TimeoutException or IOException or UnauthorizedAccessException)
        {
            pipe.Dispose();
            return null;
        }
    }

    [DllImport("kernel32.dll", SetLastError = true)] private static extern bool GetNamedPipeClientProcessId(SafePipeHandle pipe, out uint pid);
    [DllImport("kernel32.dll", SetLastError = true)] private static extern bool GetNamedPipeServerProcessId(SafePipeHandle pipe, out uint pid);
    [DllImport("kernel32.dll", SetLastError = true)] private static extern SafeProcessHandle OpenProcess(uint access, bool inherit, uint pid);
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)] private static extern bool QueryFullProcessImageName(SafeProcessHandle process, uint flags, StringBuilder path, ref uint length);
}
