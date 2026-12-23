// 畫面元件裡，看不出來卻會壞掉的行為。
using System.Windows.Automation.Peers;
using System.Windows.Automation.Provider;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;

namespace AssistantArthurDesktop;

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

    private static ContextMenu? Find(DependencyObject? from)
    {
        if (from is null or ContextMenu) return from as ContextMenu;
        for (var index = 0; index < System.Windows.Media.VisualTreeHelper.GetChildrenCount(from); index++)
            if (Find(System.Windows.Media.VisualTreeHelper.GetChild(from, index)) is { } found) return found;
        return null;
    }
}
