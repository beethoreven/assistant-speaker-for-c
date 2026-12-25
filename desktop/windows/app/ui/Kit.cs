// 控制台的共用元件（對應 ui/Theme.swift 的後半）。每一頁只用這裡的元件，換風格時整個控制台一起變。
// 顏色和外形都用名稱指到 Theme.Resources()，元件的樣子在 Styles.xaml。
using System.Diagnostics;
using System.Text.Json;
using System.Windows.Automation;
using System.Windows.Controls.Primitives;
using System.Windows.Documents;
using System.Windows.Input;
using System.Windows.Media.Animation;
using System.Windows.Media.Imaging;
using System.Windows.Threading;

namespace AssistantArthurDesktop;

/// <summary>有東西變了就喊一聲，畫面上跟著資料走的地方各自決定要不要重畫。</summary>
static class Ui
{
    public static event Action? Changed;
    private static bool pending;

    public static void Refresh()
    {
        if (pending || Application.Current is not { } app) return;
        pending = true;
        app.Dispatcher.BeginInvoke(DispatcherPriority.Normal, () =>
        {
            pending = false;
            Changed?.Invoke();
        });
    }

    /// <summary>元件在畫面上的時候，每次有變動都執行一次。</summary>
    public static T Follow<T>(this T element, Action<T> refresh) where T : FrameworkElement
    {
        void Run() => refresh(element);
        element.Loaded += (_, _) => { Changed -= Run; Changed += Run; Run(); };
        element.Unloaded += (_, _) => Changed -= Run;
        Run();
        return element;
    }

    /// <summary>從按鈕開始做一件事。沒接到的錯誤讓使用者看到，不讓程式結束。</summary>
    public static async void Run(Func<Task> work)
    {
        try
        {
            await work();
        }
        catch (OperationCanceledException) { }
        catch (Exception error)
        {
            Service.Say(error.Message);
        }
    }

    /// <summary>用到的開放原始碼軟體和它們的授權，打包時產生，跟 App 放在一起。</summary>
    internal static string Licenses => Path.Combine(AppContext.BaseDirectory, "licenses.txt");

    /// <summary>有些網址是背景服務給的，只打開網頁、Claude、自己附的授權檔和放舊檔案的資料夾：其他的交給系統，可能會變成執行程式。</summary>
    internal static bool CanOpen(string address) =>
        address == Licenses || address == Store.Replaced || (Uri.TryCreate(address, UriKind.Absolute, out var page) && page.Scheme is "https" or "claude");

    public static void Browse(string address)
    {
        if (CanOpen(address)) Process.Start(new ProcessStartInfo(address) { UseShellExecute = true })?.Dispose();
        else Service.Say("這個網址不對，沒有打開。");
    }

    public static bool Copy(string text)
    {
        for (var round = 0; round < 5; round++)
        {
            try
            {
                Clipboard.SetDataObject(text, true);
                return true;
            }
            catch (System.Runtime.InteropServices.ExternalException) // 剪貼簿正被別的程式占著
            {
                Thread.Sleep(40);
            }
        }
        Service.Say("剪貼簿被別的程式占著，請再試一次。");
        return false;
    }
}

/// <summary>資料真的變了才重畫的一塊：不然每幾秒更新一次，會收合展開的項目、搶走游標。沒有內容時整塊收起來，才不會多一段空白。</summary>
sealed class Live : ContentControl
{
    private string? shown;

    public Live(Func<object?> data, Func<UIElement?> build)
    {
        Focusable = false;
        this.Follow(_ =>
        {
            var now = JsonSerializer.Serialize(data());
            if (now == shown) return;
            shown = now;
            Content = build();
            Visibility = Content is null ? Visibility.Collapsed : Visibility.Visible;
        });
    }
}

