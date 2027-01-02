// 控制台的資料：讀寫這台電腦上的背景服務（只聽 127.0.0.1）。欄位照 ui/Service.swift。
using System.Diagnostics;
using System.Globalization;
using System.Net;
using System.Net.Http;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace AssistantSpeakerForCDesktop;

/// <summary>Skills：跟著這個開關出現、消失的 skill。</summary>
record Feature(string Key, string Name, string What, bool On, double? LastRun, string Tab, string Parent, string Locked, string[] Skills, double? OpenUntil = null) // OpenUntil：金鑰檔防護暫時開放到什麼時候，沒有開放是 0
{
    public bool IsGuard => Key == "auto_block_credential";
}

/// <summary>Download：加入時要先下載多少，例如「約 160 MB」；不用下載的沒有這個欄位或是空的。</summary>
record Voice(string Id, string Name, string Note, string Group, string? Download = null)
{
    /// <summary>還沒下載，不能試聽。</summary>
    public bool Waits => !string.IsNullOrEmpty(Download);
}

/// <summary>CanManage：背景服務能不能新增、刪除聲音。Sample：使用者自己寫的試聽內容，空的代表用預設範例。</summary>
record Speech(bool Speaking, string Text, string Heard, string Problem, string Voice, string Rate, Voice[] Voices, double? Time, int Pause,
    string[]? Sessions = null, bool? CanManage = null, string? Sample = null);

/// <summary>選單上的聲音，和還可以加進來的。Job 是正在下載的聲音。</summary>
record VoiceChoices(List<Voice> Voices, List<Voice> Offered, string Note, VoiceChoices.Download? Job = null)
{
    public record Download(bool Running, string Name, string Error);
}

record Backup(string Last, bool Ok, bool Scheduled, string[] Skipped, Backup.Project[] Projects, Backup.Work Job)
{
    public record Project(string Name, double? Time, double? Changed);
    public record Work(bool Running, string What, string Result, double? Finished);
}

/// <summary>各專案跟上次備份比，有沒有改過。</summary>
record BackupCheck(BackupCheck.Item[] Projects, double Seconds)
{
    public record Item(string Name, string State, string[] Files);
}

record TodoGroup(string Folder, string Project, string[] Items);
record Today(string Project, string Summary, double Time);

/// <summary>Update：比現在新的版本，沒有就是 null。Codebase：專案放在哪個資料夾。VoiceJob：正在下載的聲音，跟 VoiceChoices.Job 一樣；舊的服務沒有。</summary>
record ServerState(Feature[] Features, Speech Speech, Backup Backup, TodoGroup[] Todos, Today[] Today, string[] Errors, ServerState.Newer? Update = null, ServerState.Folder? Codebase = null,
    VoiceChoices.Download? VoiceJob = null)
{
    public record Newer(string Version, string Url);
    public record Folder(string Path, bool Exists);
}

record Part(string Name, double Cost, double Share, long? Tokens = null)
{
    [System.Text.Json.Serialization.JsonPropertyName("part")] public double Share { get; init; } = Share;
}

/// <summary>Elsewhere：官方算進去、但這幾台電腦的紀錄說明不了的，占一週上限多少。</summary>
record Usage(double Since, Usage.Session[] Sessions, Usage.Sum Total, double Elsewhere, Usage.Syncing Sync, Usage.Week[] Weeks, bool WeeklyOn, Usage.Clock Reset, Usage.Offer? Promotion = null)
{
    public record Ratio(double? Five = null, double? Week = null);
    public record Detail(Part[] Sources, Part[] Kinds, Part[] Models, Part[] Days);
    /// <summary>Machine：哪一台電腦的，空的就是這台。</summary>
    public record Session(string Id, string Project, string Title, string Machine, long Tokens, int Calls, double Cost, double Last, Ratio Share, Detail Detail, double? Peak = null);
    /// <summary>跟使用者的別台電腦同步。Machines 是拿得到資料的別台，Last 是它最後一次用量的時間；Here 是這台的名稱。</summary>
    public record Syncing(bool On, string Problem, string Here, Computer[] Machines);
    public record Computer(string Name, double Last);
    public record Sum(long Tokens, Ratio Share, double? Peak = null);
    public record Offer(string Name, double Factor, double End);
    /// <summary>每週額度什麼時候重設。Weekday 0 是星期一；Source 是 official、own（使用者填的）或 unknown。</summary>
    public record Clock(int Weekday, string Time, string Source);
    public record Item(string Project, string Title, long Tokens, double? ShareMax = null);
    public record Week(string Start, string End, long Tokens, Part[] Folders, Item[] Sessions, double? ShareMax = null, double? PeakMax = null, double? Official = null);
}

