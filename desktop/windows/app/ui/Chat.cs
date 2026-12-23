// 對 Claude 說話：先選分類，再選開新對話或既有的對話，最後輸入。對應 ui/Chat.swift。
using System.Globalization;
using System.Windows.Input;

namespace AssistantArthurDesktop;

/// <summary>Folder 是新對話開在哪裡；不能開新對話的分類是 null。</summary>
record Category(string Id, string Name, string Icon, Conversation[] Conversations, string? Folder);

/// <summary>走到哪一步。From 是從哪個分類進來的。</summary>
abstract record Place
{
    public sealed record Categories : Place;
    public sealed record Inside(string Category) : Place;
    public sealed record Fresh(string Folder, string From) : Place;
    public sealed record Existing(string Session, string From) : Place;
}

static class Talk
{
    public static bool Open;
    public static AskItem? Ask;
    public static string Text = "", Note = "";
    private static Place place = new Place.Categories();
    private static string? sent;
    /// <summary>Claude Code 已經信任的資料夾；新對話只能開在這些地方。</summary>
    public static HashSet<string> Trusted { get; private set; } = [];

    public static Place Where
    {
        get => place;
        set
        {
            (place, Note) = (value, "");
            Ui.Refresh();
        }
    }

    /// <summary>每次打開都重新讀，清單永遠是最新的。</summary>
    public static void Prepare()
    {
        Note = "";
        Trusted = Conversations.Trusted(Store.Home);
        App.Browse();
    }

    // ---- 清單 ----

    private static readonly StringComparer Order = StringComparer.Create(CultureInfo.GetCultureInfo("zh-TW"), CompareOptions.IgnoreCase | CompareOptions.NumericOrdering);

    public static List<Category> Categories()
    {
        var folders = App.Library.Where(c => c.Folder.Length > 0).Select(c => c.Folder).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
        folders.AddRange(Trusted.Except(folders, StringComparer.OrdinalIgnoreCase).Order(Order));
        var found = new List<Category>();
        if (App.Library.Where(c => c.Starred).ToArray() is { Length: > 0 } starred) found.Add(new("starred", "釘選", Sign.Pin, starred, null));
        found.AddRange(folders.Select(f => new Category(f, Path.GetFileName(f), Sign.Folder, [.. App.Library.Where(c => string.Equals(c.Folder, f, StringComparison.OrdinalIgnoreCase))], f)));
        if (App.Library.Where(c => c.Folder.Length == 0).ToArray() is { Length: > 0 } loose) found.Add(new("none", "未分類", Sign.Box, loose, null));
        return found;
    }

    public static Category? Find(string id) => Categories().Find(c => c.Id == id);

    // ---- 送出 ----

    /// <summary>朗讀關著時不會有聲音，不能說成會用說的。</summary>
    private static string How => Service.State?.Features.FirstOrDefault(f => f.Key == "speak")?.On == false ? "朗讀沒開，回覆只有字幕。" : "回覆會用說的。";

    public static void Send()
    {
        if (Text.Trim() is not { Length: > 0 } words) return;
        switch (place)
        {
            case Place.Fresh(var folder, _):
                (sent, Text, Note) = (words, "", $"正在開新對話，{How}");
                App.Start(folder, words);
                break;
            case Place.Existing(var session, _): // 先排進去，由主程式保管到確定送到為止
                (Text, Note) = ("", "");
                App.Say(session, words);
                break;
        }
        Ui.Refresh();
    }

    /// <summary>剛才送出的那句話真的開始了：之後就對著這個對話說。</summary>
    public static void Began(string session)
    {
        if (sent is null || place is not Place.Fresh(_, var from)) return;
        sent = null;
        Where = new Place.Existing(session, from);
        Note = $"新對話開始了，{How}";
    }

    /// <summary>沒送出去的話，還給使用者。</summary>
    public static void GiveBack(string words)
    {
        sent = null;
        if (Text.Length == 0) Text = words;
        Ui.Refresh();
    }
}

static class ChatView
{
    /// <summary>清單最多這麼高，超過就捲動。</summary>
    private const double Tallest = 330;

    public static FrameworkElement Build() => Kit.Column(10,
        new Live(() => new { App.State.Connected, place = Talk.Where.ToString() }, () => !App.State.Connected ? Connect() : Talk.Where switch
        {
            Place.Inside(var category) => List(category),
            Place.Fresh(var folder, var from) => Compose(null, folder, from),
            Place.Existing(var session, var from) => Compose(session, "", from),
            _ => Categories(),
        }),
        new Live(() => Talk.Note, () => Talk.Note.Length == 0 ? null : Kit.Caption(Talk.Note).Muted()));