/// <summary>一排或一欄，中間留固定的空隙；標了 Fill 的平分剩下的寬度。放不下時先縮可以用刪節號的字，按鈕和標籤維持原樣。</summary>
sealed class Stack : Panel
{
    public static readonly DependencyProperty FillProperty = DependencyProperty.RegisterAttached("Fill", typeof(bool), typeof(Stack));
    public double Gap;
    public bool Across;

    private List<UIElement> Shown => InternalChildren.Cast<UIElement>().Where(c => c.Visibility != Visibility.Collapsed).ToList();
    private static bool Fills(UIElement child) => (bool)child.GetValue(FillProperty);

    protected override Size MeasureOverride(Size room)
    {
        foreach (UIElement child in InternalChildren) if (child.Visibility == Visibility.Collapsed) child.Measure(default);
        var shown = Shown;
        var gaps = Gap * Math.Max(shown.Count - 1, 0);
        double wide = 0, high = 0;
        if (!Across)
        {
            foreach (var child in shown)
            {
                child.Measure(new(room.Width, double.PositiveInfinity));
                wide = Math.Max(wide, child.DesiredSize.Width);
                high += child.DesiredSize.Height;
            }
            return new(wide, high + gaps);
        }
        foreach (var child in shown.Where(c => !Fills(c)).OrderBy(c => c is TextBlock { TextTrimming: not TextTrimming.None }))
        {
            child.Measure(new(Math.Max(room.Width - wide - gaps, 0), room.Height));
            wide += child.DesiredSize.Width;
            high = Math.Max(high, child.DesiredSize.Height);
        }
        var stretchy = shown.Where(Fills).ToList();
        var share = stretchy.Count == 0 ? 0 : Math.Max(room.Width - wide - gaps, 0) / stretchy.Count;
        foreach (var child in stretchy)
        {
            child.Measure(new(share, room.Height));
            wide += double.IsInfinity(share) ? child.DesiredSize.Width : share;
            high = Math.Max(high, child.DesiredSize.Height);
        }
        return new(wide + gaps, high);
    }

    protected override Size ArrangeOverride(Size size)
    {
        var shown = Shown;
        double at = 0;
        if (!Across)
        {
            foreach (var child in shown)
            {
                child.Arrange(new(0, at, size.Width, child.DesiredSize.Height));
                at += child.DesiredSize.Height + Gap;
            }
            return size;
        }
        var stretchy = shown.Count(Fills);
        var rest = size.Width - Gap * Math.Max(shown.Count - 1, 0) - shown.Where(c => !Fills(c)).Sum(c => c.DesiredSize.Width);
        foreach (var child in shown)
        {
            var wide = Fills(child) ? Math.Max(rest, 0) / stretchy : child.DesiredSize.Width;
            child.Arrange(new(at, 0, wide, size.Height));
            at += wide + Gap;
        }
        return size;
    }
}

/// <summary>卡片格：寬度夠就多排幾欄，每欄一樣寬。固定欄數時同一排一樣高。</summary>
sealed class Tiles : Panel
{
    public double Least = 300, Gap = 16;
    public int Columns;

    private int Count(double width) => Columns > 0 ? Columns
        : double.IsInfinity(width) ? Math.Max(InternalChildren.Count, 1)
        : Math.Max(1, (int)((width + Gap) / (Least + Gap)));

    private (double Wide, List<double> Rows) Plan(double width)
    {
        var count = Count(width);
        var wide = double.IsInfinity(width) ? Least : Math.Max((width - Gap * (count - 1)) / count, 0);
        return (wide, InternalChildren.Cast<UIElement>().Chunk(count).Select(row => row.Max(c => c.DesiredSize.Height)).ToList());
    }

    protected override Size MeasureOverride(Size room)
    {
        var wide = Plan(room.Width).Wide;
        foreach (UIElement child in InternalChildren) child.Measure(new(wide, double.PositiveInfinity));
        var rows = Plan(room.Width).Rows;
        return new(double.IsInfinity(room.Width) ? Count(room.Width) * (wide + Gap) - Gap : room.Width, rows.Sum() + Gap * Math.Max(rows.Count - 1, 0));
    }

