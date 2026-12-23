// 狀態資料夾、對話清單和對話標題，跟 src/store.rs、src/library.rs、src/link.rs 的測試一一對應。
using System.Text.Json.Nodes;

namespace AssistantArthurDesktop;

[TestClass]
public class StoreTests
{
    private string home = "", state = "", list = "", live = "";

    [TestInitialize]
    public void Begin()
    {
        home = Directory.CreateTempSubdirectory("aad-").FullName;
        (state, list, live) = (Path.Combine(home, "state"), Path.Combine(home, "list"), Path.Combine(home, ".claude", "sessions"));
        foreach (var folder in new[] { state, Path.Combine(list, "account", "organisation"), live, Path.Combine(home, "code", "a") }) Directory.CreateDirectory(folder);
    }

    [TestCleanup]
    public void End() => Directory.Delete(home, true);

    private string Put(string place, string text)
    {
        var file = Path.Combine(home, place);
        Directory.CreateDirectory(Path.GetDirectoryName(file)!);
        File.WriteAllText(file, text);
        return file;
    }

    [TestMethod]
    public void Lists_only_folders_that_hold_a_model()
    {
        Directory.CreateDirectory(Path.Combine(state, "avatars", "empty"));
        foreach (var id in new[] { "b", "a", ".trash" }) Put($"state/avatars/{id}/character.p2lrt", "x");
        Put("state/avatars/a/profile.json", """{"name": "金髮", "front_only": false}""");
        Put("state/avatars/b/profile.json", "壞掉的檔案");
        var all = Store.List(Path.Combine(state, "avatars"));
        CollectionAssert.AreEqual(new[] { "金髮", "b" }, all.Select(a => a.Name).ToArray());
        Assert.IsFalse(all[0].Profile.FrontOnly);
        Assert.IsEmpty(Store.List(Path.Combine(state, "沒有")));
    }

    [TestMethod]
    public void Settings_survive_a_restart_and_a_broken_file()
    {
        Assert.AreEqual(new Preferences(), Store.Preferences(state));
        Store.Save(new() { Avatar = "a", OnTop = false, Position = [12, 34] }, state);
        var again = Store.Preferences(state);
        Assert.AreEqual(("a", false, true), (again.Avatar, again.OnTop, again.Visible));
        CollectionAssert.AreEqual(new double[] { 12, 34 }, again.Position);
        Assert.Contains("\"on_top\": false", File.ReadAllText(Path.Combine(state, "desktop.json"))); // 跟 Mac 版同一種寫法，備份才讀得懂
        Put("state/desktop.json", "{");
        Assert.AreEqual(new Preferences(), Store.Preferences(state));
    }

    [TestMethod]
    public void A_figure_partly_off_the_screen_stays_where_it_was_put()
    {
        var home = Figure.Placement(new()); // 主螢幕的右下角
        var (left, bottom) = (-home.Width / 2 + 5, home.Height / 2 + 5); // 左上角，只露出四分之一多一點
        var put = Figure.Placement(new() { Position = [left, bottom] });
        Assert.AreEqual((left, bottom), (put.Left, put.Bottom));
        Assert.AreEqual(home, Figure.Placement(new() { Position = [-90_000, 90_000] })); // 螢幕拔掉了
    }

    [TestMethod]
    public void Writing_waits_for_someone_who_is_still_reading()
    {
        var file = Put("state/desktop.json", "{}");
        var reading = new FileStream(file, FileMode.Open, FileAccess.Read, FileShare.Read);
        var writing = Task.Run(() => Store.Save(new() { Avatar = "a" }, state));
        Thread.Sleep(80);
        reading.Dispose();
        writing.Wait();
        Assert.AreEqual("a", Store.Preferences(state).Avatar);
    }