record Skill(string Name, string Short, string Description, string? Group, string? Sub, int Files, long Size, double Updated);

/// <summary>Editable：編輯分類用，連同每個分類裡有哪些 skill。</summary>
record Skills([property: System.Text.Json.Serialization.JsonPropertyName("skills")] Skill[] All, Skills.Category[] Categories, Skills.Group[] Editable, Skills.Syncing Sync)
{
    /// <summary>分類在使用者的幾台電腦之間同步。News：從另一台拿到的修改，按「知道了」才不見。</summary>
    public record Syncing(bool On, bool Running, string Problem, Apart[] Apart, double? Time = null, News? News = null);
    public record News(string[] Changes, double Time);
    /// <summary>兩台放得不一樣，要使用者選。</summary>
    public record Apart(string Skill, string Here, string There);
    public record Category(string Name, string[] Subs);
    public record Group(string Name, Part[] Subs);
    public record Part(string Name, [property: System.Text.Json.Serialization.JsonPropertyName("skills")] string[] Names);
}

class ServiceError(string message) : Exception(message);

/// <summary>連得到，但不能確認是自己的背景服務。</summary>
class StrangerError(string message) : ServiceError(message);

/// <summary>送任何東西之前，先確認占著這個埠的是自己的背景服務：這台電腦的其他帳號也用得到同一個埠。
/// 送一串亂數過去，對方要拿只有本人讀得到的權杖算出一樣的結果，對了才帶著權杖送。算法跟 assistant_speaker_for_c/dashboard.py 的 proof 一樣。</summary>
/// <param name="place">權杖的檔案，由背景服務產生。</param>
sealed class OwnService(HttpMessageHandler line, string place) : DelegatingHandler(line)
{
    private record Met(string Token, long Until);
    private Met? met;

    /// <summary>確認過之後記多久（毫秒）。一直記著的話，服務停掉之後換成別人占著這個埠，會不知道。</summary>
    public long Keep { get; init; } = 60_000;

    protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken stop)
    {
        try
        {
            // 要對方做事的，內容可能是使用者剛貼上的金鑰：每次都重新確認，不用記著的
            var response = await Deliver(request, request.Method == HttpMethod.Post, stop);
            if (response.StatusCode != HttpStatusCode.Forbidden) return response;
            response.Dispose();
            return await Deliver(request, true, stop); // 服務重新啟動過，權杖換了。被拒絕的什麼都還沒做，可以再送
        }
        catch
        {
            met = null;
            throw;
        }
    }

    private async Task<HttpResponseMessage> Deliver(HttpRequestMessage request, bool fresh, CancellationToken stop)
    {
        if (fresh || met is not { } now || Environment.TickCount64 >= now.Until) met = now = await Meet(request.RequestUri!, stop);
        request.Headers.Remove("X-Assistant-Speaker-For-C-Token");
        request.Headers.Add("X-Assistant-Speaker-For-C-Token", now.Token);
        return await base.SendAsync(request, stop);
    }

    private async Task<Met> Meet(Uri service, CancellationToken stop)
    {
        var challenge = Convert.ToHexStringLower(RandomNumberGenerator.GetBytes(32));
        using var request = new HttpRequestMessage(HttpMethod.Get, new Uri(service, "/hello"));
        request.Headers.Add("X-Assistant-Speaker-For-C-Challenge", challenge);
        using var response = await base.SendAsync(request, stop);
        var answer = await response.Content.ReadAsStringAsync(stop);
        if (response.StatusCode != HttpStatusCode.OK)
            throw new StrangerError($"背景服務是舊版，請重新啟動它。重新啟動之後還是這樣，就是 {service.Port} 這個埠被另一個帳號或別的程式用了。");
        // 沒有權杖：自己的服務第一次回答之前就會產生，所以在回答的一定是別人
        if (Token() is { Length: > 0 } token && answer.Contains($"\"{Proof(token, challenge)}\"")) return new(token, Environment.TickCount64 + Keep);
        throw new StrangerError($"{service.Port} 這個埠被這台電腦上另一個帳號的語音助教用了，連不到你自己的背景服務。登出那個帳號，半分鐘內就會接上。");
    }

    private string? Token()
    {
        try { return File.ReadAllText(place).Trim(); }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException) { return null; }
    }

    internal static string Proof(string token, string challenge) => Convert.ToHexStringLower(HMACSHA256.HashData(Encoding.UTF8.GetBytes(token), Encoding.UTF8.GetBytes(challenge)));
}