    protected override Size ArrangeOverride(Size size)
    {
        var (wide, rows) = Plan(size.Width);
        var count = Count(size.Width);
        for (var index = 0; index < InternalChildren.Count; index++)
        {
            var (row, column) = Math.DivRem(index, count);
            var child = InternalChildren[index];
            child.Arrange(new(column * (wide + Gap), rows.Take(row).Sum() + Gap * row, wide, Columns > 0 ? rows[row] : child.DesiredSize.Height));
        }
        return size;
    }
}

/// <summary>Windows 內建的圖示字型（Segoe Fluent Icons／Segoe MDL2 Assets）裡用到的字。</summary>
static class Sign
{
    public const string Grid = "\uF0E2", Puzzle = "\uEA86", Chart = "\uE9D2", Chat = "\uE8F2", AddPerson = "\uE8FA", Gear = "\uE713",
        Language = "\uE8C1", Sync = "\uE895", Speaker = "\uE767", List = "\uE8FD", Message = "\uE8BD", Drive = "\uEDA2", Calendar = "\uE787",
        Power = "\uE7E8", Folder = "\uE8B7", Tasks = "\uE9D5", Done = "\uE930", Warning = "\uE7BA", Sum = "\uE8EF", Flame = "\uE945",
        Tool = "\uE90F", Check = "\uE73E", Bug = "\uEBE8", Box = "\uE7B8", Star = "\uE735", Document = "\uE8A5", Books = "\uE8F1",
        Download = "\uE896", Link = "\uE71B", Cogs = "\uE9F5", Pin = "\uE840", Close = "\uE711", Picture = "\uE8B9", Person = "\uE77B",
        Question = "\uE9CE", Lock = "\uE72E", Clock = "\uE823", Add = "\uE710", Less = "\uE738", Right = "\uE76C", Back = "\uE72B", Send = "\uE724",
        New = "\uE70F", Search = "\uE721", Reveal = "\uE8A7", Moon = "\uE708";
}

static class Kit
{
    public const string Letters = "Segoe UI, Microsoft JhengHei UI";
    public static readonly FontFamily Icons = new("Segoe Fluent Icons, Segoe MDL2 Assets");
    public static readonly FontFamily Code = new("Consolas, Microsoft JhengHei UI");
    /// <summary>展開過的項目：內容重畫時還是開著的。</summary>
    private static readonly HashSet<string> Unfolded = [];

    public static ResourceDictionary Styles { get; } = new() { Source = new("pack://application:,,,/assistant-arthur-desktop;component/ui/Styles.xaml") };

    // MARK: - 小工具

    public static T With<T>(this T item, Action<T> change)
    {
        change(item);
        return item;
    }

    /// <summary>用名稱指定顏色或外形，換風格時自己會變。</summary>
    public static T Use<T>(this T element, DependencyProperty property, string name) where T : FrameworkElement
    {
        element.SetResourceReference(property, name);
        return element;
    }

    public static T Ink<T>(this T element, string color) where T : FrameworkElement => element.Use(TextElement.ForegroundProperty, color);
    public static T Muted<T>(this T element) where T : FrameworkElement => element.Ink("Muted");
    public static T Fill<T>(this T element) where T : UIElement => element.With(e => e.SetValue(Stack.FillProperty, true));
    public static T Space<T>(this T element, double left, double top, double right, double bottom) where T : FrameworkElement => element.With(e => e.Margin = new(left, top, right, bottom));
    public static T Tip<T>(this T element, string text) where T : FrameworkElement => element.With(e => e.ToolTip = text.Length == 0 ? null : text);
    public static T Named<T>(this T element, string name) where T : UIElement => element.With(e => AutomationProperties.SetName(e, name));
    public static T Top<T>(this T element) where T : FrameworkElement => element.With(e => e.VerticalAlignment = VerticalAlignment.Top);
    public static T Left<T>(this T element) where T : FrameworkElement => element.With(e => e.HorizontalAlignment = HorizontalAlignment.Left);
    public static T Wide<T>(this T element, double width) where T : FrameworkElement => element.With(e => e.Width = width);

