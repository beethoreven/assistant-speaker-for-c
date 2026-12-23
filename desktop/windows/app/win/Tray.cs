// 右下角通知區的圖示和選單。對應 src/mac/mod.rs 的 fill_menu。
using System.Runtime.InteropServices;
using System.Windows.Controls.Primitives;
using System.Windows.Interop;
using Forms = System.Windows.Forms;

namespace AssistantArthurDesktop;

sealed class Tray : IDisposable
{
    private readonly Forms.NotifyIcon icon;
    private ContextMenu? menu;

    public Tray()
    {
        using var stream = Application.GetResourceStream(new Uri("pack://application:,,,/assistant-arthur-desktop;component/icon.ico")).Stream;
        icon = new() { Icon = new System.Drawing.Icon(stream, Forms.SystemInformation.SmallIconSize), Text = "助教阿蛇", Visible = true };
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
        void Add(string name, Action? act, bool? on = null)
        {
            var item = new MenuItem { Header = name, Style = (Style)Kit.Styles["MenuRow"], IsEnabled = act is not null, IsCheckable = on is not null, IsChecked = on == true };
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
        Add("永遠在最上面", () => App.SetOnTop(!state.OnTop), state.OnTop);
        Add("顯示人物", () => App.SetVisible(!state.Visible), state.Visible);
        Line();
        if (state.Avatars.Length == 0) Add("還沒有角色", null);
        foreach (var avatar in state.Avatars) Add(avatar.Name, () => App.SetAvatar(avatar.Id), avatar.Id == state.Avatar);
        Line();
        Add("打開控制台", () => Dashboard.Open());
        Add("登入時自動打開", () => App.SetLogin(!state.Login), state.Login);
        Line();
        Add("結束", App.Quit);
        menu.IsOpen = true;
        // 選單要是使用中的視窗，點別的地方才會自己關掉
        if (PresentationSource.FromVisual(menu) is HwndSource source) SetForegroundWindow(source.Handle);
    }

    public void Dispose()
    {
        icon.Visible = false; // 不先藏起來，結束後圖示會留在那裡，滑鼠移過去才消失
        icon.Dispose();
    }

    [DllImport("user32.dll")] private static extern bool SetForegroundWindow(nint window);
}
