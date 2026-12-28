// 控制台的「設定」頁。第一項是風格：四個範本，再加上五個可以自己調的顏色。對應 ui/Settings.swift。
using System.Globalization;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using Microsoft.Win32;
using Rectangle = System.Windows.Shapes.Rectangle;

namespace AssistantSpeakerForCDesktop;

static class SettingsPage
{
    public static UIElement Build()
    {
        _ = Modeling.Refresh();
        return Kit.Board("設定", () => "外觀與 App 本身的選項", null,
            Kit.Card("風格", "挑一個範本，或直接改下面的顏色。改過的會存成「自訂」，範本不會被蓋掉。", null,
                new Live(() => new { Look.Theme.Id, own = Look.Own?.Palette }, () => new Tiles { Least = 128, Gap = 14 }.Sized(Theme.All.Append(Look.Own).OfType<Theme>().Select(Sample))),
                Kit.Line(),
                new Tiles { Least = 132, Gap = 12 }.Sized(Palette.Parts.Select(part => ColorChoice(part.Name, part.Use, part.Get, part.Set))),
                new Live(() => new { Look.Theme.Id, Look.Theme.Palette.Readable }, () => Look.Theme.Id != Theme.Custom ? null : Kit.Row(10,
                    Look.Theme.Palette.Readable ? Kit.Spacer() : ((FrameworkElement)Kit.Warn("文字和卡片或背景的顏色太接近，會看不清楚")).Fill(), Kit.Button("回到範本的顏色", Look.Reset)))),
            Kit.Card("App", "", null,
                Kit.Toggle("登入時自動打開", () => App.State.Login, on => { App.SetLogin(on); return Task.CompletedTask; }),
                Kit.Item("版本", Kit.Text(App.State.Version).Muted()),
                new Live(() => Service.State?.Update, () => Service.State?.Update is { } newer ? Kit.Item($"有新版 {newer.Version}", Kit.Button("到下載頁", () => Ui.Browse(newer.Url))) : null),
                File.Exists(Ui.Licenses) ? Kit.Item("授權聲明", Kit.Button("打開", () => Ui.Browse(Ui.Licenses))) : null),
            Kit.Card("專案資料夾", "你的專案都放在哪裡。備份專案、把記憶放回對的專案時會用到。", null, CodebasePicker.Build()),
            Kit.Card("背景服務", "控制台的資料和朗讀都靠它。更新過程式，或畫面讀不到資料時，重新啟動一次就好。", null,
                Kit.Row(12, Kit.Say(() => Service.Offline ?? "正常執行中").Fill(), new Button { Content = "重新啟動", Style = (Style)Kit.Styles["Pill"] }.Busy(Service.Restart))),
            Place(),
            Restore(),
            new Live(() => Setup.CanRemove, () => Setup.CanRemove ? Remove() : null));
    }

    /// <summary>範本的縮小圖，直接用那個風格的顏色畫。</summary>
    private static UIElement Sample(Theme theme)
    {
        var on = Look.Theme.Id == theme.Id;
        var palette = theme.Palette;
        Border Bar(Brush color, double wide, double high) => new() { Width = wide, Height = high, CornerRadius = new(high / 2), Background = color, HorizontalAlignment = HorizontalAlignment.Left };
        Brush Paint(uint value, double opacity = 1) => Tone.Brush(value, opacity);
        UIElement Mini(double second) => new Border
        {
            Background = Paint(palette.Card), BorderBrush = theme.Border, BorderThickness = new(1), CornerRadius = new(theme.Radius * 0.3), Padding = new(5),
            Child = Kit.Row(5, new Border { Width = 11, Height = 11, CornerRadius = new(3), Background = theme.Gradient }, Kit.Column(3, Bar(Paint(palette.Text, 0.85), 24, 3), Bar(Paint(theme.Muted), second, 3))),
        };
        var side = new Border
        {
            Width = 36, Background = Paint(theme.Sidebar), CornerRadius = new(9, 0, 0, 9),
            Child = Kit.Column(4, Bar(theme.Gradient, 22, 6), Bar(Paint(theme.Track), 18, 4), Bar(Paint(theme.Track), 20, 4)).Space(7, 8, 7, 7),
        };
        var main = Kit.Column(5, Bar(Paint(palette.Text), 28, 5), Mini(32), Mini(27)).Space(8, 8, 8, 7);
        var dock = new DockPanel();
        DockPanel.SetDock(side, Dock.Left);
        dock.Sized([side, main]);
        var picture = new Border { Height = 86, Background = Paint(palette.Background), CornerRadius = new(11), BorderThickness = new(on ? 3 : 1), Child = dock }.Use(Border.BorderBrushProperty, on ? "Shade" : "Track");
        return Kit.Plain(Kit.Column(8, picture, Kit.Text(theme.Name, 13, on).Ink(on ? "Text" : "Muted").With(t => t.TextAlignment = TextAlignment.Center)), () => Look.Choose(theme)).Named($"風格：{theme.Name}");
    }