    // MARK: - 文字

    public static TextBlock Text(string text, double size = 14, bool bold = false) => new()
    {
        Text = text, FontSize = size, TextWrapping = TextWrapping.Wrap, FontWeight = bold ? FontWeights.SemiBold : FontWeights.Normal,
    };

    public static TextBlock Head(string text) => Text(text, 15, true);
    public static TextBlock Callout(string text) => Text(text, 13);
    public static TextBlock Caption(string text) => Text(text, 12);
    public static TextBlock Small(string text) => Text(text, 11.5);

    /// <summary>跟著資料變的一段字。</summary>
    public static TextBlock Say(Func<string> text, double size = 14) => Text("", size).Follow(t => t.Text = text());

    public static TextBlock One(this TextBlock text) => text.With(t => { t.TextWrapping = TextWrapping.NoWrap; t.TextTrimming = TextTrimming.CharacterEllipsis; });

    /// <summary>最多幾行，放不下的用刪節號。</summary>
    public static TextBlock Lines(this TextBlock text, int most) => text.With(t =>
    {
        t.LineHeight = Math.Round(t.FontSize * 1.5);
        t.MaxHeight = t.LineHeight * most;
        t.TextTrimming = TextTrimming.CharacterEllipsis;
    });

    /// <summary>可以選取、複製的字。</summary>
    public static TextBox Copyable(string text, double size = 13, bool code = false) => new()
    {
        Text = text, FontSize = size, Style = (Style)Styles["Copyable"], FontFamily = code ? Code : new(Letters),
    };

    public static TextBlock Glyph(string icon, double size = 14, string color = "Text") =>
        new TextBlock { Text = icon, FontFamily = Icons, FontSize = size, VerticalAlignment = VerticalAlignment.Center, HorizontalAlignment = HorizontalAlignment.Center }.Ink(color);

    /// <summary>前面有圖示的一句話，例如警告。</summary>
    public static UIElement Label(string text, string icon, string color) => Row(8, Glyph(icon, 14, color).Top().Space(0, 2, 0, 0), Callout(text).Ink(color).Fill());

    public static UIElement Warn(string text) => Label(text, Sign.Warning, "Warn");

    // MARK: - 排版

    public static Stack Column(double gap, params UIElement?[] children)
    {
        var stack = new Stack { Gap = gap };
        foreach (var child in children) if (child is not null) stack.Children.Add(child);
        return stack;
    }

    public static Stack Row(double gap, params UIElement?[] children)
    {
        var stack = new Stack { Gap = gap, Across = true };
        foreach (var child in children)
        {
            if (child is FrameworkElement element && element.ReadLocalValue(FrameworkElement.VerticalAlignmentProperty) == DependencyProperty.UnsetValue)
                element.VerticalAlignment = VerticalAlignment.Center;
            if (child is not null) stack.Children.Add(child);
        }
        return stack;
    }

    public static UIElement Spacer() => new FrameworkElement().Fill();
    public static UIElement Line() => new Border { Height = 1 }.Use(Border.BackgroundProperty, "Track");

    /// <summary>左邊是名稱，右邊是內容或按鈕。</summary>
    public static Stack Item(object name, params UIElement?[] right) => Row(12, [(name as FrameworkElement ?? Text((string)name)).Fill(), .. right]);

    public static T Sized<T>(this T panel, IEnumerable<UIElement> children) where T : Panel => panel.With(p => { foreach (var child in children) p.Children.Add(child); });

