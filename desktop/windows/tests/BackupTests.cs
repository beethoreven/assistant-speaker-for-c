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
    public void A_login_that_fails_at_once_still_says_why()
    {
        FakeService.Start(path => Task.FromResult(path != "/api/github" ? "{}" : """
            {"git": true, "login": "", "found": [], "create": false, "problem": "",
             "job": {"running": false, "code": "", "error": "登入沒有完成：連不上 github.com", "page": ""}, "place": null}
            """));
        BackupPlace.LogIn().Wait();
        Assert.AreEqual("登入沒有完成：連不上 github.com", BackupPlace.Problem);
        BackupPlace.Refresh().Wait();
        Assert.AreEqual("", BackupPlace.Problem); // 之後再打開，不會一直提上一次的事
    }

    [TestMethod]
    public void There_is_nothing_to_bring_back_only_when_the_backup_itself_is_empty()
    {
        static Restorable Read(string settings, string empty, string item = "") =>
            Service.Read<Restorable>(System.Text.Encoding.UTF8.GetBytes($$"""{"new": [{{item}}], "changed": [], "place": "~/state", "characters": [], "settings": {{settings}}, "empty": {{empty}}}"""));
        Assert.IsTrue(Read("false", "true").Nothing);
        Assert.IsFalse(Read("false", "false").Nothing); // 跟備份一樣：做到一半的角色、紀錄還是會補上
        Assert.IsFalse(Read("true", "true").Nothing);
        var one = Read("false", "true", """{"key": "skills/a", "name": "a", "group": "skill", "newer": false, "files": ["a/SKILL.md"], "place": "~/.claude/skills/a", "runs": []}""");
        Assert.IsFalse(one.Nothing);
        Assert.AreEqual("skills/a", one.New[0].Key);
    }

    [STATestMethod]
    public void Where_everything_goes_and_what_will_run_is_on_the_screen()
    {
        Restorable.Item Item(string name, string group, params string[] runs) => new(name, name, group, false, [name], $"~/.claude/{name}", runs);
        var found = new Restorable([Item("mine", "skill"), Item("demo", "記憶")], [Item("settings.json", "設定", "python3 guard.py", "echo [1](2)")], "~/state", ["小青"], true, false);
        var words = Words(RestoreList.Build(found, () => true, _ => { }, [])).ToArray();
        CollectionAssert.IsSubsetOf(new[] { "~/.claude/settings.json", "還原後 Claude Code 會自動執行這些指令：", "python3 guard.py", "echo [1](2)", "~/state", "mine：~/.claude/mine", "demo：~/.claude/demo" }, words);
        Assert.IsFalse(Words(RestoreList.Build(found with { Changed = [] }, () => true, _ => { }, [])).Any(word => word.Contains("自動執行"))); // 沒有就不用提

        static IEnumerable<string> Words(object thing) => thing switch
        {
            System.Windows.Controls.TextBlock text => [text.Text],
            System.Windows.Controls.TextBox box => [box.Text],
            System.Windows.DependencyObject parent => System.Windows.LogicalTreeHelper.GetChildren(parent).Cast<object>().SelectMany(Words),
            _ => [],
        };
    }
}
