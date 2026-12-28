// 畫面元件裡，看不出來卻會壞掉的行為。
using System.Windows.Automation.Peers;
using System.Windows.Automation.Provider;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Threading;

namespace AssistantSpeakerForCDesktop;

[TestClass]
public class KitTests
{
    [STATestMethod]
    public void A_switch_works_without_a_click_and_ends_up_showing_the_truth()
    {
        var (real, asked) = (false, new List<bool>());
        var ready = new TaskCompletionSource();
        var box = Kit.Toggle(new TextBlock { Text = "朗讀" }, () => real, on =>
        {
            asked.Add(on);
            return ready.Task;
        });
        Assert.IsEmpty(asked); // 一開始顯示目前的狀態，不算有人切換
        ((IToggleProvider)new CheckBoxAutomationPeer(box)).Toggle(); // 螢幕報讀程式就是這樣切換的
        CollectionAssert.AreEqual(new[] { true }, asked);
        Assert.IsTrue(box.IsChecked);
        ready.SetResult(); // 做完了，但其實沒成功
        Assert.IsFalse(box.IsChecked);
        CollectionAssert.AreEqual(new[] { true }, asked); // 彈回去也不算有人切換
    }

    [STATestMethod]
    public void A_menu_names_its_groups_marks_the_current_choice_and_does_what_was_picked()
    {
        var picked = "";
        var button = Kit.Menu(Kit.Tag("New"), "Plain", () => [new("自己寫的"), new("開發", () => picked = "開發"), new("New", () => picked = "New", true)]);
        var window = new Window { Content = button, Left = -4000, ShowActivated = false, ShowInTaskbar = false };
        window.Show();
        try
        {
            ((IInvokeProvider)new ButtonAutomationPeer(button)).Invoke();
            window.Dispatcher.Invoke(() => { }, System.Windows.Threading.DispatcherPriority.ApplicationIdle);
            var menu = PresentationSource.CurrentSources.OfType<HwndSource>().Select(source => Find(source.RootVisual)).First(found => found is not null)!;
            var rows = menu.Items.OfType<MenuItem>().ToArray();
            CollectionAssert.AreEqual(new[] { false, true, true }, rows.Select(row => row.IsEnabled).ToArray()); // 分組的名稱不能按
            CollectionAssert.AreEqual(new[] { false, false, true }, rows.Select(row => row.IsChecked).ToArray());
            rows[1].RaiseEvent(new RoutedEventArgs(MenuItem.ClickEvent));
            Assert.AreEqual("開發", picked);
            menu.IsOpen = false;
        }
        finally
        {
            window.Close();
        }
    }

    [STATestMethod]
    public void A_ticked_menu_row_does_the_same_thing_for_a_click_and_for_a_screen_reader()
    {
        var asked = new List<bool>();
        var row = new MenuItemAutomationPeer(Tray.Check("永遠在最上面", true, asked.Add));
        Assert.IsEmpty(asked); // 一開始打的勾不算有人切換
        ((IToggleProvider)row).Toggle(); // 螢幕報讀程式的切換不算點擊
        CollectionAssert.AreEqual(new[] { false }, asked);
        ((IToggleProvider)row).Toggle(); // 選單還開著，再切換一次要能切回來
        CollectionAssert.AreEqual(new[] { false, true }, asked);
        ((IInvokeProvider)row).Invoke(); // 跟點一下一樣
        CollectionAssert.AreEqual(new[] { false, true, false }, asked);
    }