static class Service
{
    private static readonly JsonSerializerOptions Format = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
        // 少了欄位就當成舊版的背景服務，不要用空的資料畫
        RespectRequiredConstructorParameters = true,
    };

    /// <summary>測試時可以換成另外開的服務。</summary>
    private static readonly HttpClient Client = new(new OwnService(new SocketsHttpHandler { UseProxy = false }, Path.Combine(Store.Folder, "service_token")))
    {
        BaseAddress = new($"http://127.0.0.1:{(Environment.GetEnvironmentVariable("ASSISTANT_SPEAKER_FOR_C_DASHBOARD_PORT") is { Length: > 0 } port ? port : "47331")}"),
        Timeout = TimeSpan.FromSeconds(90),
    };

    public static ServerState? State { get; private set; }
    public static string? Offline { get; private set; }
    public static string Toast { get; private set; } = "";
    public static BackupCheck? Check { get; private set; }
    /// <summary>檢查專案有沒有改動時，沒查成的原因。</summary>
    public static string CheckProblem { get; private set; } = "";
    /// <summary>正在編輯的試聽內容；null 代表沒動過，跟著背景服務記住的。</summary>
    public static string? Sample { get; set; }
    /// <summary>使用者看過、按掉的聲音下載失敗。</summary>
    private static string dismissed = "";
    private static int toasts, asked, shown;

    public static bool Speaking => State?.Speech.Speaking == true;
    public static bool BackingUp => State?.Backup.Job.Running == true;
    /// <summary>這個功能有沒有開。關著的功能，頁面和區塊都不出現；還沒讀到資料時先當作開著。</summary>
    public static bool On(string key) => State?.Features.FirstOrDefault(f => f.Key == key)?.On ?? true;

    /// <summary>聲音沒有下載成功、使用者還沒看過的原因；沒有就是空的。「管理聲音」關掉之後才失敗的，在那裡看不到。</summary>
    public static string VoiceFailure => State?.VoiceJob is { } job && job.Error != dismissed ? job.Error : "";

    public static void DismissVoiceFailure()
    {
        dismissed = VoiceFailure;
        Ui.Refresh();
    }

    public static T Read<T>(byte[] data) => JsonSerializer.Deserialize<T>(data, Format) ?? throw new JsonException("空的回應");

    public static async Task<T> Get<T>(string path) => Read<T>(await Load(new(HttpMethod.Get, path)));

    public static Task<byte[]> Post(string path, object body)
    {
        var request = new HttpRequestMessage(HttpMethod.Post, path) { Content = new StringContent(JsonSerializer.Serialize(body), Encoding.UTF8, "application/json") };
        request.Headers.Add("X-Assistant-Speaker-For-C", "1");
        return Load(request);
    }

    private record Saved(bool Ok);

    /// <summary>請背景服務直接存成檔案（body 裡的 file）。不收回來自己存：有些防毒會檢查本機的 HTTP，大的回應會少最後一段。</summary>
    public static async Task Save(string path, object body) => Read<Saved>(await Post(path, body));

    private static async Task<byte[]> Load(HttpRequestMessage request)
    {
        using var response = await Client.SendAsync(request);
        var data = await response.Content.ReadAsByteArrayAsync();
        if ((int)response.StatusCode == 200) return data;
        string? said = null;
        try
        {
            using var reply = JsonDocument.Parse(data);
            foreach (var name in new[] { "error", "message" })
                if (said is null && reply.RootElement.ValueKind == JsonValueKind.Object && reply.RootElement.TryGetProperty(name, out var value)) said = value.GetString();
        }
        catch (JsonException) { }
        throw new ServiceError(said ?? $"背景服務回應 {(int)response.StatusCode}");
    }

    public static string Explain(Exception error) => error is HttpRequestException ? "連不上" : error is TaskCanceledException ? "等太久了" : error.Message;

    public static async Task Refresh()
    {
        var mine = ++asked;
        var (now, problem) = ((ServerState?)null, (string?)null);
        try { now = await Get<ServerState>("/api/state"); }
        catch (JsonException error) { problem = $"背景服務是舊版，請重新啟動它。（{error.Message}）"; }
        catch (StrangerError error) { problem = error.Message; }
        catch (Exception error) { problem = $"背景服務沒有回應。（{Explain(error)}）"; }
        if (mine < shown) return; // 比較早問的晚到了，不能把剛按的開關蓋回舊的樣子
        shown = mine;
        if (now is not null)
        {
            State = now;
            if (now.VoiceJob is not { Error.Length: > 0 }) dismissed = ""; // 又下載了一次，再失敗要重新說
            if (Offline is not null) // 剛接回來：這兩樣只在打開畫面時查，斷線時沒查到，補查一次
            {
                _ = Modeling.Refresh();
                _ = CheckProjects();
            }
        }
        Offline = problem;
        Ui.Refresh();
    }

    /// <summary>看哪些專案改過、還沒備份。打開控制台、備份完，以及視窗開著時每分鐘做一次。</summary>
    public static async Task CheckProjects()
    {
        try
        {
            Check = On("backup") ? await Get<BackupCheck>("/api/backup/check") : null;
            CheckProblem = "";
        }
        catch (Exception error)
        {
            (Check, CheckProblem) = (null, Explain(error));
        }
        Ui.Refresh();
    }

    /// <summary>做一件事，成功或失敗都讓使用者看到，然後更新畫面。</summary>
    public static async Task Act(string path, object body, string done = "")
    {
        try
        {
            await Post(path, body);
            if (done.Length > 0) Say(done);
        }
        catch (Exception error)
        {
            Say(Explain(error));
        }
        await Refresh();
    }

    public const string Starting = "背景服務啟動中，好了會自動打開。";
    /// <summary>連不上時多久再試一次、最多等多久。更新之後背景服務會比 App 晚好，電腦忙的時候更久。</summary>
    internal static (TimeSpan Pause, TimeSpan Limit) Patience { get; set; } = (TimeSpan.FromSeconds(0.5), TimeSpan.FromSeconds(60));

    /// <summary>打開一個開關。連不上背景服務就等它，好了自己做完；開始等的時候叫一次 waiting。回傳沒打開的原因，打開了是空的。
    /// 送到一半斷線的也會再送，所以只能用在重送沒有關係、等的時候不能再按的按鈕。</summary>
    public static async Task<string> TurnOn(string path, object body, Action waiting)
    {
        var (problem, told, clock) = ("", false, Stopwatch.StartNew());
        while (true)
        {
            try { await Post(path, body); }
            catch (HttpRequestException) when (clock.Elapsed < Patience.Limit)
            {
                if (!told) waiting();
                told = true;
                await Task.Delay(Patience.Pause);
                continue;
            }
            catch (HttpRequestException) { problem = "背景服務一直沒有啟動。到控制台的「設定」按「重新啟動」，再回來打開。"; }
            catch (Exception error) { problem = Explain(error); }
            break;
        }
        await Refresh();
        return problem;
    }

    /// <summary>金鑰檔防護的關掉和開放。由 App 直接執行後端的程式，背景服務不接受：那個服務 Claude 也連得到。</summary>
    public static async Task Credential(params string[] arguments)
    {
        try { Say(await Setup.Credential(arguments)); }
        catch (Exception error) { Say(Explain(error)); }
        await Refresh();
    }

    /// <summary>試聽。編輯過的內容會一起送出，由背景服務記住。</summary>
    public static async Task Preview(string voice)
    {
        try
        {
            await Post("/api/speak/preview", State?.Speech.Sample is not null && Sample is { } text ? new { voice, text } : new { voice });
        }
        finally
        {
            _ = Refresh();
        }
    }

    public static async void Say(string message)
    {
        Toast = message;
        var mine = ++toasts;
        Ui.Refresh();
        await Task.Delay(3000);
        if (mine != toasts) return;
        Toast = "";
        Ui.Refresh();
    }

    // 跟 assistant_speaker_for_c/winsched.py 的 install(restart=True) 同一個做法：停掉工作不一定停得掉它開出來的程式，照參數找出來結束，再啟動
    private const string Again = """
        $ErrorActionPreference = 'Stop'
        $task = Get-ScheduledTask -TaskPath '\assistant-speaker-for-c\' -TaskName 'dashboard'
        $task | Stop-ScheduledTask
        $end = [string]$task.Actions[0].Arguments
        Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" | Where-Object { $end -and $_.CommandLine -like ('*' + $end) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        $task | Start-ScheduledTask
        """;

    /// <summary>寫完整的位置：只寫檔名的話，Windows 會先找目前的資料夾，可能執行到別人放在那裡的。</summary>
    internal static string PowerShell { get; } = Path.Combine(Environment.SystemDirectory, "WindowsPowerShell", "v1.0", "powershell.exe");

    /// <summary>重新啟動背景服務，更新程式之後用。</summary>
    public static async Task Restart()
    {
        if (Store.Isolated) // 工作的名稱是固定的：從測試或開發環境動到，就是動到真正在用的那一個
        {
            Say("這是測試環境，不會動到背景服務。");
            return;
        }
        var done = await Command.Run(PowerShell, ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", Convert.ToBase64String(Encoding.Unicode.GetBytes(Again))]);
        if (done.Code != 0)
        {
            Say("背景服務啟動不了，可能還沒安裝。");
            return;
        }
        for (var round = 0; round < 40; round++)
        {
            await Task.Delay(400);
            await Refresh();
            if (Offline is not null) continue;
            Say("背景服務已重新啟動");
            return;
        }
    }
}