    /// <summary>陰影放在底下另外一層：放在同一層的話，裡面的字會變模糊，每次更新也要重算陰影。</summary>
    public static Grid Surface(UIElement content, double inside)
    {
        var grid = new Grid();
        grid.Children.Add(new Border().Use(Border.BackgroundProperty, "Card").Use(Border.CornerRadiusProperty, "Radius").Use(UIElement.EffectProperty, "CardShadow"));
        grid.Children.Add(new Border { BorderThickness = new(1), Padding = new(inside), Child = content }
            .Use(Border.BackgroundProperty, "Card").Use(Border.BorderBrushProperty, "Border").Use(Border.CornerRadiusProperty, "Radius"));
        return grid;
    }

    public static UIElement Card(string title, string note, UIElement? trailing, params UIElement?[] content)
    {
        var head = title.Length == 0 ? null : Row(8,
            Column(3, Head(title), note.Length == 0 ? null : Caption(note).Muted()).Fill().Top(),
            trailing is FrameworkElement action ? action.Top() : null);
        return Surface(Column(14, [head, .. content]), 18);
    }

    public static UIElement Card(params UIElement?[] content) => Card("", "", null, content);

    /// <summary>一頁：標題固定在最上面，內容在標題下面自己捲動，不會蓋到標題。</summary>
    public static UIElement Board(string title, Func<string> subtitle, UIElement? actions, params UIElement?[] content)
    {
        var grid = new Grid();
        grid.RowDefinitions.Add(new() { Height = GridLength.Auto });
        grid.RowDefinitions.Add(new() { Height = GridLength.Auto });
        grid.RowDefinitions.Add(new());
        var head = Row(12, Column(3, Text(title, 26, true), Say(subtitle, 13).Muted().One()).Fill(), actions).Space(26, 14, 26, 14);
        var line = new Border { Height = 1 }.Use(Border.BackgroundProperty, "Line");
        var body = new ScrollViewer { Content = Column(16, content).Space(26, 22, 26, 26), VerticalScrollBarVisibility = ScrollBarVisibility.Auto, Focusable = false };
        Grid.SetRow(line, 1);
        Grid.SetRow(body, 2);
        return grid.Sized([head, line, body]);
    }

    // MARK: - 顯示用的元件

    public static Border Badge(string icon, bool on = true, bool alert = false, double size = 36) =>
        new Border { Width = size, Height = size, CornerRadius = new(size * 0.32), Child = Glyph(icon, size * 0.46, alert || on ? "OnAccent" : "Muted") }
            .With(b =>
            {
                if (alert)
                {
                    b.Background = Tone.Fixed(new LinearGradientBrush(Tone.Color(0xFFB340), Tone.Color(0xF08300), 90));
                    ((TextBlock)b.Child).Foreground = Brushes.White;
                    return;
                }
                b.Use(Border.BackgroundProperty, on ? "Accent" : "Track");
                if (on) b.Use(UIElement.EffectProperty, "Halo");
            });

    /// <summary>上面一排的重點數字。</summary>
    public static UIElement Tile(string icon, string label, string value, string note = "", bool alert = false) => Surface(
        Row(11, Badge(icon, alert: alert), Column(1, Caption(label).Muted(),
            new Viewbox { Child = Text(value, 19, true).One(), StretchDirection = StretchDirection.DownOnly, HorizontalAlignment = HorizontalAlignment.Left },
            note.Length == 0 ? null : Small(note).One().Ink(alert ? "Warn" : "Muted").Tip(note)).Fill()), 13);

    public static UIElement Tag(string text) => new Border
    {
        CornerRadius = new(10.5), Height = 21, Padding = new(9, 0, 9, 0), HorizontalAlignment = HorizontalAlignment.Left, VerticalAlignment = VerticalAlignment.Center,
        Child = Caption(text).One().Ink("Shade").With(t => { t.VerticalAlignment = VerticalAlignment.Center; t.FontWeight = FontWeights.SemiBold; }),
    }.Use(Border.BackgroundProperty, "ShadeSoft");

