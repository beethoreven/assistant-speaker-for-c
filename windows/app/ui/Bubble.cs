// 人物旁邊的對話框：輸入要對 Claude 說的話，或回答 Claude 的問題。對應 ui/Bubble.swift。
// Claude 說的話不放在這裡，走字幕和聲音。
using System.Windows.Input;

namespace AssistantSpeakerForCDesktop;

sealed class Bubble : Floating
{
    private const double Wide = 330, Rim = 16; // 四周留給陰影的空間

    public Bubble(nint owner) : base(owner, still: false)
    {
        (Width, SizeToContent) = (Wide + Rim * 2, SizeToContent.Height);
        TextOptions.SetTextFormattingMode(this, TextFormattingMode.Display);
        var line = Kit.Line();
        Content = Kit.Surface(Kit.Column(12,
            new Live(() => Talk.Ask?.Id, () => Talk.Ask is { } ask ? AskView.Build(ask) : null), // 同一題不重畫：選好的、打到一半的字才不會不見
            ((FrameworkElement)line).Follow(l => l.Visibility = Talk.Ask is not null && Talk.Open ? Visibility.Visible : Visibility.Collapsed),
            ChatView.Build().Follow(c => c.Visibility = Talk.Open ? Visibility.Visible : Visibility.Collapsed)), 14).Space(Rim, Rim, Rim, Rim);
        PreviewKeyDown += (_, e) =>
        {
            if (e.Key != Key.Escape || !Talk.Open) return;
            e.Handled = true;
            App.Stage.CloseChat();
        };
    }

    /// <summary>typing：使用者自己點開的才接手鍵盤；自己跳出來的（Claude 在問問題）不能搶走正在打的字。</summary>
    public void Appear(bool show, bool typing)
    {
        if (!show)
        {
            if (IsVisible) Hide();
            return;
        }
        if (!IsVisible) Show();
        if (typing) Activate();
    }

    /// <summary>放在人物的左上方；左邊放不下就換到右邊。</summary>
    public void Place(Box person, Box screen, double scale)
    {
        if (!IsVisible) return;
        var (rim, edge) = ((int)(Rim * scale), (int)(6 * scale));
        var (wide, high) = ((int)(Wide * scale), (int)(ActualHeight * scale) - rim * 2);
        var x = person.Left - wide + (int)(2 * scale); // 不蓋住角落的按鈕
        if (x < screen.Left + edge) x = Math.Min(person.Right - (int)(2 * scale), screen.Right - wide - edge);
        var y = Math.Clamp(person.Top, screen.Top + edge, Math.Max(screen.Bottom - high - edge, screen.Top + edge));
        Move(x - rim, y - rim);
    }
}

// MARK: - 回答 Claude

static class AskView
{
    public static UIElement Build(AskItem ask)
    {
        var (icon, title) = ask.Kind switch
        {
            "question" => (Sign.Question, "Claude 想問你"),
            "plan" => (Sign.Tasks, "Claude 的計畫"),
            _ => (Sign.Lock, $"Claude 想用 {ask.Tool}"),
        };
        var head = Kit.Row(9, Kit.Glyph(icon, 16, "Shade").Top().Space(0, 3, 0, 0),
            Kit.Column(1, Kit.Head(title), Kit.Caption(string.Join("　", new[] { ask.Title, ask.Folder }.Where(t => t.Length > 0))).Muted().One()).Fill(),
            Kit.Mark(Sign.Close, "收起來", () => App.Dismiss(ask.Id), 11).Top());

        // 剛跳出來的瞬間不能按：免得使用者正要點別的地方，剛好按到「允許」
        var ready = false;
        var body = ask.Kind == "question" ? Questions(ask, () => ready) : Permission(ask, () => ready);
        _ = Wait();
        return Kit.Column(10, head, body);

        async Task Wait()
        {
            await Task.Delay(700);
            ready = true;
            Ui.Refresh();
        }
    }

    private static ScrollViewer Scroll(UIElement content, double most) => new() { Content = content, MaxHeight = most, VerticalScrollBarVisibility = ScrollBarVisibility.Auto, Focusable = false };

    private static UIElement Permission(AskItem ask, Func<bool> ready)
    {
        var message = Kit.Field("拒絕時想告訴 Claude 的話（可以不填）");
        void Reply(bool allow) => App.Answer(ask.Id, new(allow, [], message.Text));
        // 說明不會執行，跟指令分開放，最多三行。有說明的時候指令那一塊矮一點，加起來一樣高：小螢幕上按鈕才不會跑出去
        var whole = new Whole(Kit.Copyable(ask.Detail, 12.5, ask.Kind != "plan"), ask.Note.Length > 0 ? 196 : 260);
        return Kit.Column(10,
            whole.View,
            ask.Note.Length > 0 ? Kit.Caption($"說明：{ask.Note}").Lines(3).Muted().Tip(ask.Note) : null,
            message,
            Kit.Row(8, Kit.Button("拒絕", () => Reply(false)).Unless(() => !ready()), Kit.Spacer(),
                Kit.Main(ask.Kind == "plan" ? "同意這個計畫" : "允許這一次", () => Reply(true)).Unless(() => !ready() || !whole.Seen)));
    }