/// <summary>執行別的程式：不開黑視窗，輸出一起收回來。</summary>
static class Command
{
    public record Done(int Code, string Out, string Error)
    {
        public string All => string.Join("\n", new[] { Out, Error }.Where(t => t.Length > 0));
    }

    public static async Task<Done> Run(string program, IEnumerable<string> arguments, string? folder = null, IDictionary<string, string>? variables = null)
    {
        var start = new ProcessStartInfo(program, arguments)
        {
            UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true, RedirectStandardInput = true,
            StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8, WorkingDirectory = folder ?? "",
        };
        foreach (var (name, value) in variables ?? new Dictionary<string, string>()) start.Environment[name] = value;
        using var process = Process.Start(start) ?? throw new IOException($"打不開 {Path.GetFileName(program)}");
        process.StandardInput.Close();
        var output = process.StandardOutput.ReadToEndAsync();
        var problem = process.StandardError.ReadToEndAsync();
        await Task.WhenAll(output, problem, process.WaitForExitAsync());
        return new(process.ExitCode, (await output).Trim(), (await problem).Trim());
    }
}

/// <summary>文字格式。</summary>
static class Show
{
    private static readonly CultureInfo Taiwan = CultureInfo.GetCultureInfo("zh-TW");
    public static readonly string[] Weekdays = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"];

