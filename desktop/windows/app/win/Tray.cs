// 右下角通知區的圖示和選單。對應 src/mac/mod.rs 的 fill_menu。
using System.Runtime.InteropServices;
using System.Windows.Controls.Primitives;
using System.Windows.Interop;
using Forms = System.Windows.Forms;

namespace AssistantSpeakerForCDesktop;

sealed class Tray : IDisposable
{
    private readonly Forms.NotifyIcon icon;
    private ContextMenu? menu;

    public Tray()
    {
        using var stream = Application.GetResourceStream(new Uri("pack://application:,,,/assistant-speaker-for-c-desktop;component/icon.ico")).Stream;
        icon = new() { Icon = new System.Drawing.Icon(stream, Forms.SystemInformation.SmallIconSize), Text = "語音助教", Visible = true };
        icon.MouseUp += (_, e) =>
        {
            if (e.Button == Forms.MouseButtons.Left) Dashboard.Open();
            else if (e.Button == Forms.MouseButtons.Right) Menu();
        };
    }

    /// <summary>每次打開才照目前的狀態重建，不用到處同步勾選。</summary>
    public void Menu()
    {
        if (menu is not null) menu.IsOpen = false;
        menu = new() { Style = (Style)Kit.Styles["Menu"], Placement = PlacementMode.MousePoint };
        void Add(string name, Action? act)
        {
            var item = new MenuItem { Header = name, Style = (Style)Kit.Styles["MenuRow"], IsEnabled = act is not null };
            item.Click += (_, _) => act?.Invoke();
            menu.Items.Add(item);
        }
        void Line() => menu.Items.Add(new Separator { Style = (Style)Kit.Styles["MenuLine"] });

        var state = App.State;
        if (state.Error is { } error)
        {
            Add(error, null);
            Line();
        }
        menu.Items.Add(Check("永遠在最上面", state.OnTop, App.SetOnTop));
        menu.Items.Add(Check("顯示人物", state.Visible, App.SetVisible));
        Line();
        if (state.Avatars.Length == 0) Add("還沒有角色", null);
        foreach (var avatar in state.Avatars)
            menu.Items.Add(Check(avatar.Name, avatar.Id == state.Avatar, _ =>
            {
                menu.IsOpen = false; // 只能選一個：開著的話，勾會停在兩個角色上，或一個都沒有
                App.SetAvatar(avatar.Id);
            }));
        Line();
        Add("打開控制台", () => Dashboard.Open());
        menu.Items.Add(Check("登入時自動打開", state.Login, App.SetLogin));
        Line();
        Add("結束", App.Quit);
        menu.IsOpen = true;
        // 選單要是使用中的視窗，點別的地方才會自己關掉
        if (PresentationSource.FromVisual(menu) is HwndSource source) SetForegroundWindow(source.Handle);
    }

    /// <summary>可以打勾的一列。看的是勾有沒有變，不是有沒有點：螢幕報讀程式的「切換」只改勾，不算點。</summary>
    internal static MenuItem Check(string name, bool on, Action<bool> act)
    {
        var item = new MenuItem { Header = name, Style = (Style)Kit.Styles["MenuRow"], IsCheckable = true, IsChecked = on };
        item.Checked += (_, _) => act(true);
        item.Unchecked += (_, _) => act(false);
        return item;
    }

    public void Dispose()
    {
        icon.Visible = false; // 不先藏起來，結束後圖示會留在那裡，滑鼠移過去才消失
        icon.Dispose();
    }

    [DllImport("user32.dll")] private static extern bool SetForegroundWindow(nint window);
}
