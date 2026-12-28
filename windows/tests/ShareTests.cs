// 角色存成的檔案：檔名，和點兩下時交給 App 的路徑。
namespace AssistantSpeakerForCDesktop;

[TestClass]
public class ShareTests
{
    [TestMethod]
    [DataRow("小青", "小青.asfcm")]
    [DataRow("小青 2.0", "小青 2.0.asfcm")]
    [DataRow("A/B:C?", "A-B-C-.asfcm")]
    [DataRow("  ", "角色.asfcm")]
    [DataRow("", "角色.asfcm")]
    public void A_name_becomes_a_file_name(string name, string file) => Assert.AreEqual(file, Modeling.FileName(name));

    [TestMethod]
    public void Only_character_files_are_taken_from_the_command_line()
    {
        CollectionAssert.AreEqual(new[] { @"C:\我的 檔案\小青.asfcm", Path.GetFullPath("b.ASFCM") }, Program.Files([@"C:\我的 檔案\小青.asfcm", "--no-dashboard", "圖片.png", "b.ASFCM"]));
        Assert.IsEmpty(Program.Files(["--no-dashboard"]));
    }

    [TestMethod]
    public void The_app_does_not_stay_in_the_folder_a_file_was_opened_from()
    {
        var (before, folder) = (Environment.CurrentDirectory, Directory.CreateTempSubdirectory("desktop-").FullName);
        try
        {
            Environment.CurrentDirectory = folder;
            Program.Leave();
            Directory.Delete(folder); // 還留在裡面的話刪不掉
            Assert.IsTrue(File.Exists("assistant-speaker-for-c-desktop.dll")); // 找東西時先找到的是自己的資料夾
        }
        finally
        {
            Environment.CurrentDirectory = before;
        }
    }

    [TestMethod]
    public void Files_reach_the_running_app_unchanged()
    {
        var sent = Wire.Write<Request>(new Request.Import([@"C:\我的 檔案\小青.asfcm"]));
        CollectionAssert.AreEqual(new[] { @"C:\我的 檔案\小青.asfcm" }, ((Request.Import)Wire.Read<Request>(sent)).Files);
    }
}