    [STATestMethod]
    [DataRow("Bash")]
    [DataRow("mcp__3f9a1c52-7b0e-4d8f-a6c1-90e2b4d7f815__trash_file")] // 代號開頭的，重點在最後面
    [DataRow("mcp__a-connector-with-a-very-long-name-that-goes-on-and-on-until-it-reaches-the-limit__delete_everything_in_the_shared_folder_1234567")]
    public void A_permission_question_names_the_whole_tool_and_keeps_its_buttons_in_reach(string tool)
    {
        const double wide = 300, tall = 520; // 對話框裡面的寬度；小螢幕也放得下的高度
        var view = (FrameworkElement)AskView.Build(new(1, "permission", tool, string.Join('\n', Enumerable.Repeat("一行指令", 60)), [], "一個標題", "my-project", string.Join('\n', Enumerable.Repeat("一行說明", 60))));
        var window = new Window { Content = new Border { Child = view, Width = wide }, Left = -4000, SizeToContent = SizeToContent.WidthAndHeight, ShowActivated = false, ShowInTaskbar = false };
        window.Show();
        try
        {
            var title = All<TextBlock>(view).Single(t => t.Text.Contains(tool));
            var line = Kit.Head(title.Text);
            line.Measure(new(double.PositiveInfinity, double.PositiveInfinity)); // 整個名稱排成一行要多寬
            Assert.IsGreaterThanOrEqualTo(line.DesiredSize.Width, title.ActualWidth * Math.Round(title.ActualHeight / line.DesiredSize.Height));
            foreach (var button in All<Button>(view))
            {
                var place = button.TransformToAncestor(view).TransformBounds(new(button.RenderSize));
                Assert.IsTrue(place.Left >= 0 && place.Right <= wide && place.Bottom <= Math.Min(view.ActualHeight, tall), $"{button.Content} 在 {place}");
            }
            Assert.IsGreaterThanOrEqualTo(3, All<Button>(view).Count()); // 收起來、拒絕、允許
        }
        finally
        {
            window.Close();
        }
    }

    [STATestMethod]
    [DataRow(3, true)]
    [DataRow(60, false)] // 放不下的要捲到最底
    public void What_does_not_fit_counts_as_seen_only_after_scrolling_to_the_end(int lines, bool fits)
    {
        var whole = new AskView.Whole(Kit.Copyable(string.Join('\n', Enumerable.Repeat("一行指令", lines)), 12.5, true), 260);
        var window = new Window { Content = new Border { Child = whole.View, Width = 300 }, Left = -4000, SizeToContent = SizeToContent.WidthAndHeight, ShowActivated = false, ShowInTaskbar = false };
        void Settle() => window.Dispatcher.Invoke(() => { }, System.Windows.Threading.DispatcherPriority.ApplicationIdle);
        window.Show();
        try
        {
            Settle();
            Assert.AreEqual(fits, whole.Seen);
            var scroll = All<ScrollViewer>(whole.View).First();
            scroll.ScrollToVerticalOffset(scroll.ScrollableHeight / 2);
            Settle();
            Assert.AreEqual(fits, whole.Seen);
            scroll.ScrollToBottom();
            Settle();
            Assert.IsTrue(whole.Seen);
            scroll.ScrollToTop(); // 看過就算，再往回捲也一樣
            Settle();
            Assert.IsTrue(whole.Seen);
        }
        finally
        {
            window.Close();
        }
    }

    /// <summary>整個詢問一起試：放不下的，用滾輪捲到最底才能按「允許」；「拒絕」隨時可以按。</summary>
    [STATestMethod]
    [DataRow(3, "", "permission", true)]
    [DataRow(70, "", "permission", false)]
    [DataRow(70, "看一下", "permission", false)]
    [DataRow(70, "", "plan", false)]
    public void A_long_request_can_be_allowed_only_after_reaching_the_end(int lines, string note, string kind, bool fits)
    {
        SynchronizationContext.SetSynchronizationContext(new DispatcherSynchronizationContext());
        var view = AskView.Build(new(1, kind, "Bash", string.Join('\n', Enumerable.Repeat("一行指令", lines)), [], "", "", note));
        var window = new Window { Content = new Border { Child = view, Width = 300 }, Left = -4000, SizeToContent = SizeToContent.WidthAndHeight, ShowActivated = false, ShowInTaskbar = false };
        void Pass(int milliseconds)
        {
            var frame = new DispatcherFrame();
            _ = Task.Delay(milliseconds).ContinueWith(_ => frame.Continue = false, TaskScheduler.FromCurrentSynchronizationContext());
            Dispatcher.PushFrame(frame);
        }
        bool Can(string label)
        {
            var button = All<Button>(view).Single(b => b.Content as string == label);
            button.RaiseEvent(new RoutedEventArgs(FrameworkElement.LoadedEvent)); // 測試裡沒有主迴圈，畫面要自己叫它更新
            return button.IsEnabled;
        }
        var allow = kind == "plan" ? "同意這個計畫" : "允許這一次";
        window.Show();
        try
        {
            Assert.IsFalse(Can(allow) || Can("拒絕")); // 剛跳出來
            Pass(900);
            Assert.AreEqual((fits, true), (Can(allow), Can("拒絕")));
            var (text, scroll) = (All<TextBox>(view).First(), All<ScrollViewer>(view).First());
            void Wheel()
            {
                text.RaiseEvent(new MouseWheelEventArgs(Mouse.PrimaryDevice, Environment.TickCount, -Mouse.MouseWheelDeltaForOneLine) { RoutedEvent = Mouse.MouseWheelEvent });
                Pass(1);
            }
            for (var round = 0; scroll.VerticalOffset < scroll.ScrollableHeight; round++)
            {
                Assert.IsFalse(Can(allow), $"捲到 {scroll.VerticalOffset}／{scroll.ScrollableHeight} 就能按了");
                Assert.IsLessThan(200, round, "滾輪捲不到底");
                Wheel();
            }
            Assert.IsTrue(Can(allow));
        }
        finally
        {
            window.Close();
        }
    }

