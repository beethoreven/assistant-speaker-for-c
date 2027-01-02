// 用量頁：背景服務送來的樣子要讀得懂，別台電腦的資料到哪裡要說清楚。
namespace AssistantSpeakerForCDesktop;

[TestClass]
public class UsageTests
{
    private static Usage Read(string sync, string machine = "") => Service.Read<Usage>(System.Text.Encoding.UTF8.GetBytes(
        $$$"""
        {"period": "week", "since": 1.0, "official": {}, "unknown_models": {}, "promotion": null, "weeks": [], "weekly_on": false,
         "total": {"cost": 3.5, "tokens": 12, "share": {"five": null, "week": 0.25}, "peak": null, "peak_at": null}, "elsewhere": 0.02,
         "reset": {"weekday": 5, "time": "08:00", "source": "official"}, "sync": {{{sync}}},
         "sessions": [{"id": "a", "project": "demo", "folder": "/x", "machine": "{{{machine}}}", "title": "標題", "tokens": 12, "cost": 3.5, "calls": 2, "counted": 3.5,
                       "share": {"five": null, "week": 0.25}, "peak": null, "last": 2.0, "detail": {"sources": [], "kinds": [], "models": [], "days": []}}]}
        """));

    [TestMethod]
    public void A_conversation_from_another_computer_says_which_one()
    {
        var usage = Read("""{"on": true, "problem": "", "here": "Windows", "machines": [{"name": "Mac", "last": 1798884609.5}]}""", "Mac");
        Assert.AreEqual("Mac", usage.Sessions[0].Machine);
        Assert.AreEqual(0.02, usage.Elsewhere);
        StringAssert.Contains(UsagePage.Sync(usage.Sync), "Mac 最後一次用量");
    }

    [TestMethod]
    public void Being_off_alone_or_offline_is_explained()
    {
        StringAssert.Contains(UsagePage.Sync(Read("""{"on": false, "problem": "", "here": "Windows", "machines": []}""").Sync), "是關的");
        StringAssert.Contains(UsagePage.Sync(Read("""{"on": true, "problem": "", "here": "Windows", "machines": []}""").Sync), "還沒有別台電腦的用量");
        StringAssert.Contains(UsagePage.Sync(Read("""{"on": true, "problem": "連不上", "here": "Windows", "machines": []}""").Sync), "連不上");
    }
}