    private static UIElement ColorChoice(string name, string use, Func<Palette, uint> get, Func<Palette, uint, Palette> set)
    {
        var swatch = new Border { Width = 34, Height = 34, CornerRadius = new(17), BorderThickness = new(2) }.Use(Border.BorderBrushProperty, "Track")
            .Follow(b => b.Background = Tone.Brush(get(Look.Theme.Palette)));
        Button button = null!;
        button = Kit.Plain(Kit.Row(9, swatch, Kit.Column(0, Kit.Text(name, 13, true), Kit.Small(use).Muted()).Fill()), () => ColorPicker.Open(button, name, () => get(Look.Theme.Palette), value => Look.Change(set, value)));
        return button.Named($"{name}（{use}）").Tip("點一下換顏色");
    }

    // MARK: 備份位置、從備份拿回來、移除

    private static UIElement Place()
    {
        var connected = false;
        return new Live(() => new { ready = BackupPlace.State is not null, BackupPlace.State?.Place, BackupPlace.Problem }, () =>
        {
            var place = BackupPlace.State?.Place;
            return Kit.Card("備份位置", "全部的備份都放在你自己 GitHub 的私人 repo，只有你看得到。你填的金鑰不會備份，換電腦要重新填；skill、記憶裡看起來有金鑰的檔案會跳過。", null, Kit.Item(
                place is not null ? $"{place.Owner}：{string.Join("、", place.Repos)}" : BackupPlace.Problem.Length > 0 ? BackupPlace.Problem : BackupPlace.State is null ? "正在查…" : "還沒選",
                Kit.Button(place is null ? "選擇…" : "更換…", () => Setup.Open(Setup.Stage.Place))));
        }).Follow(card => // 打開這一頁，或背景服務恢復連線時查一次
        {
            if (Service.Offline is null && !connected) _ = BackupPlace.Refresh();
            connected = Service.Offline is null;
        });
    }

    private static UIElement Restore() => Kit.Card("從備份拿回來", "人物、語音助教的設定和紀錄，還有自己寫的 skill、全域 CLAUDE.md 和 Claude 的記憶。會先列出來給你看，原本的會另外留一份。", null,
        new Live(() => new { Setup.Step, Setup.Waiting }, () => Kit.Row(10,
            Kit.Button("看看有什麼可以拿回來…", () => { Setup.Open(Setup.Stage.Listing); Ui.Run(Setup.List); }).With(b => b.IsEnabled = Setup.Step is not (Setup.Stage.Working or Setup.Stage.Connecting or Setup.Stage.Restoring)),
            Setup.Waiting ? Kit.Button("設定語音助教…", Setup.Open) : null)),
        new Live(() => Directory.Exists(Store.Replaced), () => Replaced(Store.Replaced)));

    internal static UIElement? Replaced(string folder) => !Directory.Exists(folder) ? null
        : Kit.Item("換掉之前的舊檔案，確定不需要可以自己刪。", Kit.Button("打開資料夾", () => Ui.Browse(folder)));

