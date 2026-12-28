// 第一次設定、更新後重新設定、移除，還有控制台多久更新一次：出錯的時候要讓使用者看得到，也還接得回去。
using System.Reflection;

namespace AssistantSpeakerForCDesktop;

[TestClass]
public class SetupTests
{
    private static readonly Func<string, Task<string>> Real = Setup.Run;

    private static readonly Func<string[], Task<string>> RealSwitch = Setup.Credential;

    [TestCleanup]
    public void End() => (Setup.Run, Setup.Credential) = (Real, RealSwitch);

    /// <summary>假裝執行安裝：安裝那一步一定失敗，fresh 是「是不是第一次」的回答。</summary>
    private static void Fail(string fresh) =>
        Setup.Run = command => command == "fresh" ? Task.FromResult(fresh) : Task.FromException<string>(new ServiceError("排程沒有裝好"));

    [TestMethod]
    public void A_first_setup_that_failed_once_still_asks_which_features_to_use()
    {
        Fail("yes");
        Setup.Install().Wait();
        Assert.AreEqual(Setup.Stage.Failed, Setup.Step);
        Fail("no"); // 失敗的那次已經留下一些檔案，再問就不算第一次了
        Setup.Again().Wait();
        Setup.Next();
        Assert.AreEqual(Setup.Stage.Features, Setup.Step);
    }

    /// <summary>金鑰檔防護的關掉和開放由 App 自己執行後端的程式：背景服務 Claude 也連得到，不能交給它。</summary>
    [TestMethod]
    public void The_key_file_guard_is_switched_without_the_service()
    {
        List<string> ran = [];
        FakeService.Start(_ => Task.FromException<string>(new ServiceError("連不上")));
        Setup.Credential = arguments =>
        {
            ran.Add(string.Join(" ", arguments));
            return arguments[0] == "off" ? Task.FromResult("關掉了") : Task.FromException<string>(new ServiceError("時間寫錯了"));
        };
        Service.Credential("off").Wait();
        Assert.AreEqual("關掉了", Service.Toast);
        Service.Credential("open", "99h").Wait();
        Assert.AreEqual("時間寫錯了", Service.Toast);
        CollectionAssert.AreEqual(new[] { "off", "open 99h" }, ran);
        Assert.IsEmpty(FakeService.Sent("/api/feature"));
    }

#if DEBUG
    [STATestMethod]
    public void Setting_up_again_after_an_update_opens_the_window_only_when_it_failed()
    {
        var folder = typeof(Screenshots).GetField("folder", BindingFlags.NonPublic | BindingFlags.Static)!;
        folder.SetValue(null, "x"); // 視窗開在螢幕外面，不擋到正在用電腦的人
        try
        {
            Fail("no");
            Setup.Install(false).Wait();
            Assert.IsFalse(Setup.Showing); // 使用者自己按的，視窗本來就開著；關掉了就不用再打開
            Setup.Install(true).Wait();
            Assert.IsTrue(Setup.Showing);
            Assert.AreEqual((Setup.Stage.Failed, "更新後重新設定失敗：排程沒有裝好"), (Setup.Step, Setup.Said));
        }
        finally
        {
            Setup.Close();
            folder.SetValue(null, "");
        }
    }
#endif

    [TestMethod]
    public void What_could_not_be_deleted_is_named_and_does_not_stop_the_rest()
    {
        var (told, done) = (new List<string>(), false);
        Setup.Discard(@"C:\狀態資料夾", () => throw new OperationCanceledException("檔案正在使用"), told.Add); // 使用者在系統的視窗按取消也算
        Setup.Discard("App", () => done = true, told.Add);
        Assert.IsTrue(done);
        Assert.HasCount(1, told);
        Assert.Contains(@"C:\狀態資料夾", told[0]);
        Assert.Contains("檔案正在使用", told[0]);
        Assert.DoesNotContain("移除失敗", told[0]);
    }

    [TestMethod]
    [DataRow(true, true, Page.Overview, false, 1)] // 說話或備份中：看得勤一點，備份做完才會馬上知道
    [DataRow(true, false, Page.Skills, false, 1)]
    [DataRow(false, true, Page.Overview, false, 5)]
    [DataRow(false, true, Page.Interaction, false, 5)]
    [DataRow(false, true, Page.Settings, false, 60)] // 這一頁用不到
    [DataRow(false, true, Page.Settings, true, 5)] // 連不上的提示每一頁都有，恢復了要看得到
    [DataRow(false, false, Page.Overview, false, 60)] // 縮到最小
    [DataRow(false, false, Page.Overview, true, 60)]
    public void The_dashboard_slows_down_when_nobody_needs_it(bool busy, bool seen, object page, bool offline, int seconds) =>
        Assert.AreEqual(seconds, Dashboard.Pace(busy, seen, (Page)page, offline));

    [TestMethod]
    public void Coming_back_ends_a_long_wait_at_once()
    {
        var waiting = Dashboard.Rest(60);
        Assert.IsFalse(waiting.IsCompleted);
        Dashboard.Wake();
        Assert.IsTrue(waiting.Wait(5000));
        Assert.IsFalse(Dashboard.Rest(60).IsCompleted); // 下一次照樣要等
    }

    [TestMethod]
    public void The_daily_backup_is_only_promised_when_its_switch_is_on()
    {
        Assert.Contains("中午 12:00", OverviewPage.Daily(true, true));
        Assert.Contains("還沒設定", OverviewPage.Daily(true, false));
        foreach (var scheduled in new[] { true, false }) Assert.Contains("打開「全域備份」", OverviewPage.Daily(false, scheduled));
    }

    [TestMethod]
    public void The_program_that_restarts_the_service_is_the_one_that_came_with_windows()
    {
        Assert.IsTrue(File.Exists(Service.PowerShell));
        Assert.StartsWith(Environment.SystemDirectory, Service.PowerShell); // 只有檔名的話，會先找到目前資料夾裡的
    }
}
