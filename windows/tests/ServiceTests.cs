// 占著背景服務那個埠的可能是這台電腦的另一個帳號：確認是自己的服務之前，什麼都不能送出去。
using System.Net;
using System.Net.Http;

namespace AssistantSpeakerForCDesktop;

[TestClass]
public sealed class ServiceTests : IDisposable
{
    private readonly string place = Path.Combine(Path.GetTempPath(), $"{Guid.NewGuid():N}");
    private readonly Line line = new();

    /// <summary>假的連線：記下送出去的每一樣東西。Token 是對方手上的權杖，不一樣的一律拒絕。</summary>
    private sealed class Line : HttpMessageHandler
    {
        public List<string> Sent { get; } = [];
        public string Token { get; set; } = "mine";
        public Func<HttpResponseMessage>? Greeting { get; set; }
        public Func<HttpResponseMessage> Answer { get; set; } = () => new(HttpStatusCode.OK) { Content = new StringContent("{}") };
        public int Greeted => Sent.Count(s => s.Contains("/hello"));

        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken stop)
        {
            Sent.Add($"{request.Method} {request.RequestUri}\n{request.Headers}\n{(request.Content is null ? "" : await request.Content.ReadAsStringAsync(stop))}");
            if (request.RequestUri!.AbsolutePath != "/hello") return request.Headers.GetValues("X-Assistant-Speaker-For-C-Token").Single() == Token ? Answer() : new(HttpStatusCode.Forbidden);
            var challenge = request.Headers.GetValues("X-Assistant-Speaker-For-C-Challenge").Single();
            return Greeting?.Invoke() ?? new(HttpStatusCode.OK) { Content = new StringContent($$"""{"proof": "{{OwnService.Proof(Token, challenge)}}"}""") };
        }
    }

    private HttpClient Client(long keep = 60_000) => new(new OwnService(line, place) { Keep = keep }) { BaseAddress = new("http://127.0.0.1:47331") };
    private static HttpStatusCode Send(HttpClient client) => client.PostAsync("/api/modeling/key", new StringContent("很重要的內容")).GetAwaiter().GetResult().StatusCode;
    private static HttpStatusCode Look(HttpClient client) => client.GetAsync("/api/state").GetAwaiter().GetResult().StatusCode;

    public ServiceTests() => File.WriteAllText(place, "mine\n");
    public void Dispose() => File.Delete(place);

    /// <summary>tests/test_dashboard.py 有同一組答案。</summary>
    [TestMethod]
    public void Both_sides_work_out_the_same_proof() =>
        Assert.AreEqual("6baa52ced5397ad26ab035a27718a076fbb7855b66b71858867254de7ee73766", OwnService.Proof("abc", "123"));

    [TestMethod]
    public void The_token_goes_only_to_a_service_that_proved_itself()
    {
        using var client = Client();
        Look(client);
        Look(client);
        Assert.HasCount(3, line.Sent);
        Assert.AreEqual(1, line.Greeted);
        Assert.DoesNotContain("mine", line.Sent[0]);
        foreach (var sent in line.Sent.Skip(1)) Assert.Contains("X-Assistant-Speaker-For-C-Token: mine", sent);
    }

    [TestMethod]
    public void Whatever_the_person_typed_is_sent_only_right_after_asking_who_is_there()
    {
        using var client = Client();
        Look(client); // 剛剛才確認過，也要再問一次
        Send(client);
        Send(client);
        Assert.AreEqual(3, line.Greeted);
        line.Token = "theirs"; // 自己的服務停掉，換成別人占著
        Assert.ThrowsExactly<StrangerError>(() => Send(client));
        Assert.HasCount(2, line.Sent.Where(sent => sent.Contains("很重要的內容")));
    }

    private void Refused(string why)
    {
        using var client = Client();
        Assert.Contains(why, Assert.ThrowsExactly<StrangerError>(() => Send(client)).Message);
        Assert.HasCount(1, line.Sent);
        Assert.DoesNotContain("mine", line.Sent[0]);
        Assert.DoesNotContain("很重要的內容", line.Sent[0]);
    }

    [TestMethod]
    public void Nothing_is_sent_to_another_accounts_service()
    {
        line.Token = "theirs";
        Refused("另一個帳號");
    }

    [TestMethod]
    public void Nothing_is_sent_to_some_other_program()
    {
        line.Greeting = () => new(HttpStatusCode.OK) { Content = new StringContent("<html>") };
        Refused("另一個帳號");
    }

    [TestMethod]
    public void An_older_service_has_to_be_restarted_first()
    {
        line.Greeting = () => new(HttpStatusCode.NotFound) { Content = new StringContent("{}") };
        Refused("舊版");
    }

    [TestMethod]
    [DataRow(null)] // 自己的服務從來沒有回答過
    [DataRow("")]
    public void Without_a_token_nobody_can_be_recognised(string? kept)
    {
        if (kept is null) File.Delete(place);
        else File.WriteAllText(place, kept);
        line.Token = "";
        Refused("另一個帳號");
    }

    [TestMethod]
    public void It_asks_again_after_losing_the_connection_or_being_refused()
    {
        using var client = Client();
        Look(client);
        line.Answer = () => throw new HttpRequestException("連不上");
        Assert.ThrowsExactly<HttpRequestException>(() => Look(client));
        line.Token = "theirs"; // 自己的服務停掉，換成別人占著
        Assert.ThrowsExactly<StrangerError>(() => Look(client));
    }

    [TestMethod]
    public void A_service_that_started_again_has_a_new_token_and_nobody_notices()
    {
        using var client = Client();
        Look(client);
        File.WriteAllText(place, "new");
        line.Token = "new";
        Assert.AreEqual(HttpStatusCode.OK, Look(client));
        Assert.AreEqual(2, line.Greeted);
        Assert.Contains("X-Assistant-Speaker-For-C-Token: new", line.Sent[^1]);

        line.Answer = () => new(HttpStatusCode.Forbidden); // 不是權杖的問題：再試一次還是不行就算了
        line.Sent.Clear();
        Assert.AreEqual(HttpStatusCode.Forbidden, Look(client));
        Assert.HasCount(3, line.Sent);
    }

    [TestMethod]
    public void It_asks_again_after_a_while()
    {
        using var client = Client(keep: 0);
        Look(client);
        Look(client);
        Assert.AreEqual(2, line.Greeted);
    }
}