    [TestMethod]
    public void Lists_what_the_sidebar_shows()
    {
        var a = Path.Combine(home, "code", "a");
        void Listed(string name, JsonObject data) => Put($"list/account/organisation/local_{name}.json", data.ToJsonString());
        Listed("1", new() { ["sessionId"] = "local_1", ["cliSessionId"] = "one", ["title"] = "舊的", ["cwd"] = a, ["originCwd"] = a.Replace('\\', '/'), ["lastActivityAt"] = 1, ["permissionMode"] = "auto", ["model"] = "claude-x", ["isStarred"] = true });
        Listed("2", new() { ["cliSessionId"] = "two", ["title"] = "臨時的", ["cwd"] = @"C:\x\scratch-workspaces\y", ["lastActivityAt"] = 3, ["permissionMode"] = "bypassPermissions" });
        Listed("3", new() { ["cliSessionId"] = "three", ["title"] = "封存的", ["cwd"] = a, ["isArchived"] = true });
        Listed("4", new() { ["title"] = "還沒開始的", ["cwd"] = a });
        Put("list/account/organisation/local_5.json", "壞掉");
        Conversations.Remember(state, new("own", "App 開的", a, 2));
        Put(".claude/sessions/1.json", $$"""{"pid": {{Environment.ProcessId}}, "sessionId": "one", "entrypoint": "claude-desktop"}""");
        Put(".claude/sessions/2.json", """{"pid": 99999999, "sessionId": "two"}"""); // 已經不在的程式
        Put(".claude/sessions/3.json", $$"""{"pid": {{Environment.ProcessId}}, "procStart": "123", "sessionId": "own"}"""); // 編號被別的程式拿去用了

        var all = Conversations.Read(home, state, [list]);
        CollectionAssert.AreEqual(new[] { "two", "own", "one" }, all.Select(c => c.Id).ToArray());
        Assert.AreEqual(("", false, 0), (all[0].Folder, all[0].Live, all[0].Options.Length));
        Assert.IsFalse(all[1].Live);
        Assert.AreEqual((Conversations.Tidy(a), true, true, "local_1"), (all[2].Folder, all[2].Live, all[2].Starred, all[2].Desktop));
        CollectionAssert.AreEqual(new[] { "--permission-mode", "auto", "--model", "claude-x" }, all[2].Options);
        CollectionAssert.AreEqual(new[] { ("one", true) }, Conversations.Running(home));
    }

    [TestMethod]
    public void Remembering_again_moves_it_to_the_front()
    {
        foreach (var (id, used) in new[] { ("a", 1), ("b", 2), ("a", 3) }) Conversations.Remember(state, new(id, id, home, used));
        CollectionAssert.AreEqual(new[] { ("a", 3L), ("b", 2L) }, Conversations.Read(home, state, []).Select(c => (c.Id, c.Used)).ToArray());
    }

    [TestMethod]
    public void New_conversations_open_only_in_folders_claude_already_trusts()
    {
        var a = Path.Combine(home, "code", "a").Replace('\\', '/');
        Put(".claude.json", new JsonObject { ["projects"] = new JsonObject {
            [a] = new JsonObject { ["hasTrustDialogAccepted"] = true }, [home] = new JsonObject { ["hasTrustDialogAccepted"] = false }, ["Z:/不在了"] = new JsonObject { ["hasTrustDialogAccepted"] = true } } }.ToJsonString());
        CollectionAssert.AreEqual(new[] { Conversations.Tidy(a) }, Conversations.Trusted(home).ToArray());
        Assert.AreEqual(@"C:\Code\a", Conversations.Tidy("c:/Code/a/"));
    }

    [TestMethod]
    public void A_renamed_conversation_shows_its_new_name()
    {
        var file = Put("t.jsonl", "{\"type\":\"ai-title\",\"aiTitle\":\"舊的\"}\n{\"type\":\"user\",\"text\":\"custom-title\"}\n{\"type\":\"ai-title\",\"aiTitle\":\"新的\"}\n");
        Assert.AreEqual("新的", Link.Title(file));
        Put("t.jsonl", "{\"type\":\"custom-title\",\"customTitle\":\"自己取的\"}\n{\"type\":\"ai-title\",\"aiTitle\":\"新的\"}\n");
        Assert.AreEqual("自己取的", Link.Title(file));
        File.Delete(file);
        Assert.AreEqual("", Link.Title(file));
        Assert.AreEqual("", Link.Title(""));
    }
}
