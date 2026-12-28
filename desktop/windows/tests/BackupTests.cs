// 備份位置和還原清單：背景服務送來的樣子要讀得懂，按鈕能不能按靠的是這裡的判斷。
namespace AssistantSpeakerForCDesktop;

[TestClass]
public class BackupTests
{
    [TestMethod]
    public void A_place_that_was_never_chosen_is_empty_not_an_error()
    {
        var state = Service.Read<PlaceState>("""
            {"git": true, "login": "tester", "found": ["assistant-speaker-for-c-backup"], "create": true, "problem": "",
             "job": {"running": false, "code": "", "error": "", "page": "https://github.com/login/device"}, "place": null}
            """u8.ToArray());
        Assert.IsNull(state.Place);
        Assert.IsTrue(state.Create);
        CollectionAssert.AreEqual(new[] { "assistant-speaker-for-c-backup" }, state.Found);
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
        var one = Read("false", "true", """{"key": "skills/a", "name": "a", "group": "skill", "newer": false, "files": ["a/SKILL.md"], "place": "~/.claude/skills/a", "runs": [], "diff": []}""");
        Assert.IsFalse(one.Nothing);
        Assert.AreEqual("skills/a", one.New[0].Key);
    }

    [STATestMethod]
    public void Where_everything_goes_and_what_will_run_is_on_the_screen()
    {
        Restorable.Item Item(string name, string group, params string[] runs) => new(name, name, group, false, [name], $"~/.claude/{name}", runs, group == "設定" ? ["-舊的", "+新的"] : []);
        var found = new Restorable([Item("mine", "skill"), Item("demo", "記憶")], [Item("settings.json", "設定", "python3 guard.py", "echo [1](2)")], "~/state", ["小青"], true, false);
        var view = RestoreList.Build(found, () => true, _ => { }, [], _ => { });
        Parts(view).OfType<System.Windows.Controls.Expander>().Single().IsExpanded = true; // 會改到哪幾行，打開才看得到
        CollectionAssert.IsSubsetOf(new[] { "~/.claude/settings.json", "看會改到哪幾行", "-舊的\n+新的", "還原後會自動執行、改變連線或放行權限的：", "python3 guard.py", "echo [1](2)", "~/state", "mine：~/.claude/mine", "demo：~/.claude/demo" }, Words(view).ToArray());
        Assert.IsFalse(Words(RestoreList.Build(found with { Changed = [] }, () => true, _ => { }, [], _ => { })).Any(word => word.Contains("自動執行") || word.Contains("哪幾行"))); // 沒有就不用提
    }

    [STATestMethod]
    public void Another_computer_can_be_picked_even_when_this_one_has_nothing_to_bring_back()
    {
        var picked = "";
        var nothing = new Restorable([], [], "~/state", [], false, true, "這台的設定檔是唯讀的。", [new("a1", "這台"), new("windows", "另一台")], "a1");
        var view = RestoreList.Build(nothing, () => true, _ => { }, [], key => picked = key);
        CollectionAssert.Contains(Words(view).ToArray(), "這台的設定檔是唯讀的。");
        var picker = Parts(view).OfType<System.Windows.Controls.ComboBox>().Single();
        Assert.AreEqual("a1", ((System.Windows.Controls.ComboBoxItem)picker.SelectedItem).Tag);
        picker.SelectedIndex = 1;
        Assert.AreEqual("windows", picked);
        var one = nothing with { Computers = [new("a1", "這台")], SettingsProblem = "" };
        var alone = RestoreList.Build(one, () => true, _ => { }, [], _ => { });
        Assert.IsFalse(Parts(alone).OfType<System.Windows.Controls.ComboBox>().Any()); // 只有一台就不用選，但要說是哪一台的
        CollectionAssert.Contains(Words(alone).ToArray(), "用的是這台");
    }

    private static IEnumerable<object> Parts(object thing) =>
        thing is System.Windows.DependencyObject parent ? System.Windows.LogicalTreeHelper.GetChildren(parent).Cast<object>().SelectMany(Parts).Prepend(thing) : [thing];

    private static IEnumerable<string> Words(object thing) => Parts(thing).Select(part => part switch
    {
        System.Windows.Controls.TextBlock text => text.Text,
        System.Windows.Controls.TextBox box => box.Text,
        _ => "",
    }).Where(word => word.Length > 0);
}
