// 控制台的風格。範本、配色和計算方式照 ui/Theme.swift，改的時候兩邊一起改：look.json 是共用的格式。
using System.Text.Json;
using System.Windows.Media.Effects;

namespace AssistantSpeakerForCDesktop;

/// <summary>使用者可以自己調的五個顏色，其他的都從這裡算出來。</summary>
record Palette(uint Main, uint Second, uint Background, uint Card, uint Text)
{
    public static readonly (string Name, string Use, Func<Palette, uint> Get, Func<Palette, uint, Palette> Set)[] Parts =
    [
        ("主色", "按鈕、開關", p => p.Main, (p, v) => p with { Main = v }),
        ("副色", "漸層尾端", p => p.Second, (p, v) => p with { Second = v }),
        ("背景", "最底下", p => p.Background, (p, v) => p with { Background = v }),
        ("卡片", "卡片和側欄", p => p.Card, (p, v) => p with { Card = v }),
        ("文字", "字的顏色", p => p.Text, (p, v) => p with { Text = v }),
    ];

    /// <summary>字疊在卡片上看不看得清楚。4.5 是一般內文的標準，大字和粗字 3 就夠。</summary>
    public bool Readable => Tone.Contrast(Text, Card) >= 4 && Tone.Contrast(Text, Background) >= 4;
}

/// <summary>顏色的計算。</summary>
static class Tone
{
    private static double[] Parts(uint value) => [(value >> 16 & 255) / 255.0, (value >> 8 & 255) / 255.0, (value & 255) / 255.0];

    private static uint Join(IEnumerable<double> parts) => parts.Aggregate(0u, (sum, part) => sum << 8 | (uint)Math.Round(part * 255, MidpointRounding.AwayFromZero));

    public static Color Color(uint value, double opacity = 1) =>
        System.Windows.Media.Color.FromArgb((byte)Math.Round(opacity * 255), (byte)(value >> 16), (byte)(value >> 8), (byte)value);

    public static uint Value(Color color) => (uint)(color.R << 16 | color.G << 8 | color.B);

    /// <summary>從 a 往 b 靠近多少。</summary>
    public static uint Mix(uint a, uint b, double share) => Join(Parts(a).Zip(Parts(b), (x, y) => x + (y - x) * share));

    public static double Light(uint value)
    {
        var linear = Parts(value).Select(p => p <= 0.04045 ? p / 12.92 : Math.Pow((p + 0.055) / 1.055, 2.4)).ToArray();
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2];
    }

    public static double Contrast(uint a, uint b)
    {
        var (high, low) = (Math.Max(Light(a), Light(b)), Math.Min(Light(a), Light(b)));
        return (high + 0.05) / (low + 0.05);
    }

    public static Brush Brush(uint value, double opacity = 1) => Fixed(new SolidColorBrush(Color(value, opacity)));

    public static T Fixed<T>(T item) where T : Freezable
    {
        item.Freeze();
        return item;
    }
}

/// <summary>圓角、陰影、框線和光暈是範本的特色，自己配色時沿用。</summary>
record Theme(string Id, string Name, Palette Palette, double Radius, double ShadowRadius, double Shadow, double Edge, double Glow)
{
    public const string Custom = "custom";

    public static readonly Theme[] All =
    [
        new("soft", "柔光", new(0x868CFF, 0x4318FF, 0xF1F4FE, 0xFFFFFF, 0x1B254B), 20, 18, 0.13, 0, 0),
        new("night", "深夜", new(0x9F87FF, 0x5B34FF, 0x0B1437, 0x111C44, 0xFFFFFF), 20, 14, 0.25, 0.05, 0),
        new("plain", "極簡", new(0x18181B, 0x18181B, 0xFFFFFF, 0xFFFFFF, 0x09090B), 12, 3, 0.05, 0.11, 0),
        new("energy", "能量", new(0x5CE1FF, 0x1D7BF0, 0x060E1C, 0x0B1830, 0xE8F7FF), 14, 16, 0.2, 0.22, 0.55),
    ];

    public Theme Recolored(Palette palette) => this with { Id = Custom, Name = "自訂", Palette = palette };

    // 以下都從五個顏色算出來
    public bool Dark => Tone.Light(Palette.Card) < 0.35;
    public uint Sidebar => Tone.Mix(Palette.Card, Palette.Text, Edge > 0.1 && !Dark ? 0.02 : 0);
    /// <summary>次要的字：往卡片的顏色淡掉，再帶一點主色。</summary>
    public uint Muted => Tone.Mix(Tone.Mix(Palette.Text, Palette.Card, 0.42), Palette.Main, 0.10);
    public uint Track => Tone.Mix(Tone.Mix(Palette.Card, Palette.Text, 0.10), Palette.Main, 0.06);
    public Brush Border => Tone.Brush(Glow > 0 ? Palette.Main : Palette.Text, Edge);
    /// <summary>疊在主色上面的字：主色夠深用白的，太亮就用深色的。</summary>
    public uint OnAccent => Tone.Contrast(0xFFFFFF, Tone.Mix(Palette.Main, Palette.Second, 0.6)) >= 3 ? 0xFFFFFFu : 0x03101Fu;
    public Brush Gradient => Tone.Fixed(new LinearGradientBrush(Tone.Color(Palette.Main), Tone.Color(Palette.Second), new Point(0, 0), new Point(1, 1)));