    /// <summary>要使用者允許的內容。放不下的要捲到最底才算看過（Seen），在那之前下緣一直寫著還有多少：只有一條細細的捲軸，看起來會像已經是全部。</summary>
    internal sealed class Whole
    {
        private const double Line = 17;
        private int left;

        /// <summary>看到最底過一次。沒看完就不能允許：還沒看到的也會一起執行。</summary>
        public bool Seen { get; private set; }
        public UIElement View { get; }

        /// <param name="most">最高多高，放不下的要捲動。</param>
        public Whole(UIElement content, double most)
        {
            var scroll = Scroll(content, most);
            scroll.ScrollChanged += (_, e) =>
            {
                // 裡面的文字框也有自己的捲動區，它的消息會傳上來，那時候這裡的高度可能還沒算好（都是 0），不能當成看完了
                if (e.OriginalSource != scroll || scroll.ExtentHeight <= 0) return;
                var below = scroll.ScrollableHeight - scroll.VerticalOffset;
                var (seen, lines) = (Seen || below < 4, (int)Math.Ceiling(below / Line));
                if ((seen, lines) == (Seen, left)) return;
                (Seen, left) = (seen, lines);
                Ui.Refresh();
            };
            var more = new Border
            {
                CornerRadius = new(0, 0, 10, 10), Padding = new(0, 5, 0, 5), VerticalAlignment = VerticalAlignment.Bottom, IsHitTestVisible = false, Background = Tone.Brush(0xA85500),
                Child = Kit.Say(() => $"↓ 下面大約還有 {left} 行，捲到最底才能允許", 12).With(t => { t.Foreground = Brushes.White; t.HorizontalAlignment = HorizontalAlignment.Center; }),
            }.Follow(b => b.Visibility = Seen || left == 0 ? Visibility.Collapsed : Visibility.Visible);
            View = new Grid().Sized([new Border { CornerRadius = new(10), Padding = new(10, 8, 4, 8), Child = scroll }.Use(Border.BackgroundProperty, "FieldBack"), more]);
        }
    }

    private static UIElement Questions(AskItem ask, Func<bool> ready)
    {
        var parts = ask.Questions.Select(quiz => new Part(quiz)).ToArray();
        return Kit.Column(10, Scroll(Kit.Column(16, [.. parts.Select(p => p.View)]), 420),
            Kit.Row(8, Kit.Spacer(), Kit.Main("送出", () => App.Answer(ask.Id, new(true, parts.DistinctBy(p => p.Quiz.Question).ToDictionary(p => p.Quiz.Question, p => p.Reply), "")))
                .Unless(() => !ready() || parts.Any(p => p.Reply.Length == 0))));
    }

    /// <summary>一個題目：選項加上自己打的。單選時兩邊只能留一個。</summary>
    private sealed class Part
    {
        private readonly HashSet<string> picked = [];
        private readonly TextBox own = Kit.Field("或自己打");
        public AskItem.Quiz Quiz { get; }
        public UIElement View { get; }

        public string Reply => string.Join(", ", (Quiz.Options ?? []).Select(o => o.Label).Where(picked.Contains).Append(own.Text.Trim()).Where(t => t.Length > 0));

        public Part(AskItem.Quiz quiz)
        {
            Quiz = quiz;
            var several = quiz.MultiSelect == true;
            own.TextChanged += (_, _) =>
            {
                if (own.Text.Length > 0 && !several) picked.Clear();
                Ui.Refresh();
            };
            View = Kit.Column(7, [Kit.Callout(quiz.Question).With(t => t.FontWeight = FontWeights.SemiBold), .. (quiz.Options ?? []).Select(option => Option(option, several)), own]);
        }

        private Button Option(AskItem.Option option, bool several)
        {
            var mark = new Live(() => picked.Contains(option.Label), () =>
            {
                var on = picked.Contains(option.Label);
                return new Border
                {
                    Width = 16, Height = 16, CornerRadius = new(several ? 4 : 8), BorderThickness = new(on ? 0 : 1.6),
                    Child = !on ? null : several ? Kit.Glyph(Sign.Check, 10, "OnAccent") : new Border { Width = 6, Height = 6, CornerRadius = new(3) }.Use(Border.BackgroundProperty, "OnAccent"),
                }.Use(Border.BorderBrushProperty, "Muted").With(b => { if (on) b.Use(Border.BackgroundProperty, "Accent"); });
            });
            var row = new Border
            {
                CornerRadius = new(9), Padding = new(9, 8, 9, 9),
                Child = Kit.Row(9, mark.Top().Space(0, 2, 0, 0), Kit.Column(2, Kit.Callout(option.Label), string.IsNullOrEmpty(option.Description) ? null : Kit.Caption(option.Description).Muted()).Fill()),
            }.Follow(b => b.SetResourceReference(Border.BackgroundProperty, picked.Contains(option.Label) ? "ShadeSoft" : "FieldBack"));
            return Kit.Plain(row, () =>
            {
                if (several)
                {
                    if (!picked.Remove(option.Label)) picked.Add(option.Label);
                }
                else
                {
                    own.Text = "";
                    picked.Clear();
                    picked.Add(option.Label);
                }
                Ui.Refresh();
            }).Named(option.Label);
        }
    }
}
