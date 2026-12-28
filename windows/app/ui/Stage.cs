// 人物旁邊的東西：右上角的光球（控制台）、左上角的對話鈕、下面的字幕、旁邊的對話框。對應 ui/Stage.swift。
using System.Runtime.InteropServices;
using System.Windows.Interop;
using System.Windows.Media.Animation;
using System.Windows.Media.Effects;

namespace AssistantSpeakerForCDesktop;

/// <summary>跟著人物走的透明小視窗：不出現在工作列，自己跳出來時不搶焦點。</summary>
class Floating : Window
{
    private const int Extra = -20, ToolWindow = 0x80, NoActivate = 0x8000000, Through = 0x20;

    protected nint Handle { get; }

    /// <param name="still">按下去也不接手鍵盤。</param>
    /// <param name="through">滑鼠直接點到後面。</param>
    protected Floating(nint owner, bool still, bool through = false)
    {
        (WindowStyle, AllowsTransparency, Background, ShowInTaskbar, ShowActivated, ResizeMode) = (WindowStyle.None, true, Brushes.Transparent, false, false, ResizeMode.NoResize);
        (FontFamily, FontSize, Title) = (new(Kit.Letters), 14, "語音助教");
        SetResourceReference(ForegroundProperty, "Text");
        var helper = new WindowInteropHelper(this) { Owner = owner }; // 跟著人物一起在最上面、一起收起來
        Handle = helper.EnsureHandle();
#if DEBUG
        Screenshots.Hidden(this);
#endif
        SetWindowLongPtr(Handle, Extra, GetWindowLongPtr(Handle, Extra) | ToolWindow | (still ? NoActivate : 0) | (through ? Through : 0));
    }

    protected void Move(int left, int top) => Figure.Move(Handle, left, top);

    [DllImport("user32.dll", EntryPoint = "GetWindowLongPtrW")] private static extern nint GetWindowLongPtr(nint window, int index);
    [DllImport("user32.dll", EntryPoint = "SetWindowLongPtrW")] private static extern nint SetWindowLongPtr(nint window, int index, nint value);
}

/// <summary>疊在人物上緣的兩個小圓鈕；沒有鈕的地方點得到後面的人物。</summary>
sealed class Corner : Floating
{
    public const double Tall = 42;

    public Corner(nint owner) : base(owner, still: true)
    {
        Height = Tall;
        Content = new Grid().Sized([
            Round(ChatMark(), "跟 Claude 說話", () => App.Stage.ToggleChat()).With(b => b.HorizontalAlignment = HorizontalAlignment.Left),
            Round(new Orb { Width = 26, Height = 26 }, "打開控制台", () => Dashboard.Open()).With(b => b.HorizontalAlignment = HorizontalAlignment.Right)]);
    }

    public void Place(Box person, double scale)
    {
        Width = person.Width / scale;
        Move(person.Left, person.Top);
    }

    private static Button Round(FrameworkElement mark, string help, Action act)
    {
        var grow = new ScaleTransform(1, 1);
        var button = Kit.Plain(new Grid { Width = 34, Height = 34, Background = Brushes.Transparent, RenderTransform = grow, RenderTransformOrigin = new(0.5, 0.5) }.Sized([mark]), act)
            .Tip(help).Named(help).Space(4, 4, 4, 4);
        (mark.HorizontalAlignment, mark.VerticalAlignment) = (HorizontalAlignment.Center, VerticalAlignment.Center);
        void Grow(double to)
        {
            var spring = new DoubleAnimation(to, TimeSpan.FromSeconds(0.2)) { EasingFunction = new BackEase { Amplitude = 0.4, EasingMode = EasingMode.EaseOut } };
            grow.BeginAnimation(ScaleTransform.ScaleXProperty, spring);
            grow.BeginAnimation(ScaleTransform.ScaleYProperty, spring);
        }
        button.MouseEnter += (_, _) => Grow(1.14);
        button.MouseLeave += (_, _) => Grow(1);
        return button;
    }