    /// <summary>畫面上用得到的筆刷和外形，名稱就是 Styles.xaml 和 Kit 用的那些。</summary>
    public Dictionary<string, object> Resources()
    {
        var shade = Dark ? Palette.Main : Palette.Second;
        var small = Math.Min(Radius, 12);
        // 提醒用的顏色：深色背景要亮一點，淺色背景要深一點才看得清楚
        var (warn, good, bad) = Dark ? (0xFFB340u, 0x4ADE80u, 0xFF7070u) : (0xC2640Au, 0x1B8A43u, 0xD5322Du);
        return new()
        {
            ["Text"] = Tone.Brush(Palette.Text),
            ["Muted"] = Tone.Brush(Muted),
            ["Card"] = Tone.Brush(Palette.Card),
            ["Sidebar"] = Tone.Brush(Sidebar),
            ["Page"] = Tone.Fixed(new LinearGradientBrush(Tone.Color(Palette.Background), Tone.Color(Tone.Mix(Palette.Background, Palette.Main, 0.035)), 90)),
            ["Track"] = Tone.Brush(Track),
            ["Quiet"] = Tone.Brush(Track, Dark ? 0.9 : 0.75),
            ["FieldBack"] = Tone.Brush(Track, Dark ? 0.6 : 0.45),
            ["Border"] = Border,
            ["PopupBorder"] = Tone.Brush(Palette.Text, Dark ? 0.14 : 0.10),
            ["Accent"] = Gradient,
            ["OnAccent"] = Tone.Brush(OnAccent),
            ["Shade"] = Tone.Brush(shade),
            ["ShadeSoft"] = Tone.Brush(shade, 0.14),
            ["Line"] = Tone.Brush(Dark ? 0xFFFFFFu : 0u, 0.065),
            ["Hover"] = Tone.Brush(Dark ? 0xFFFFFFu : 0u, Dark ? 0.08 : 0.045),
            ["Warn"] = Tone.Brush(warn),
            ["WarnSoft"] = Tone.Brush(0xFF9500, 0.14),
            ["Good"] = Tone.Brush(good),
            ["Bad"] = Tone.Brush(bad),
            ["BadSoft"] = Tone.Brush(0xFF3B30, 0.12),
            ["Radius"] = new CornerRadius(Radius),
            ["SmallRadius"] = new CornerRadius(small),
            // SwiftUI 的陰影半徑大約是這裡的一半
            ["CardShadow"] = Tone.Fixed(new DropShadowEffect
            {
                Color = Dark ? Colors.Black : Tone.Color(Tone.Mix(Palette.Text, Palette.Main, 0.4)),
                Opacity = Shadow, BlurRadius = ShadowRadius * 2, ShadowDepth = 4, Direction = 270,
            }),
            ["Halo"] = Tone.Fixed(new DropShadowEffect { Color = Tone.Color(Palette.Main), Opacity = Glow, BlurRadius = Glow > 0 ? 14 : 0, ShadowDepth = 0 }),
        };
    }
}

/// <summary>目前用的風格。跟其他設定一起放在狀態資料夾，才能一起備份。</summary>
static class Look
{
    private record Saved(string Chosen, string? Base = null, Palette? Palette = null);

    private static readonly JsonSerializerOptions Format = new() { PropertyNamingPolicy = JsonNamingPolicy.CamelCase };
    private static string Place => Path.Combine(Store.Folder, "look.json");
    private static Saved saved = new("");

    public static Theme Theme { get; private set; } = Theme.All[0];
    /// <summary>使用者自己配的；換回範本時還留著。</summary>
    public static Theme? Own { get; private set; }

    private static Theme Template(string? id) => Theme.All.FirstOrDefault(t => t.Id == id) ?? Theme.All[0];
    private static Theme Base => Template(Theme.Id == Theme.Custom ? saved.Base : Theme.Id);

    /// <summary>讀設定檔並換上。讀不懂就用第一個範本，不能因為外觀的檔案壞掉就打不開。</summary>
    public static void Reload()
    {
        try
        {
            saved = JsonSerializer.Deserialize<Saved>(File.ReadAllText(Place), Format) ?? new("");
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException)
        {
            saved = new("");
        }
        Own = saved.Palette is { } palette ? Template(saved.Base).Recolored(palette) : null;
        Theme = saved.Chosen == Theme.Custom && Own is { } own ? own : Template(saved.Chosen);
        Apply();
    }

#if DEBUG
    /// <summary>截圖用：換上但不存檔。</summary>
    public static void Try(Theme theme)
    {
        Theme = theme;
        Apply();
    }
#endif

    public static void Choose(Theme theme)
    {
        Theme = theme;
        saved = saved with { Chosen = theme.Id };
        Save();
    }

    /// <summary>改其中一個顏色：從目前看到的樣子改起，存成自訂。</summary>
    public static void Change(Func<Palette, uint, Palette> set, uint value)
    {
        var palette = set(Theme.Palette, value);
        if (palette == Theme.Palette) return;
        var from = Base;
        Own = Theme = from.Recolored(palette);
        saved = new(Theme.Custom, from.Id, palette);
        Save();
    }

    /// <summary>自訂的配色回到原本範本的顏色。</summary>
    public static void Reset() => Choose(Base);

    private static void Save()
    {
        Apply(); // 先換上：存不進去時，畫面還是使用者選的樣子
        Store.Write(Place, JsonSerializer.Serialize(saved, Format));
    }

    private static void Apply()
    {
        if (Application.Current is not { } app) return;
        foreach (var (name, value) in Theme.Resources()) app.Resources[name] = value;
        Ui.Refresh();
    }
}
