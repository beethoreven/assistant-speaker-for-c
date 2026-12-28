// 人物下面的跑馬燈字幕：說到哪裡，字就捲到哪裡。對應 ui/Caption.swift。
//
// 捲動交給系統的動畫，一段話只設定一次，不會每一格都重算。
using System.Windows.Documents;
using System.Windows.Media.Animation;

namespace AssistantSpeakerForCDesktop;

sealed class Caption : Floating
{
    private const double Widest = 380, High = 34, Side = 16, Size = 15;
    /// <summary>沒有聲音時的閱讀速度（每秒幾個字）。</summary>
    private const double Reading = 6.5;

    private readonly TextBlock text = new() { FontSize = Size, FontWeight = FontWeights.SemiBold, Foreground = Brushes.White, RenderTransform = new TranslateTransform() };
    private readonly Border pill;
    /// <summary>正在顯示的這段：寬度改變時要從同一個地方接著捲。</summary>
    private (string Words, double Seconds, DateTime Since)? current;
    private int turn;

    public Caption(nint owner) : base(owner, still: true, through: true)
    {
        (Width, Height, Opacity) = (Widest, High, 0);
        // 兩端淡出，字像是從邊緣滑進來
        var edges = new LinearGradientBrush { StartPoint = new(0, 0.5), EndPoint = new(1, 0.5) };
        foreach (var (at, alpha) in new[] { (0.0, 0.0), (0.04, 1), (0.96, 1), (1, 0) }) edges.GradientStops.Add(new(Color.FromScRgb((float)alpha, 0, 0, 0), at));
        var window = new Canvas { ClipToBounds = true, Margin = new(Side, 0, Side, 0), OpacityMask = Tone.Fixed(edges) };
        window.Children.Add(text);
        pill = new() { Background = Tone.Brush(0, 0.68), CornerRadius = new(High / 2), Child = window };
        Content = pill;
    }

    private double Room => Width - Side * 2;

    /// <summary>永遠對準人物的正中間；靠近螢幕邊緣時縮短，不往旁邊移。</summary>
    public void Place(Box person, Box screen, double scale)
    {
        var room = 2 * Math.Min(person.Middle - screen.Left, screen.Right - person.Middle) / scale - 12;
        var wide = Math.Floor(Math.Min(Math.Max(room, person.Width / scale), Widest));
        var (tall, gap) = ((int)(High * scale), (int)(2 * scale));
        var below = person.Bottom + gap;
        if (below + tall > screen.Bottom - gap) below = Math.Min(person.Bottom, screen.Bottom) - tall - gap * 2;
        Move(person.Middle - (int)(wide * scale / 2), below);
        if (wide == Width) return;
        Width = wide;
        if (current is { } now) Show(now.Words, now.Seconds, now.Since);
    }

    /// <summary>跟著聲音走：seconds 是這段聲音的長度。</summary>
    public void Say(string words, double seconds)
    {
        turn++;
        Show(words, seconds, DateTime.UtcNow);
    }

    /// <summary>沒有聲音時，照閱讀速度一句一句顯示。</summary>
    public async void Read(string words)
    {
        var mine = ++turn;
        foreach (var sentence in Sentences(words))
        {
            var seconds = Math.Max(1.6, sentence.Length / Reading);
            Show(sentence, seconds, DateTime.UtcNow);
            await Task.Delay(TimeSpan.FromSeconds(seconds + 0.5));
            if (mine != turn) return;
        }
        Quiet();
    }

    public async void Quiet()
    {
        var mine = ++turn;
        await Task.Delay(1200);
        if (mine != turn) return;
        current = null;
        Fade(0);
    }

    private void Fade(double to) => BeginAnimation(OpacityProperty, new DoubleAnimation(to, TimeSpan.FromSeconds(0.2)));

    private void Show(string words, double seconds, DateTime since)
    {
        var line = string.Join("　", words.Split(['\r', '\n'], StringSplitOptions.RemoveEmptyEntries)).Trim();
        if (line.Length == 0) return;
        current = (words, seconds, since);
        text.Text = line;
        text.Measure(new(double.PositiveInfinity, double.PositiveInfinity));
        text.Arrange(new(text.DesiredSize));
        var length = text.DesiredSize.Width;
        System.Windows.Controls.Canvas.SetTop(text, Math.Round((High - text.DesiredSize.Height) / 2) - 1);
        var move = (TranslateTransform)text.RenderTransform;
        var start = length <= Room ? Math.Round((Room - length) / 2) : 8;
        move.BeginAnimation(TranslateTransform.XProperty, null);
        move.X = start;
        if (length > Room)
        {
            var scroll = new DoubleAnimationUsingKeyFrames { BeginTime = since - DateTime.UtcNow, Duration = TimeSpan.FromSeconds(seconds) };
            scroll.KeyFrames.Add(new LinearDoubleKeyFrame(start, KeyTime.FromPercent(0)));
            foreach (var (share, at) in Beats(line).Zip(Offsets(line.Length))) scroll.KeyFrames.Add(new LinearDoubleKeyFrame(Math.Min(start, Math.Max(Room - length - 8, Room / 2 - at)), KeyTime.FromPercent(share)));
            Timeline.SetDesiredFrameRate(scroll, 30);
            move.BeginAnimation(TranslateTransform.XProperty, scroll);
        }
        Fade(1);
    }

    /// <summary>每個字的右邊在整行的哪裡。</summary>
    private IEnumerable<double> Offsets(int count)
    {
        var begin = text.ContentStart.GetInsertionPosition(LogicalDirection.Forward);
        var last = 0.0;
        for (var index = 1; index <= count; index++)
        {
            // 表情符號這種由兩個字元組成的，中間那一格問不到，沿用前一個
            if (begin.GetPositionAtOffset(index) is { } at && at.GetCharacterRect(LogicalDirection.Backward) is { IsEmpty: false } box) last = Math.Max(last, box.Left);
            yield return last;
        }
    }

    // ---- 說到第幾個字 ----

    /// <summary>每個字大約要念多久：一個中文字算 1，英文字母比較短，標點是停頓。</summary>
    private static double Weight(char letter) => letter switch
    {
        '。' or '！' or '？' or '!' or '?' or '；' or ';' or '：' or ':' => 1.6,
        '，' or '、' or ',' => 0.9,
        _ when char.IsWhiteSpace(letter) || char.IsPunctuation(letter) => 0.25,
        _ when char.IsAsciiDigit(letter) => 0.8,
        _ when char.IsAscii(letter) => 0.36,
        _ => 1,
    };

    /// <summary>念完每個字時，過了這段話的幾成。</summary>
    internal static IEnumerable<double> Beats(string line)
    {
        var total = Math.Max(line.Sum(Weight), 0.001);
        var sum = 0.0;
        return line.Select(letter => Math.Min((sum += Weight(letter)) / total, 1));
    }

    internal static IEnumerable<string> Sentences(string words)
    {
        var now = new System.Text.StringBuilder();
        foreach (var letter in words)
        {
            now.Append(letter);
            if (letter is not ('\n' or '\r' or '。' or '！' or '？' or '!' or '?') && now.Length < 80) continue;
            if (now.ToString().Trim() is { Length: > 0 } sentence) yield return sentence;
            now.Clear();
        }
        if (now.ToString().Trim() is { Length: > 0 } rest) yield return rest;
    }
}
