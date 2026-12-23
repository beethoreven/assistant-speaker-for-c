// 角色存成的檔案：檔名，和點兩下時交給 App 的路徑。
namespace AssistantArthurDesktop;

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
    public void Files_reach_the_running_app_unchanged()
    {
        var sent = Wire.Write<Request>(new Request.Import([@"C:\我的 檔案\小青.asfcm"]));
        CollectionAssert.AreEqual(new[] { @"C:\我的 檔案\小青.asfcm" }, ((Request.Import)Wire.Read<Request>(sent)).Files);
    }
}