    /// <summary>對話框上面那一排：回上一步、標題、收起來。</summary>
    private static UIElement Bar(Func<string> title, Func<string>? detail = null, Action? back = null, UIElement? badge = null) => Kit.Row(8,
        back is null ? null : Kit.Plain(Kit.Glyph(Sign.Back, 14, "Shade").With(g => g.Width = g.Height = 22).With(g => g.Padding = new(4)), back).Tip("回上一步").Named("回上一步"),
        Kit.Column(1, Kit.Row(7, Kit.Say(title, 15).One().With(t => t.FontWeight = FontWeights.SemiBold), badge),
            detail is null ? null : Kit.Say(detail, 12).Muted().One()).Fill(),
        Kit.Mark(Sign.Close, "收起來", () => App.Stage.CloseChat(), 11));

    private static Button Row(string icon, string title, string detail, Action act, params UIElement?[] trailing) => new Button
    {
        Style = (Style)Kit.Styles["RowButton"],
        Content = Kit.Row(9, [Kit.Glyph(icon, 15, "Shade").Wide(18), Kit.Column(1, Kit.Callout(title).One(), detail.Length == 0 ? null : Kit.Caption(detail).Muted().One()).Fill(), .. trailing]),
    }.Named(title).With(b => b.Click += (_, _) => act());

    private static ScrollViewer Scroll(IEnumerable<UIElement> rows) => new() { Content = Kit.Column(1, [.. rows]), MaxHeight = Tallest, VerticalScrollBarVisibility = ScrollBarVisibility.Auto, Focusable = false };

    // MARK: - 第一步：分類

    private static UIElement Categories()
    {
        // 有對話在等使用者或正在忙時，在分類上就看得到
        static string? Busiest(Category category) => category.Conversations.Select(c => App.Status(c.Id)).Where(s => s is "waiting" or "busy").Max(); // waiting 排在 busy 後面
        return Kit.Column(8, Bar(() => "要去哪個分類？"), new Live(() => Talk.Categories().Select(c => new { c.Id, c.Conversations.Length, status = Busiest(c) }), () => Scroll(Talk.Categories().Select(category =>
            Row(category.Icon, category.Name, "", () => Talk.Where = new Place.Inside(category.Id),
                Busiest(category) is { } status ? StatusDot.Build(status) : null, Kit.Caption($"{category.Conversations.Length}").Muted(), Kit.Glyph(Sign.Right, 9, "Muted"))))));
    }

    // MARK: - 第二步：開新對話或既有的對話

    private static UIElement List(string id) => Kit.Column(8, Bar(() => Talk.Find(id)?.Name ?? "分類", back: () => Talk.Where = new Place.Categories()),
        new Live(() => Talk.Find(id) is { } c ? new { c.Folder, trusted = c.Folder is not null && Talk.Trusted.Contains(c.Folder), all = c.Conversations.Select(l => new { l, status = App.Status(l.Id), waiting = Waiting(l.Id), ago = Show.Ago(l.Used / 1000.0) }) } : null, () =>
        {
            var category = Talk.Find(id);
            var rows = new List<UIElement>();
            if (category?.Folder is { } folder)
            {
                var trusted = Talk.Trusted.Contains(folder);
                rows.Add(Row(Sign.Add, "開新對話", trusted ? "" : "還沒被 Claude Code 信任，先在那裡用過一次 claude", () => Talk.Where = new Place.Fresh(folder, id)).With(r => r.IsEnabled = trusted));
                rows.Add(Kit.Line());
            }
            if (category?.Conversations is { Length: > 0 } all)
            {
                rows.Add(Scroll(all.Select(one =>
                {
                    var status = App.Status(one.Id);
                    return Row(one.Starred ? Sign.Pin : Sign.Message, one.Name, string.Join("　", new[] { Show.Ago(one.Used / 1000.0), StatusDot.Look(status).Text, Waiting(one.Id) }.Where(t => t.Length > 0)),
                        () => Talk.Where = new Place.Existing(one.Id, id), StatusDot.Build(status));
                })));
            }
            else
            {
                rows.Add(Kit.Callout("這裡還沒有對話。").Muted().Space(8, 0, 8, 0));
            }
            return Kit.Column(6, [.. rows]);
        }));

    /// <summary>這個對話還有幾句在排隊。</summary>
    private static string Waiting(string session) => App.State.Queue.Count(q => q.Session == session && q.State != Delivery.Delivered) is > 0 and var count ? $"{count} 句排隊中" : "";