    /// <summary>比例條。</summary>
    public static UIElement Meter(double value)
    {
        value = Math.Clamp(value, 0, 1);
        var grid = new Grid { Height = 7 };
        var track = new Border { CornerRadius = new(3.5) }.Use(Border.BackgroundProperty, "Track");
        var bar = new Border { CornerRadius = new(3.5), HorizontalAlignment = HorizontalAlignment.Left }.Use(Border.BackgroundProperty, "Accent");
        grid.SizeChanged += (_, e) => bar.Width = value > 0 ? Math.Max(6, e.NewSize.Width * value) : 0;
        return grid.Sized([track, bar]);
    }

    public static UIElement Dot(Brush color, double size = 8) => new System.Windows.Shapes.Ellipse { Width = size, Height = size, Fill = color, VerticalAlignment = VerticalAlignment.Center };

    /// <summary>正在忙的圈圈。</summary>
    public static UIElement Spinner(double size = 16)
    {
        var turn = new RotateTransform();
        var arc = new System.Windows.Shapes.Path
        {
            Data = Geometry.Parse("M 8,1.5 A 6.5,6.5 0 1 1 1.5,8"), StrokeThickness = 2, StrokeStartLineCap = PenLineCap.Round, StrokeEndLineCap = PenLineCap.Round,
            Width = 16, Height = 16, RenderTransform = turn, RenderTransformOrigin = new(0.5, 0.5),
        }.Use(System.Windows.Shapes.Shape.StrokeProperty, "Shade");
        arc.Loaded += (_, _) => turn.BeginAnimation(RotateTransform.AngleProperty,
            new DoubleAnimation(0, 360, TimeSpan.FromSeconds(0.9)) { RepeatBehavior = RepeatBehavior.Forever }.With(a => Timeline.SetDesiredFrameRate(a, 20)));
        arc.Unloaded += (_, _) => turn.BeginAnimation(RotateTransform.AngleProperty, null);
        return new Viewbox { Width = size, Height = size, Child = arc, VerticalAlignment = VerticalAlignment.Center };
    }

    public static UIElement Waiting(string text) => Row(10, Spinner(), Text(text).Fill());

    /// <summary>縮圖存在這台電腦上，直接讀檔案。</summary>
    public static UIElement Portrait(string path, double size)
    {
        var frame = new Border { Width = size, Height = size, CornerRadius = new(size * 0.2), VerticalAlignment = VerticalAlignment.Center };
        if (Read(path, (int)(size * 2)) is { } image)
        {
            frame.Background = new ImageBrush(image) { Stretch = Stretch.UniformToFill, AlignmentY = AlignmentY.Top };
        }
        else
        {
            frame.Use(Border.BackgroundProperty, "Track").Child = Glyph(Sign.Person, size * 0.42, "Muted");
        }
        return frame;
    }

    private static BitmapImage? Read(string path, int width)
    {
        if (!File.Exists(path)) return null;
        try
        {
            var image = new BitmapImage();
            image.BeginInit();
            image.CacheOption = BitmapCacheOption.OnLoad; // 讀完就放開檔案
            image.CreateOptions = BitmapCreateOptions.IgnoreImageCache;
            image.DecodePixelWidth = width;
            image.UriSource = new(path);
            image.EndInit();
            image.Freeze();
            return image;
        }
        catch (Exception error) when (error is IOException or FormatException or NotSupportedException or ArgumentException or UnauthorizedAccessException or System.Runtime.InteropServices.COMException)
        {
            return null;
        }
    }

    // MARK: - 可以按的

    private static Button Press(object label, string style, Action act) => new Button { Content = label, Style = (Style)Styles[style] }.With(b => b.Click += (_, _) => act());