    [STATestMethod]
    public void What_a_command_does_is_never_mixed_up_with_what_it_says_it_does()
    {
        const string command = "ls\n\n說明：只是列出來";
        var view = (FrameworkElement)AskView.Build(new(1, "permission", "Bash", command, [], "", "", "看一下"));
        view.Measure(new(300, double.PositiveInfinity));
        view.Arrange(new(view.DesiredSize));
        Assert.AreEqual(command, All<TextBox>(view).First().Text); // 會執行的自己一格
        Assert.HasCount(1, All<TextBlock>(view).Where(t => t.Text == "說明：看一下"));
    }

    [TestMethod]
    public void Only_web_pages_claude_and_the_licenses_are_opened()
    {
        foreach (var address in new[] { "https://github.com/login/device", "claude://claude.ai/epitaxy/1", Ui.Licenses, Store.Replaced }) Assert.IsTrue(Ui.CanOpen(address), address);
        foreach (var address in new[] { "", "github.com", "http://example.com", "ms-settings:", "file:///C:/x.exe", @"C:\x.exe", @"\\server\x.exe", "licenses.txt", Ui.Licenses + ".exe", Store.Folder, Path.Combine(Store.Replaced, "x.exe") })
            Assert.IsFalse(Ui.CanOpen(address), address);
    }

    [STATestMethod]
    public void Only_a_missing_claude_comes_with_a_link_to_download_it()
    {
        Assert.IsTrue(Ui.CanOpen(Setup.Download) && Ui.CanOpen(Setup.Guide));
        Assert.IsInstanceOfType<Button>(ChatView.Download(Claude.NotOpened + "\n那句話留在選分類的那一頁。"));
        Assert.IsNull(ChatView.Download("這句話太長，放不進 Claude 的輸入框。"));
    }

    [STATestMethod]
    public void The_replaced_files_are_offered_only_when_there_are_some()
    {
        var folder = Directory.CreateTempSubdirectory().FullName;
        Assert.HasCount(1, All<Button>(SettingsPage.Replaced(folder)!));
        Directory.Delete(folder);
        Assert.IsNull(SettingsPage.Replaced(folder));
    }

    [TestMethod]
    public void An_address_that_is_not_opened_says_so()
    {
        Ui.Browse(Path.Combine(AppContext.BaseDirectory, "沒有這個檔案.exe"));
        Assert.AreEqual("這個網址不對，沒有打開。", Service.Toast);
    }

    private static IEnumerable<T> All<T>(DependencyObject from) where T : DependencyObject =>
        Enumerable.Range(0, System.Windows.Media.VisualTreeHelper.GetChildrenCount(from)).Select(index => System.Windows.Media.VisualTreeHelper.GetChild(from, index))
            .SelectMany(child => All<T>(child).Prepend(child).OfType<T>()).Distinct();

    private static ContextMenu? Find(DependencyObject? from)
    {
        if (from is null or ContextMenu) return from as ContextMenu;
        for (var index = 0; index < System.Windows.Media.VisualTreeHelper.GetChildrenCount(from); index++)
            if (Find(System.Windows.Media.VisualTreeHelper.GetChild(from, index)) is { } found) return found;
        return null;
    }
}