    // MARK: - 第三步：說話

    private static UIElement Compose(string? session, string folder, string from)
    {
        var known = App.Library.Find(c => c.Id == session);
        var field = Kit.Field("要跟 Claude 說什麼？", Talk.Text, 6).With(f => f.MinLines = 1);
        field.TextChanged += (_, _) => { if (Talk.Text != field.Text) { Talk.Text = field.Text; Ui.Refresh(); } };
        field.Follow(f => { if (f.Text != Talk.Text) f.Text = Talk.Text; }); // 送出後清空，或把沒送出去的還回來
        field.Loaded += (_, _) => field.Focus();
        field.PreviewKeyDown += (_, e) =>
        {
            if (e.Key != Key.Enter || Keyboard.Modifiers.HasFlag(ModifierKeys.Shift)) return; // 選字時的 Enter 不是這個鍵；Shift＋Enter 換行
            e.Handled = true;
            Talk.Send();
        };
        var send = Kit.Plain(new Border { Width = 32, Height = 32, CornerRadius = new(16), Child = Kit.Glyph(Sign.Send, 14, "OnAccent") }.Use(Border.BackgroundProperty, "Accent"), Talk.Send)
            .Tip("送出").Named("送出").Unless(() => Talk.Text.Trim().Length == 0).With(b => b.VerticalAlignment = VerticalAlignment.Bottom);
        return Kit.Column(9,
            Bar(() => session is null ? "開新對話" : App.Name(session),
                () => session is null ? Path.GetFileName(folder) : string.Join("　", new[] { Path.GetFileName(known?.Folder ?? ""), StatusDot.Look(App.Status(session)).Text }.Where(t => t.Length > 0)),
                () => Talk.Where = new Place.Inside(from), WarningView.Build(session)),
            Kit.Row(8, field.Fill(), send),
            session is null ? null : Queue(session),
            session is null ? null : Kit.Words("在 Claude 裡打開", () => App.Reveal(session)));
    }

    /// <summary>送出去的每一句到哪裡了。還沒送到的一定留著，連 App 重開都在。</summary>
    private static UIElement Queue(string session)
    {
        Queued[] Items() => [.. App.State.Queue.Where(q => q.Session == session)];
        return new Live(Items, () =>
        {
            var items = Items();
            if (items.Length == 0) return null;
            var rows = items.TakeLast(6).Select(item =>
            {
                var (icon, color, label) = item.State switch
                {
                    Delivery.Delivered => (Sign.Done, "Good", "已送達"),
                    Delivery.Sending => (Sign.Send, "Shade", "正在送"),
                    _ when item.Problem.Length > 0 => (Sign.Warning, "Warn", "還沒送到"),
                    _ => (Sign.Clock, "Muted", "排隊中"),
                };
                return (UIElement)Kit.Row(7, Kit.Glyph(icon, 12, color).Wide(14), Kit.Caption(item.Text.ReplaceLineEndings(" ")).One().Fill(), Kit.Caption(label).Ink(color),
                    item.State == Delivery.Waiting ? Kit.Mark(Sign.Close, "不送了", () => App.Cancel(item.Id), 9) : null).Tip(item.Text);
            }).ToList();
            if (items.Length > 6) rows.Add(Kit.Small($"前面還有 {items.Length - 6} 句").Muted());
            if (items.FirstOrDefault(i => i.Problem.Length > 0) is { } stuck)
                rows.Add(Kit.Row(8, Kit.Caption(stuck.Problem).Ink("Warn").Fill(), Kit.Words("再試一次", () => App.Retry(session)).With(b => b.FontSize = 12)));
            return new Border { CornerRadius = new(10), Padding = new(9), Child = Kit.Column(5, [.. rows]) }.Use(Border.BackgroundProperty, "FieldBack");
        });
    }

    // MARK: - 還沒打開「跟人物對話」

    private static UIElement Connect() => Kit.Column(9, Bar(() => "跟 Claude 說話"),
        Kit.Callout("要先打開「跟人物對話」。它會在 Claude 的全域設定加上一個外掛和一個 hook，讓你在這裡說話、回答 Claude 的問題；隨時可以在控制台的「互動」關掉。"),
        Kit.Row(0, Kit.Spacer(), new Button { Content = "打開", Style = (Style)Kit.Styles["MainPill"] }.Busy(async () =>
        {
            await Service.Act("/api/feature", new { key = "avatar_chat", on = true });
            App.Browse();
            if (Service.Toast.Length > 0) App.Stage.Note(Service.Toast);
        })));
}