    public static Button Button(string label, Action act) => Press(label, "Pill", act);
    public static Button Main(string label, Action act) => Press(label, "MainPill", act);
    public static Button Danger(string label, Action act) => Press(label, "DangerPill", act);
    public static Button Words(string label, Action act) => Press(label, "Words", act);
    /// <summary>沒有外框，整塊都能按。</summary>
    public static Button Plain(UIElement label, Action act) => Press(label, "Plain", act);
    public static Button Mark(string icon, string help, Action act, double size = 13) => Press(Glyph(icon, size, "Muted"), "Plain", act).Tip(help).Named(help);

    /// <summary>什麼時候能按，跟著資料變。</summary>
    public static T Unless<T>(this T control, Func<bool> blocked) where T : Control => control.Follow(c => c.IsEnabled = !blocked());

    /// <summary>做事的時候不能再按一次。</summary>
    public static Button Busy(this Button button, Func<Task> work)
    {
        button.Click += (_, _) => Ui.Run(async () =>
        {
            button.IsEnabled = false;
            try { await work(); }
            finally { button.IsEnabled = true; }
        });
        return button;
    }

    /// <summary>開關。按下去先變，做完再以真正的狀態為準：沒成功的話會自己彈回去。</summary>
    public static CheckBox Toggle(object label, Func<bool> on, Func<bool, Task> set)
    {
        var (working, ours) = (false, false);
        var box = new CheckBox { Content = label is string text ? Text(text) : label, Style = (Style)Styles["Switch"] };
        if (label is string name) box.Named(name);
        box.Follow(_ => { if (!working) Show(); });
        // 不能只看 Click：螢幕報讀程式切換開關時沒有點擊，畫面會變、事情卻沒做
        box.Checked += (_, _) => Turned();
        box.Unchecked += (_, _) => Turned();
        return box;

        void Show()
        {
            ours = true;
            box.IsChecked = on();
            ours = false;
        }

        void Turned()
        {
            if (ours) return;
            Ui.Run(async () =>
            {
                working = true;
                try { await set(box.IsChecked == true); }
                finally
                {
                    working = false;
                    Show();
                }
            });
        }
    }

    /// <summary>展開才建立內容；資料更新時記得原本是開著的。</summary>
    public static Expander Fold(string key, object header, Func<UIElement> content)
    {
        var fold = new Expander { Header = header is string text ? Text(text) : header, Style = (Style)Styles["Fold"] };
        if (header is string name) fold.Named(name);
        fold.Expanded += (_, _) =>
        {
            Unfolded.Add(key);
            fold.Content ??= content();
        };
        fold.Collapsed += (_, _) => Unfolded.Remove(key);
        fold.IsExpanded = Unfolded.Contains(key);
        return fold;
    }

    public static TextBox Field(string hint, string text = "", int lines = 1) => new TextBox
    {
        VerticalContentAlignment = lines > 1 ? VerticalAlignment.Top : VerticalAlignment.Center,
        Text = text, Tag = hint, Style = (Style)Styles["Field"], AcceptsReturn = lines > 1, TextWrapping = lines > 1 ? TextWrapping.Wrap : TextWrapping.NoWrap,
        MinLines = lines > 1 ? Math.Min(lines, 3) : 1, MaxLines = lines, VerticalScrollBarVisibility = lines > 1 ? ScrollBarVisibility.Auto : ScrollBarVisibility.Hidden,
    }.Named(hint);

    public static PasswordBox Secret(string hint) => new PasswordBox { Tag = hint, Style = (Style)Styles["Secret"] }.Named(hint);

    public static T Enter<T>(this T field, Action act) where T : UIElement =>
        field.With(f => f.KeyDown += (_, e) => { if (e.Key == Key.Enter) { e.Handled = true; act(); } });

    public record Choice(string Id, string Name, string Group = "");

