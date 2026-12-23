// 備份位置和還原清單：背景服務送來的樣子要讀得懂，按鈕能不能按靠的是這裡的判斷。
namespace AssistantArthurDesktop;

[TestClass]
public class BackupTests
{
    [TestMethod]
    public void A_place_that_was_never_chosen_is_empty_not_an_error()
    {
        var state = Service.Read<PlaceState>("""
            {"git": true, "login": "tester", "found": ["assistant-arthur-backup"], "create": true, "problem": "",
             "job": {"running": false, "code": "", "error": "", "page": "https://github.com/login/device"}, "place": null}
            """u8.ToArray());
        Assert.IsNull(state.Place);
        Assert.IsTrue(state.Create);
        CollectionAssert.AreEqual(new[] { "assistant-arthur-backup" }, state.Found);
    }

    [TestMethod]
    public void There_is_nothing_to_bring_back_only_when_the_backup_itself_is_empty()
    {
        static Restorable Read(string settings, string empty, string item = "") =>
            Service.Read<Restorable>(System.Text.Encoding.UTF8.GetBytes($$"""{"new": [{{item}}], "changed": [], "characters": [], "settings": {{settings}}, "empty": {{empty}}}"""));
        Assert.IsTrue(Read("false", "true").Nothing);
        Assert.IsFalse(Read("false", "false").Nothing); // 跟備份一樣：做到一半的角色、紀錄還是會補上
        Assert.IsFalse(Read("true", "true").Nothing);
        var one = Read("false", "true", """{"key": "skills/a", "name": "a", "group": "skill", "newer": false, "files": ["a/SKILL.md"]}""");
        Assert.IsFalse(one.Nothing);
        Assert.AreEqual("skills/a", one.New[0].Key);
    }
}