    /// <summary>移除資料之後，從備份也拿不回來的。</summary>
    private static string Lost()
    {
        var parts = new List<string>();
        if (Modeling.State?.Backup.Pending is { Length: > 0 } pending) parts.Add($"還沒備份：{string.Join("、", pending)}。");
        if (Service.State?.Features.FirstOrDefault(f => f.Key == "records_backup")?.On != true) parts.Add("交接紀錄、待辦和用量紀錄沒有備份（總覽的「備份交接與用量紀錄」是關的）。");
        return string.Join("\n", parts);
    }

    private static UIElement Remove() => Kit.Card("從這台電腦移除", "拿掉 Claude Code 裡的 skill 和 hook、背景服務和排程，再解除安裝這個 App。金鑰會留著。", null,
        Kit.Danger("移除語音助教…", () => Dashboard.Ask("移除語音助教？", Lost() is { Length: > 0 } lost ? lost : "人物、設定和紀錄都備份好了，重新安裝之後可以拿回來。",
            ("移除，資料留著", true, () => Setup.Remove(false)), ("移除，資料也移到資源回收筒", true, () => Setup.Remove(true)))).Left().Unless(() => Modeling.State is null),
        new Live(Lost, () => Lost() is { Length: > 0 } lost ? Kit.Callout(lost).Ink("Warn") : null),
        Kit.Callout("用 GitHub 登入過的話，登入會留在這台電腦上。不要的話，到 GitHub 設定的「Authorized OAuth Apps」撤銷「GitHub CLI」；其他電腦上用它登入的，可能也要重新登入。").Muted(),
        Kit.Words("打開 GitHub 的設定", () => Ui.Browse("https://github.com/settings/applications")));
}

/// <summary>選專案放在哪個資料夾；設定頁和第一次設定共用。</summary>
static class CodebasePicker
{
    public static UIElement Build() => new Live(() => Service.State?.Codebase, () => Service.State?.Codebase is not { } folder ? null : Kit.Column(8,
        Kit.Item(Kit.Text(folder.Path).One().Tip(folder.Path), Kit.Button("選擇…", () => Choose(folder))),
        folder.Exists ? null : Kit.Callout("這個資料夾還不存在，請選一個。").Ink("Warn")));

    private static void Choose(ServerState.Folder now)
    {
        var dialog = new OpenFolderDialog { Title = "你的專案都放在哪個資料夾？", InitialDirectory = now.Exists ? now.Path : Store.Home };
        // 設定視窗浮在最上層，選擇的視窗要跟著它，才不會被蓋住
        var owner = Application.Current.Windows.OfType<Window>().FirstOrDefault(w => w.IsActive);
        if (dialog.ShowDialog(owner) == true) Ui.Run(() => Service.Act("/api/codebase", new { path = dialog.FolderName }));
    }
}

/// <summary>選顏色：上面一塊調深淺和鮮豔，中間一條調色相，下面可以直接打色碼。</summary>
static class ColorPicker
{
    private const double Wide = 232, High = 140;