    /// <summary>下拉選單。選項有分組時，組名會列在上面。</summary>
    public static ComboBox Picker(string name, IEnumerable<Choice> choices, string chosen, Action<string> pick)
    {
        var box = new ComboBox { Style = (Style)Styles["Picker"], VerticalAlignment = VerticalAlignment.Center }.Named(name);
        var group = "";
        foreach (var choice in choices)
        {
            if (choice.Group.Length > 0 && choice.Group != group)
            {
                group = choice.Group;
                box.Items.Add(new ComboBoxItem { Content = Caption(group).Muted().With(t => t.FontWeight = FontWeights.SemiBold), IsEnabled = false, Style = (Style)Styles["PickerHead"] });
            }
            var item = new ComboBoxItem { Content = choice.Name, Tag = choice.Id, Style = (Style)Styles["PickerItem"] };
            box.Items.Add(item);
            if (choice.Id == chosen) box.SelectedItem = item;
        }
        box.SelectionChanged += (_, _) => { if (box.SelectedItem is ComboBoxItem { Tag: string id }) pick(id); };
        return box;
    }

    /// <summary>並排的幾個選項，只能選一個。</summary>
    public static UIElement Segments(IEnumerable<Choice> choices, string chosen, Action<string> pick)
    {
        var group = Guid.NewGuid().ToString();
        var row = new Stack { Across = true, Gap = 2 };
        foreach (var choice in choices)
        {
            var part = new RadioButton { Content = choice.Name, GroupName = group, IsChecked = choice.Id == chosen, Style = (Style)Styles["Segment"] }.Named(choice.Name);
            part.Checked += (_, _) => pick(choice.Id);
            row.Children.Add(part);
        }
        return new Border { CornerRadius = new(16), Padding = new(3), Height = 32, Child = row, VerticalAlignment = VerticalAlignment.Center }.Use(Border.BackgroundProperty, "Quiet");
    }

    /// <summary>減、加兩個鈕，按住會連續動。</summary>
    public static UIElement Stepper(string name, Func<int> value, int least, int most, int step, Func<int, Task> set)
    {
        RepeatButton Part(string icon, int by, string what) => new RepeatButton { Content = Glyph(icon, 11), Style = (Style)Styles["Step"], Delay = 450, Interval = 160 }.Named($"{name}{what}")
            .With(b => b.Click += (_, _) => Ui.Run(async () =>
            {
                var next = Math.Clamp(value() + by, least, most);
                if (next != value()) await set(next);
            }));
        return new Border
        {
            CornerRadius = new(14), Height = 28, VerticalAlignment = VerticalAlignment.Center,
            Child = Row(0, Part(Sign.Less, -step, "減少"), new Border { Width = 1, Height = 14 }.Use(Border.BackgroundProperty, "PopupBorder"), Part(Sign.Add, step, "增加")),
        }.Use(Border.BackgroundProperty, "Quiet");
    }

    /// <summary>選單的一列。沒有 Act 的是分組的名稱；Ticked 是目前選的那一個。</summary>
    public record Entry(string Name, Action? Act = null, bool Ticked = false);

    /// <summary>從按鈕下面跳出來的選單。</summary>
    public static Button Menu(string label, Func<IEnumerable<Entry>> items) => Menu(Row(7, new TextBlock { Text = label }, Glyph("\uE70D", 9)), "Pill", items).Named(label);

    public static Button Menu(UIElement label, string style, Func<IEnumerable<Entry>> items)
    {
        Button button = null!;
        return button = Press(label, style, () =>
        {
            var menu = new ContextMenu { Style = (Style)Styles["Menu"], PlacementTarget = button, Placement = PlacementMode.Bottom };
            foreach (var (name, act, ticked) in items())
                menu.Items.Add(new MenuItem { Header = act is null ? Caption(name).Muted().With(t => t.FontWeight = FontWeights.SemiBold) : name, IsEnabled = act is not null, IsChecked = ticked, Style = (Style)Styles["MenuRow"] }
                    .With(m => m.Click += (_, _) => act?.Invoke()));
            menu.IsOpen = true;
        });
    }
}
