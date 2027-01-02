#if DEBUG
// 開發時用：不用真的操作，就把每個畫面存成圖片檢查外觀。只有開發版有，視窗都開在螢幕外面。
//   assistant-speaker-for-c-desktop.exe --screenshots <資料夾> [風格…]
// 控制台的資料來自背景服務（ASSISTANT_SPEAKER_FOR_C_DASHBOARD_PORT 可以換成測試用的），人物旁邊的視窗用下面的假資料。
using System.Windows.Media.Imaging;

namespace AssistantSpeakerForCDesktop;

static class Screenshots
{
    private static string folder = "";

    public static int Take(string place)
    {
        folder = place;
        Directory.CreateDirectory(folder);
        var app = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };
        void Stop(Exception error)
        {
            File.AppendAllText(Path.Combine(folder, "errors.txt"), $"{error}\n\n");
            app.Shutdown(1);
        }
        app.DispatcherUnhandledException += (_, e) => { e.Handled = true; Stop(e.Exception); };
        app.Resources.MergedDictionaries.Add(Kit.Styles);
        Look.Reload();
        app.Dispatcher.BeginInvoke(async () =>
        {
            var wanted = Environment.GetCommandLineArgs().Skip(3).ToArray();
            try
            {
                foreach (var theme in Theme.All.Where(t => wanted.Length == 0 || wanted.Contains(t.Id)))
                {
                    Look.Try(theme);
                    await Pages(theme.Id);
                    await Beside(theme.Id);
                }
                app.Shutdown();
            }
            catch (Exception error) { Stop(error); }
        });
        return app.Run();
    }

    private static async Task Pages(string theme)
    {
        foreach (var page in Enum.GetValues<Page>())
        {
            Dashboard.Open(page);
            await Task.Delay(page == Page.Usage ? 2500 : 800);
            Save(Dashboard.Shown!.Whole, Dashboard.Shown.Background, $"{theme}-{page}");
            Save(Dashboard.Shown.Scrolled, Dashboard.Shown.Background, $"{theme}-{page}-all");
        }
        Skill skill = new("web-login", "", "", "自己寫的", "開發", 1, 1, 1);
        var sheets = new (string Name, Action Open)[]
        {
            ("categories", () => CategoryEditor.Open([new("自己寫的", [new("開發", ["web-login", "new-project"]), new("測試", ["code-check"])]), new("其他", [new("外面抓的", [])])], () => { })),
            ("new-category", () => NewCategory.Open(skill, ["自己寫的", "其他"], (_, _) => { })),
            ("voices", VoiceManager.Open), ("character", () => { if (Modeling.State?.Characters.FirstOrDefault() is { } one) CharacterEditor.Open(one); }),
            ("brought", () => Modeling.Pretend("已經匯入「小青 2」。「小青」已經有了，這個改叫「小青 2」。他原本配的聲音是「曉臻」，你的選單上沒有，先用你目前的。到「互動」頁的「管理聲音」加進來，就會換成它。",
                "一個名字很長很長很長很長很長很長很長的檔案.asfcm：這個檔案壞掉了，或不是語音助教匯出的模型，沒有匯入。")),
            ("ask", () => Dashboard.Ask("移除語音助教？", "人物、設定和紀錄都備份好了，重新安裝之後可以拿回來。", ("移除，資料留著", true, () => Task.CompletedTask), ("拿回設定", false, () => Task.CompletedTask))),
        };
        foreach (var (name, open) in sheets)
        {
            open();
            await Task.Delay(900);
            Save(Dashboard.Shown!.Whole, Dashboard.Shown.Background, $"{theme}-sheet-{name}");
            Dashboard.Dismiss();
        }
        async Task Shoot(Setup.Stage stage, string name = "", string said = "", string locked = "", Restorable? found = null)
        {
            var window = Setup.Pretend(stage, said, locked, found);
            await Task.Delay(160);
            Save((FrameworkElement)window.Content, window.Background, $"{theme}-setup-{stage}{name}");
            if (found is not { Changed.Length: > 0 }) return;
            foreach (var fold in Inside<Expander>(window).ToArray()) fold.IsExpanded = true; // 還原清單：全部打開，整份拍下來
            await Task.Delay(160);
            Save((FrameworkElement)Inside<ScrollViewer>(window).First(s => s.ScrollableHeight > 0).Content, window.Background, $"{theme}-setup-{stage}{name}-all");
        }
        var place = new PlaceState(true, "tester", "", "my-backup", true, new(false, "", "", "https://github.com/login/device"));
        var waiting = place with { Login = "", Job = place.Job with { Running = true } };
        foreach (var (name, state) in new[]
        {
            ("-new", place), ("-found", place with { Create = false, Place = new("tester", "my-backup") }), ("-out", place with { Login = "" }),
            ("-asking", waiting), ("-code", waiting with { Job = waiting.Job with { Code = "AB12-CD34" } }), ("-git", place with { Git = false, Login = "" }),
            ("-problem", place with { Problem = "tester/my-backup 是公開的，備份只能放私人的 repo。請到 GitHub 改成私人，或把它改名。" }),
        })
        {
            BackupPlace.Pretend(state);
            await Shoot(Setup.Stage.Place, name);
        }
        Restorable.Item Item(string name, string group, string place, bool newer = false, params string[] runs) => new(name, name, group, newer, [name], $"~/.claude/{place}", runs, group == "設定" ? ["-  \"model\": \"舊的\"", "+  \"model\": \"新的\""] : []);
        var nothing = new Restorable([], [], "~/.local/state/assistant-speaker-for-c", [], false, true);
        await Shoot(Setup.Stage.Choose, "-nothing", found: nothing);
        await Shoot(Setup.Stage.Choose, "-same", found: nothing with { Empty = false });
        await Shoot(Setup.Stage.Choose, "-redo", found: nothing with
        {
            Empty = false,
            New = [new("files:film", "film（2412 個檔案，2.1 GB）", "專案檔案", false, [], "~/Codebase/film", [], [])],
            Redo = [new("還沒下載的專案", "用 git clone 下載到放專案的資料夾，再回來這裡拿一次，專案自己的 CLAUDE.md、skill 和 hook 才放得回去。", ["site：https://github.com/tester/site.git"]), new("要重新連的 MCP", "在 Claude 裡重新加入並登入。", ["notes", "db（site）"])],
        });
        await Shoot(Setup.Stage.Choose, "-full", found: nothing with
        {
            New = [.. Enumerable.Range(1, 24).Select(n => Item($"skill-{n}", "skill", $"skills/skill-{n}")), Item("my-project", "記憶", "projects/C--Users-tester-Codebase-a-project-with-a-very-long-name/memory"), Item("全域 hook", "設定", "hooks")],
            Changed = [Item("全域 CLAUDE.md", "設定", "CLAUDE.md", true),
                Item("Claude Code 的全域設定", "設定", "settings.json", false, "python3 ~/.claude/hooks/guard.py", "python3 ~/.claude/hooks/check〔U+200B〕.py --folder \"C:/Users/tester/Documents/a folder with a long name\" --quiet"),
                Item("一個名字很長很長很長很長很長很長很長很長很長的-skill", "skill", "skills/一個名字很長很長很長很長很長很長很長很長很長的-skill", true)],
            Characters = ["金髮", "黑髮"], Settings = true, Empty = false,
            SettingsProblem = "這台的 ~/.claude/settings.json 第 3 行附近不是正確的 JSON。拿回來之後，Claude Code 的設定和「跟人物對話」可能不會生效，最好先改好這個檔案。",
            Computers = [new("a1", "這台（windows-2，2026-12-25 12:00 備份）"), new("windows", "另一台（windows，2026-12-24 12:00 備份）")], From = "windows",
        });
        await Shoot(Setup.Stage.Locked, "-missing", locked: "missing");
        await Shoot(Setup.Stage.Locked, "-signed-out", locked: "signed_out");
        await Shoot(Setup.Stage.Failed, said: "背景服務裝好了，但一直連不上。47331 這個埠被這台電腦上另一個帳號的語音助教用了，連不到你自己的背景服務。登出那個帳號，半分鐘內就會接上。 還是不行的話，重新開機再試一次。");
        await Shoot(Setup.Stage.Done, said: "拿回 2 個人物、設定和紀錄。 Claude Code 的也拿回來了：全域 CLAUDE.md，3 個 skill。");
        await Shoot(Setup.Stage.Features, said: "已經在你的 GitHub 建立私人的 tester/my-backup，之後每天中午自動備份。");
        foreach (var stage in new[] { Setup.Stage.Checking, Setup.Stage.Ask, Setup.Stage.Working, Setup.Stage.Connecting, Setup.Stage.Ready, Setup.Stage.Listing, Setup.Stage.Restoring }) await Shoot(stage);
        Setup.Close();
        Setup.Pretend(Setup.Stage.Ask, "");
        Setup.Close();
    }

    private static async Task Beside(string theme)
    {
        var used = DateTimeOffset.Now.ToUnixTimeMilliseconds() - 4_000_000;
        var project = Path.Combine(Store.Home, "Codebase", "my-project");
        var queue = new[]
        {
            new Queued(1, "s1", "把設定頁的深色模式也看一下") { State = Delivery.Delivered }, new Queued(2, "s1", "順便看一下 Android 13 的通知權限") { State = Delivery.Sending },
            new Queued(3, "s1", "改完跑一次測試"), new Queued(4, "s1", "最後打包") { Problem = "你在 Claude 按過停止，要先在那裡打一句話，這句才送得進去" },
            new Queued(5, "s1", "說明文件也要一起更新") { State = Delivery.Unsure },
            // 對話已經不在清單上，沒有地方送
            new Queued(6, "gone", "上次說的那個錯誤，修好之後幫我把原因和改了哪些檔案整理成一段話，我要貼給別人看"),
            new Queued(7, "gone", "再跑一次") { State = Delivery.Unsure, Problem = "這個對話封存過，這句先停著沒有送" },
        };
        App.Pretend(new() { Connected = true, Visible = true, Queue = queue, Sessions = [new("s1", "重做設定頁", project, "my-project", "busy")] },
        [
            new("s1", "重做設定頁的外觀", project, true, used, true), new("s2", "修正深色模式的對比，順便把用不到的樣式清掉，標題很長會怎麼樣", project, false, used - 90_000_000, false),
            new("s3", "", "", false, used - 200_000_000, false),
        ]);
        Talk.Prepare();
        var bubble = new Bubble(0);
        async Task Shoot(string name, Place? place, AskItem? ask = null, string note = "", string text = "")
        {
            (Talk.Ask, Talk.Open, Talk.Text) = (ask, place is not null, text);
            if (place is not null) Talk.Where = place;
            Talk.Note = note;
            bubble.Appear(true, false);
            Ui.Refresh();
            await Task.Delay(300);
            Save((FrameworkElement)bubble.Content, Tone.Brush(0x8FA3B0), $"{theme}-bubble-{name}");
        }
        await Shoot("categories", new Place.Categories());
        await Shoot("list", new Place.Inside(project));
        await Shoot("compose", new Place.Existing("s1", project), note: "新對話開始了，回覆會用說的。", text: "打到一半的字，\n有兩行");
        await Shoot("new", new Place.Fresh(project, project));
        await Shoot("question", null, new(1, "question", "AskUserQuestion", "", [new("要先做哪一個平台？", "平台", [new("Windows", "這台就能測"), new("Mac", "要換一台電腦")], false), new("哪些頁面要一起改？", "頁面", [new("總覽"), new("設定")], true)], "重做設定頁", "my-project"));
        await Shoot("permission", null, new(2, "permission", "PowerShell", "git push origin main", [], "重做設定頁", "my-project", "推送到遠端"));
        var much = string.Join("\n", Enumerable.Range(1, 70).Select(n => $"Remove-Item \"C:\\Users\\tester\\Documents\\第 {n} 個檔案.txt\""));
        foreach (var (name, note) in new[] { ("long", ""), ("long-note", "把舊的檔案清掉，這些都已經搬到別的地方了，確認過數量和大小都一樣。這段說明很長，放不下的部分用滑鼠移上去看，最多只顯示三行，這樣小螢幕上的按鈕才不會跑到螢幕外面。") })
        {
            var ask = new AskItem(name.Length, "permission", "PowerShell", much, [], "重做設定頁", "my-project", note);
            await Shoot($"permission-{name}", null, ask);
            await Task.Delay(900); // 剛跳出來的那一下本來就不能按，過了再拍
            await Shoot($"permission-{name}", null, ask);
            Inside<ScrollViewer>((DependencyObject)bubble.Content).First(s => s.ScrollableHeight > 0).ScrollToBottom();
            await Shoot($"permission-{name}-end", null, ask);
        }
        await Shoot("plan-and-chat", new Place.Existing("s2", project), new(3, "plan", "ExitPlanMode", "1. 先把設定頁拆成三個檔案\n2. 換成新的元件\n3. 跑測試", [], "重做設定頁", "my-project"));
        App.Pretend(new() { Visible = true }, []);
        await Shoot("connect", new Place.Categories());
        bubble.Close();

        App.Pretend(new() { Connected = true, Visible = true, Queue = queue }, []);
        var corner = new Corner(0) { Width = 250 };
        corner.Show();
        var caption = new Caption(0);
        caption.Show();
        caption.Say("這是一段很長的字幕，說到哪裡就捲到哪裡，兩邊會慢慢淡掉，看起來像從邊緣滑進來。", 6);
        await Task.Delay(2600);
        Save((FrameworkElement)corner.Content, Tone.Brush(0x8FA3B0), $"{theme}-corner");
        Save((FrameworkElement)caption.Content, Tone.Brush(0x8FA3B0), $"{theme}-caption");
        caption.Say("短的字幕放中間。", 2);
        await Task.Delay(400);
        Save((FrameworkElement)caption.Content, Tone.Brush(0x8FA3B0), $"{theme}-caption-short");
        corner.Close();
        caption.Close();
    }

    private static IEnumerable<T> Inside<T>(DependencyObject from) where T : DependencyObject =>
        Enumerable.Range(0, VisualTreeHelper.GetChildrenCount(from)).Select(index => VisualTreeHelper.GetChild(from, index)).SelectMany(child => Inside<T>(child).Prepend(child).OfType<T>());

    private static void Save(FrameworkElement? content, Brush back, string name)
    {
        if (content is null) return;
        content.UpdateLayout();
        // 連邊界一起畫，陰影才不會被切掉
        var (edge, size) = (content.Margin, new Size(content.ActualWidth, content.ActualHeight));
        var (wide, high) = (size.Width + edge.Left + edge.Right, size.Height + edge.Top + edge.Bottom);
        var picture = new DrawingVisual();
        using (var draw = picture.RenderOpen())
        {
            draw.DrawRectangle(back, null, new(0, 0, wide, high));
            draw.DrawRectangle(new VisualBrush(content) { Stretch = Stretch.None, AlignmentX = AlignmentX.Left, AlignmentY = AlignmentY.Top, ViewboxUnits = BrushMappingMode.Absolute, Viewbox = new(-edge.Left, -edge.Top, wide, high) }, null, new(0, 0, wide, high));
        }
        var image = new RenderTargetBitmap((int)Math.Ceiling(wide), (int)Math.Ceiling(high), 96, 96, PixelFormats.Pbgra32);
        image.Render(picture);
        using var file = File.Create(Path.Combine(folder, $"{name}.png"));
        new PngBitmapEncoder { Frames = { BitmapFrame.Create(image) } }.Save(file);
    }

    /// <summary>截圖時視窗開在螢幕外面，不擋到正在用電腦的人。</summary>
    public static bool Hidden(Window window)
    {
        if (folder.Length == 0) return false;
        (window.WindowStartupLocation, window.Left, window.Top, window.ShowActivated, window.ShowInTaskbar) = (WindowStartupLocation.Manual, -9000, -9000, false, false);
        return true;
    }
}
#endif