    public static string Ago(double? time)
    {
        if (time is not > 0) return "還沒跑過";
        var seconds = Math.Max(0, (long)(DateTimeOffset.Now.ToUnixTimeSeconds() - time.Value));
        return seconds switch
        {
            < 60 => "剛剛",
            < 3600 => $"{seconds / 60} 分鐘前",
            < 86400 => $"{seconds / 3600} 小時前",
            _ => $"{seconds / 86400} 天前",
        };
    }

    private static DateTime Local(double time) => DateTimeOffset.FromUnixTimeMilliseconds((long)(time * 1000)).LocalDateTime;
    public static string Moment(double time) => Local(time).ToString("M月d日 tth:mm", Taiwan);
    public static string Day(double time) => Local(time).ToString("yyyy-MM-dd", CultureInfo.InvariantCulture);

    public static string Tokens(long count) => count switch
    {
        >= 100_000_000 => $"{count / 1e6:0}M",
        >= 1_000_000 => $"{count / 1e6:0.0}M",
        >= 1000 => $"{count / 1e3:0}K",
        _ => $"{count}",
    };

    /// <summary>占比一律寫成小數，例如 0.56。</summary>
    public static string Ratio(double? value) => value switch
    {
        null => "資料不足",
        > 0 and < 0.001 => "不到 0.001",
        0 or >= 0.1 => value.Value.ToString("0.00", CultureInfo.InvariantCulture),
        _ => value.Value.ToString("0.000", CultureInfo.InvariantCulture),
    };

    public static string Size(long bytes) => bytes < 1024 ? $"{bytes} B" : bytes < 1_048_576 ? $"{bytes / 1024.0:0.0} KB" : $"{bytes / 1_048_576.0:0.0} MB";
}