    public static void Open(UIElement owner, string name, Func<uint> get, Action<uint> set)
    {
        var (hue, vivid, bright) = Split(get());
        var typing = false;
        var pure = new SolidColorBrush();
        var dot = new System.Windows.Shapes.Ellipse { Width = 16, Height = 16, Stroke = Brushes.White, StrokeThickness = 2.5, IsHitTestVisible = false, Effect = new System.Windows.Media.Effects.DropShadowEffect { BlurRadius = 4, ShadowDepth = 0, Opacity = 0.5 } };
        var bar = new Border { Width = 10, Height = 22, CornerRadius = new(5), BorderBrush = Brushes.White, BorderThickness = new(2.5), IsHitTestVisible = false, Effect = new System.Windows.Media.Effects.DropShadowEffect { BlurRadius = 4, ShadowDepth = 0, Opacity = 0.5 } };
        var code = Kit.Field("#RRGGBB").Named($"{name}的色碼");

        void Place()
        {
            pure.Color = Tone.Color(Join(hue, 1, 1));
            Canvas.SetLeft(dot, vivid * Wide - 8);
            Canvas.SetTop(dot, (1 - bright) * High - 8);
            Canvas.SetLeft(bar, hue / 360 * Wide - 5);
            typing = true;
            if (!code.IsKeyboardFocused) code.Text = $"#{Join(hue, vivid, bright):X6}";
            typing = false;
        }

        void Move()
        {
            Place();
            set(Join(hue, vivid, bright));
        }

        var square = new Canvas { Width = Wide, Height = High, Background = pure, ClipToBounds = false, Cursor = Cursors.Cross };
        Rectangle Cover(Brush brush) => new() { Width = Wide, Height = High, Fill = brush, IsHitTestVisible = false };
        square.Sized<Canvas>([
            Cover(new LinearGradientBrush(Colors.White, Color.FromArgb(0, 255, 255, 255), 0)), Cover(new LinearGradientBrush(Color.FromArgb(0, 0, 0, 0), Colors.Black, 90)), dot]);
        var rainbow = new Canvas { Width = Wide, Height = 14, Cursor = Cursors.SizeWE, Background = new LinearGradientBrush([.. Enumerable.Range(0, 7).Select(i => new GradientStop(Tone.Color(Join(i * 60 % 360, 1, 1)), i / 6.0))], 0) };
        Canvas.SetTop(bar, -4);
        rainbow.Children.Add(bar);
        Drag(square, at => { (vivid, bright) = (Math.Clamp(at.X / Wide, 0, 1), 1 - Math.Clamp(at.Y / High, 0, 1)); Move(); });
        Drag(rainbow, at => { hue = Math.Clamp(at.X / Wide, 0, 0.9999) * 360; Move(); });
        code.TextChanged += (_, _) =>
        {
            var text = code.Text.Trim().TrimStart('#');
            if (typing || text.Length != 6 || !uint.TryParse(text, NumberStyles.HexNumber, CultureInfo.InvariantCulture, out var value)) return;
            (hue, vivid, bright) = Split(value);
            Move();
        };
        Place();

        var card = Kit.Surface(Kit.Column(14, Kit.Text(name, 13, true), square, rainbow, code), 16).Space(16, 8, 16, 22);
        var popup = new Popup { Child = card, PlacementTarget = owner, Placement = PlacementMode.Bottom, StaysOpen = false, AllowsTransparency = true, HorizontalOffset = -16 };
        TextElementFont(card);
        popup.IsOpen = true;
    }

    private static void TextElementFont(FrameworkElement element)
    {
        element.SetValue(System.Windows.Documents.TextElement.FontFamilyProperty, new FontFamily(Kit.Letters));
        element.Ink("Text");
    }

    private static void Drag(Canvas area, Action<Point> move)
    {
        area.MouseLeftButtonDown += (_, e) => { area.CaptureMouse(); move(e.GetPosition(area)); e.Handled = true; };
        area.MouseMove += (_, e) => { if (area.IsMouseCaptured) move(e.GetPosition(area)); };
        area.MouseLeftButtonUp += (_, _) => area.ReleaseMouseCapture();
    }

    internal static (double Hue, double Vivid, double Bright) Split(uint value)
    {
        var (r, g, b) = ((value >> 16 & 255) / 255.0, (value >> 8 & 255) / 255.0, (value & 255) / 255.0);
        var (most, least) = (Math.Max(r, Math.Max(g, b)), Math.Min(r, Math.Min(g, b)));
        var gap = most - least;
        var hue = gap == 0 ? 0 : most == r ? 60 * ((g - b) / gap % 6) : most == g ? 60 * ((b - r) / gap + 2) : 60 * ((r - g) / gap + 4);
        return (hue < 0 ? hue + 360 : hue, most == 0 ? 0 : gap / most, most);
    }

    internal static uint Join(double hue, double vivid, double bright)
    {
        double Part(double at)
        {
            var k = (at + hue / 60) % 6;
            return bright - bright * vivid * Math.Max(0, Math.Min(Math.Min(k, 4 - k), 1));
        }
        uint Byte(double part) => (uint)Math.Round(part * 255, MidpointRounding.AwayFromZero);
        return Byte(Part(5)) << 16 | Byte(Part(3)) << 8 | Byte(Part(1));
    }
}
