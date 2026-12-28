// skill 分類的同步：背景服務送來的樣子要讀得懂，還沒同步過、沒有新的分類時不能當成錯誤。
namespace AssistantSpeakerForCDesktop;

[TestClass]
public class SkillTests
{
    private static Skills.Syncing Read(string sync) => Service.Read<Skills>(System.Text.Encoding.UTF8.GetBytes(
        $$"""{"skills": [], "categories": [{"name": "工作", "subs": ["開發"]}], "editable": [{"name": "工作", "subs": [{"name": "開發", "skills": ["alpha"]}]}], "sync": {{sync}}}""")).Sync;

    [TestMethod]
    public void A_computer_that_never_synced_has_nothing_to_show()
    {
        var sync = Read("""{"on": false, "running": false, "time": null, "problem": "", "news": null, "apart": []}""");
        Assert.IsFalse(sync.On);
        Assert.IsNull(sync.Time);
        Assert.IsNull(sync.News);
    }

    [TestMethod]
    public void News_and_choices_from_the_other_computer_are_read()
    {
        var sync = Read("""
            {"on": true, "running": true, "time": 1.5, "problem": "", "news": {"changes": ["alpha 放到「測試」"], "time": 2.5},
             "apart": [{"skill": "beta", "here": "開發", "there": "未分類"}]}
            """);
        Assert.IsTrue(sync.Running);
        Assert.AreEqual("alpha 放到「測試」", sync.News!.Changes[0]);
        Assert.AreEqual(new Skills.Apart("beta", "開發", "未分類"), sync.Apart[0]);
    }
}