    private static Grid ChatMark()
    {
        var face = new Border
        {
            Width = 26, Height = 26, CornerRadius = new(13), BorderThickness = new(0.8), BorderBrush = Tone.Brush(0xFFFFFF, 0.35),
            Background = Tone.Fixed(new LinearGradientBrush(Tone.Color(0x4D4D4D), Tone.Color(0x1F1F1F), 90)), Child = Kit.Glyph(Sign.Message, 12).With(g => g.Foreground = Brushes.White),
            Effect = new DropShadowEffect { BlurRadius = 5, ShadowDepth = 1, Direction = 270, Opacity = 0.4 },
        };
        var badge = new Live(() => new { asks = App.State.Asks.Length > 0, waiting = App.State.Queue.Count(q => q.State != Delivery.Delivered) }, () =>
        {
            if (App.State.Asks.Length > 0) return new Border { Width = 11, Height = 11, CornerRadius = new(5.5), Background = Tone.Brush(0xFF3B30), BorderBrush = Brushes.White, BorderThickness = new(1.2) };
            var waiting = App.State.Queue.Count(q => q.State != Delivery.Delivered); // 還有幾句在排隊
            return waiting == 0 ? null : new Border
            {
                MinWidth = 15, Height = 15, CornerRadius = new(7.5), Padding = new(4, 0, 4, 0), Background = Tone.Brush(0xF08300),
                Child = new TextBlock { Text = $"{waiting}", FontSize = 9.5, FontWeight = FontWeights.Bold, Foreground = Brushes.White, HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center },
            };
        }) { HorizontalAlignment = HorizontalAlignment.Right, VerticalAlignment = VerticalAlignment.Top, Margin = new(0, -4, -5, 0), IsHitTestVisible = false };
        return new Grid { Width = 26, Height = 26 }.Sized<Grid>([face, badge]);
    }
}

/// <summary>人物和它旁邊的所有視窗。</summary>
sealed class Stage
{
    public Figure Figure { get; }
    public Caption Caption { get; }
    private readonly Corner corner;
    private readonly Bubble bubble;
    private bool visible;

    public Stage(Preferences preferences)
    {
        Figure = new(Figure.Placement(preferences), preferences.OnTop);
        corner = new(Figure.Handle);
        Caption = new(Figure.Handle);
        bubble = new(Figure.Handle);
        bubble.SizeChanged += (_, _) => Place();
        Figure.Moved = Place;
        foreach (var window in Around) window.Topmost = preferences.OnTop;
    }

    private Floating[] Around => [corner, Caption, bubble];

    public void Show(bool on)
    {
        visible = on;
        Figure.Show(on);
        if (on)
        {
            Place(); // 先擺好再出現，不然會閃一下
            corner.Show();
            Caption.Show();
        }
        else
        {
            corner.Hide();
            Caption.Hide();
        }
        Changed();
    }

    /// <summary>要全部一起改：旁邊只要有一個不在最上層，系統就會把人物也拉下來。</summary>
    public void Raise(bool top)
    {
        Figure.Raise(top);
        foreach (var window in Around) window.Topmost = top;
    }

    /// <summary>狀態變了：Claude 在問問題就跳出來，問完就收起來。</summary>
    public void Changed()
    {
        Talk.Ask = App.State.Asks.FirstOrDefault();
        bubble.Appear(visible && (Talk.Ask is not null || Talk.Open), typing: false);
        if (visible) Place();
        Ui.Refresh();
    }

    public void ToggleChat()
    {
        if (Talk.Open)
        {
            CloseChat();
            return;
        }
        if (Setup.Refuse()) return;
        Talk.Open = true;
        Talk.Prepare();
        bubble.Appear(true, typing: true);
        Changed();
    }

    public void CloseChat()
    {
        Talk.Open = false;
        Changed();
    }

    /// <summary>打開對話框並顯示一句話。</summary>
    public void Note(string text)
    {
        if (Setup.Refuse()) return;
        Talk.Open = true;
        Talk.Prepare();
        Talk.Note = text;
        Changed();
    }

    public void Place()
    {
        var (person, screen, scale) = (Figure.Bounds, Figure.WorkArea, Figure.Scale);
        corner.Place(person, scale);
        Caption.Place(person, screen, scale);
        bubble.Place(person, screen, scale);
    }
}
