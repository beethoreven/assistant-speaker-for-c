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
    [DataRow("壞掉的檔案", "第 1 行格式不對")]
    [DataRow("{\n  \"name\": \"小青\",\n  \"front_only\": \"不要\"\n}", "第 3 行內容不對")]
    [DataRow("{\"name\": null}", "第 1 行內容不對")]
    [DataRow("null", "第 1 行內容不對")]
    [DataRow("{\"limits\": {\"ParamMouthForm\": null}}", "內容不對")] // 表格裡面的 null，Mac 版說得出在哪一行，這裡說不出來
    [DataRow("{\"replace\": {\"微笑\": null}}", "內容不對")]
    [DataRow("{\"expressions\": {\"認可\": null}}", "內容不對")]
    public void A_profile_it_cannot_read_is_told_once_without_what_was_written(string text, string reason)
    {
        foreach (var id in new[] { "a", "b" }) Put($"state/avatars/{id}/character.p2lrt", "x");
        List<Avatar> List() => Store.List(Path.Combine(state, "avatars"));
        var before = List();
        Assert.IsEmpty(Store.Problems(before, [])); // 本來就可以沒有這個檔案
        var file = Put("state/avatars/b/profile.json", text);
        var broken = List();
        CollectionAssert.AreEqual(new[] { $"角色 b 的個性檔讀不懂，先用預設的個性：{reason}" }, Store.Problems(broken, before).ToArray());
        Assert.AreEqual(("b", true), (broken[1].Name, broken[1].Profile.FrontOnly));
        Assert.IsEmpty(Store.Problems(List(), broken)); // 同一個壞檔，再讀一次不用再說
        File.WriteAllText(file, """{"name": "小紅"}""");
        Assert.IsEmpty(Store.Problems(List(), broken));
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

        Listed("6", new() { ["cliSessionId"] = "one", ["cwd"] = a, ["isArchived"] = true }); // 同一個對話還有一份沒封存
        var (all, archived) = Conversations.Read(home, state, [list]);
        CollectionAssert.AreEqual(new[] { "three" }, archived.ToArray());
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
        CollectionAssert.AreEqual(new[] { ("a", 3L), ("b", 2L) }, Conversations.Read(home, state, []).All.Select(c => (c.Id, c.Used)).ToArray());
    }

    /// <summary>src/library.rs 有同一組。</summary>
    [TestMethod]
    public void What_would_be_read_as_an_option_is_not_a_conversation()
    {
        foreach (var id in new[] { "3f9a1c52-7b0e-4d8f-a6c1-90e2b4d7f815", "one", "a_1" }) Assert.IsTrue(Conversations.Proper(id), id);
        foreach (var id in new[] { null, "", "-", "--model", "-p", "a b", "a\n", "a=b", "a/b", "一", new string('a', 65) }) Assert.IsFalse(Conversations.Proper(id), id);
        Put("list/account/organisation/local_1.json", """{"cliSessionId": "--model", "title": "桌面版的"}""");
        Put("state/desktop-chats.json", """[{"id": "--model", "title": "a", "folder": "/a", "used": 1}, null, {"id": "own", "title": "b", "folder": "/a", "used": 2}]""");
        CollectionAssert.AreEqual(new[] { "own" }, Conversations.Read(home, state, [list]).All.Select(c => c.Id).ToArray());
        Held held = new(() => 0);
        held.Restore(["--model", "own"]);
        CollectionAssert.AreEqual(new[] { "own" }, held.Ids);
        Assert.ThrowsExactly<ServiceError>(() => Claude.Number("--model")); // 放進指令之前再看一次
    }

    [TestMethod]
    public void A_conversation_held_in_the_background_is_still_let_go_after_a_restart()
    {
        double time = 0;
        List<(string, bool)> running = [("a", false), ("b", false), ("b", true), ("c", true)];
        Held before = new(() => time);
        foreach (var id in new[] { "a", "b", "c", "d" }) before.Add(id);
        Store.SaveHeld(before.Ids, state);

        time = 5000;
        Held after = new(() => time);
        after.Restore(Store.Held(state));
        CollectionAssert.AreEqual(new[] { "a", "b", "c", "d" }, after.Ids); // 先全部放回，整理的時候才拿掉，檔案才會跟著更新
        CollectionAssert.AreEqual(new[] { "b" }, after.Done(running, _ => false)); // 使用者已經在 Claude 裡打開
        CollectionAssert.AreEqual(new[] { "a" }, after.Ids); // c 只剩桌面版開著，d 已經結束：都不是這個 App 的，不留在名單上
        time = 5600;
        Assert.IsEmpty(after.Done(running, _ => false)); // 從重開那一刻重新算
        time = 5601;
        CollectionAssert.AreEqual(new[] { "a" }, after.Done(running, _ => false));
        Assert.IsEmpty(after.Ids);

        Assert.IsEmpty(Store.Held(Path.Combine(home, "沒有")));
        Put("state/desktop-held.json", "{");
        Assert.IsEmpty(Store.Held(state));
    }

    /// <summary>src/store.rs 有同一組。</summary>
    [TestMethod]
    public void A_character_the_app_did_not_survive_loading_waits_to_be_picked()
    {
        Loading Open() => new(Store.Loading(state)); // 重新打開 App
        void Save(Loading loading) => Store.SaveLoading(loading.Id, state);
        Assert.IsNull(Open().Stuck);
        var loading = Open();
        loading.Begin("a");
        Save(loading); // 載入到一半，App 就不見了
        Assert.AreEqual("a", Open().Stuck);
        Assert.AreEqual("a", Open().Stuck); // 還沒有人選它，再打開也一樣先不載入

        loading = Open();
        loading.Begin("a"); // 使用者自己選了它，再試一次
        Assert.IsNull(loading.Stuck);
        Save(loading);
        Assert.AreEqual("a", Open().Stuck); // 又失敗了
        loading.Done("a"); // 這次有載入好，或正常地說載入不了
        Save(loading);
        Assert.IsNull(Open().Stuck);

        loading.Begin("a");
        loading.Begin("b");
        loading.Done("a"); // 前一個做完，後一個還在載入
        Save(loading);
        Assert.AreEqual("b", Open().Stuck);
        loading.End(); // 載入到一半，使用者自己結束的，不算出錯
        Save(loading);
        Assert.IsNull(Open().Stuck);

        Store.SaveLoading("a", state);
        loading = Open();
        loading.End(); // 上次留下的，這次沒有人選它就結束了
        Save(loading);
        Assert.AreEqual("a", Open().Stuck);
        Assert.AreEqual("上次載入「小青」的時候，App 沒有正常結束，這次先不載入。要再試一次，就自己選它。", Loading.Told("小青"));
        Put("state/desktop-loading.json", "{");
        Assert.IsNull(Open().Stuck);
    }

    [TestMethod]
    public void Work_in_progress_is_not_let_go_and_neither_is_what_only_claude_has_open()
    {
        double time = 0;
        Held held = new(() => time);
        held.Add("a");
        held.Done([("a", false)], _ => false);
        time = 700;
        Assert.IsEmpty(held.Done([("a", false)], _ => true));
        time = 1300;
        Assert.IsEmpty(held.Done([("a", false)], _ => false)); // 做完了才開始算
        time = 1901;
        Assert.IsEmpty(held.Done([("a", true)], _ => false)); // 背景那一個自己結束了，剩下的是使用者開的
        Assert.IsFalse(held.Has("a"));
        foreach (var id in new[] { "a", "b" }) held.Add(id);
        Assert.IsTrue(held.Remove("a", [("a", false), ("a", true)])); // 在 Claude 裡打開之前先放手
        Assert.IsFalse(held.Remove("b", [("b", true)]));
        Assert.IsEmpty(held.Ids);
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
