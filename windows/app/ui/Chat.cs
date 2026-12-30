// 對 Claude 說話：先選分類，再選開新對話或既有的對話，最後輸入。對應 ui/Chat.swift。
using System.Globalization;
using System.Windows.Input;

namespace AssistantSpeakerForCDesktop;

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
    /// <summary>剛才開新對話送出的那句話。離開那個畫面就清掉：之後才開始或沒開成，都不能動到使用者現在的畫面。</summary>
    internal static string? Sent { get; set; }
    /// <summary>Claude Code 已經信任的資料夾。還沒有對話的也要列出來，才能在那裡開新對話。</summary>
    public static HashSet<string> Trusted { get; private set; } = [];

    public static Place Where
    {
        get => place;
        set
        {
            (place, Note, Sent) = (value, "", null);
            if (value is Place.Inside) App.Browse(); // 對話框可能已經開很久了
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

    /// <summary>不在任何對話裡的話：對話封存或刪掉了，或新對話還沒有開始。清單還沒讀完之前不判斷。</summary>
    public static Queued[] Stranded() => !App.Browsed ? [] : [.. App.State.Queue.Where(q => (q.State is Delivery.Waiting or Delivery.Unsure || q.First)
        && App.Library.All(c => c.Id != q.Session) && App.State.Sessions.All(s => s.Id != q.Session))];

    // ---- 送出 ----

    /// <summary>朗讀關著時不會有聲音，不能說成會用說的。</summary>
    private static string How => Service.State?.Features.FirstOrDefault(f => f.Key == "speak")?.On == false ? "朗讀沒開，回覆只有字幕。" : "回覆會用說的。";

    public static void Send()
    {
        if (Text.Trim() is not { Length: > 0 } words) return;
        switch (place)
        {
            case Place.Fresh(var folder, _):
                (Sent, Text, Note) = (words, "", "正在打開 Claude……");
                App.Start(folder, words);
                break;
            case Place.Existing(var session, _) when App.Status(session) == "gone":
                Note = Gone + "打好的字會留著。";
                App.Browse();
                break;
            case Place.Existing(var session, _): // 先排進去，由主程式保管到確定送到為止
                (Text, Note) = ("", "");
                App.Say(session, words);
                break;
        }
        Ui.Refresh();
    }

    internal const string Gone = "這個對話已經換掉、封存或刪掉了，請回上一步重新選。";

    /// <summary>Claude 的視窗換了對話（例如 /clear）。正對著舊的那一個，就跟過去。</summary>
    public static void Moved(string old, string session)
    {
        if (place is not Place.Existing(var at, var from) || at != old) return;
        Where = new Place.Existing(session, from);
        Note = "Claude 那邊換了對話，接下來的話會送到換過去的那一個。";
    }

    /// <summary>使用者在 Claude 送出，新對話開始了。是剛才寫的那一個，之後就對著它說。</summary>
    public static void Began(string session, string words)
    {
        if (Sent != words || place is not Place.Fresh(_, var from)) return;
        Where = new Place.Existing(session, from);
        Note = $"新對話開始了，{How}";
    }

    /// <summary>沒送出去的話，還給使用者。已經離開那個畫面，或正在打別的，就不放回去；回傳有沒有放回去。</summary>
    public static bool GiveBack(string words)
    {
        var back = Sent == words && Text.Length == 0;
        if (back) Text = words;
        else Note += "\n那句話留在選分類的那一頁。";
        if (Sent == words) Sent = null;
        Ui.Refresh();
        return back;
    }

    /// <summary>對話框裡的「打開」和「on」：還在等、沒打開的原因都寫在對話框下面。</summary>
    internal static async Task TurnOn(string path, object body)
    {
        void Say(string text)
        {
            Note = text;
            Ui.Refresh();
        }
        var problem = await Service.TurnOn(path, body, () => Say(Service.Starting));
        if (problem.Length > 0 || Note == Service.Starting) Say(problem);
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
        new Live(() => Talk.Note, () => Talk.Note.Length == 0 ? null : Kit.Column(4, Kit.Caption(Talk.Note).Muted(), Download(Talk.Note))));

    /// <summary>原因是打不開桌面版的，放一個可以按的連結：文字裡的網址按不了。</summary>
    internal static UIElement? Download(string reason) => reason.Contains(Setup.Download) ? Small("下載 Claude 桌面版", () => Ui.Browse(Setup.Download)).Left() : null;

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
                Busiest(category) is { } status ? StatusDot.Build(status) : null, Kit.Caption($"{category.Conversations.Length}").Muted(), Kit.Glyph(Sign.Right, 9, "Muted"))))),
            new Live(Talk.Stranded, () => Stranded(Talk.Stranded())));
    }

    /// <summary>不在任何對話裡的話。只能從分類走到對話，所以要列在這裡，不然看不到也取消不了。</summary>
    private static UIElement? Stranded(Queued[] items) => items.Length == 0 ? null : Kit.Column(6, Kit.Line(),
        Kit.Column(1, Kit.Callout("還沒送到的話"), Kit.Caption("新對話還沒有開始，或對話封存、刪掉了。在 Claude 改過內容才送出的，這裡認不出來，按「不送了」就好。").Muted()),
        Scroll(items.Select(item => (UIElement)Kit.Row(10,
            Kit.Column(1, Kit.Caption(item.Text.ReplaceLineEndings(" ")).One(), Reason(item) is { Length: > 0 } reason ? Kit.Small(reason).Ink("Warn").One() : null).Fill().Tip($"{item.Text}\n\n{Reason(item)}".Trim()),
            Small("複製", () =>
            {
                if (!Ui.Copy(item.Text)) return;
                Talk.Note = "已複製，貼到要說的對話裡。";
                Ui.Refresh();
            }),
            Small("不送了", () => App.Cancel(item.Id))))).With(s => s.MaxHeight = 150));

    private static Button Small(string label, Action act) => Kit.Words(label, act).With(b => b.FontSize = 12);

    /// <summary>沒有送到的原因。</summary>
    private static string Reason(Queued item) => item.Problem.Length > 0 ? item.Problem : item.State == Delivery.Unsure ? "不確定有沒有送到" : "";

    // MARK: - 第二步：開新對話或既有的對話

    private static UIElement List(string id) => Kit.Column(8, Bar(() => Talk.Find(id)?.Name ?? "分類", back: () => Talk.Where = new Place.Categories()),
        new Live(() => Talk.Find(id) is { } c ? new { c.Folder, all = c.Conversations.Select(l => new { l, status = App.Status(l.Id), waiting = Waiting(l.Id), ago = Show.Ago(l.Used / 1000.0) }) } : null, () =>
        {
            var category = Talk.Find(id);
            var rows = new List<UIElement>();
            if (category?.Folder is { } folder)
            {
                rows.Add(Row(Sign.Add, "開新對話", "", () => Talk.Where = new Place.Fresh(folder, id)));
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

    /// <summary>這個對話還有幾句在排隊，幾句要使用者決定。</summary>
    private static string Waiting(string session)
    {
        var items = App.State.Queue.Where(q => q.Session == session && q.State != Delivery.Delivered).ToArray();
        var unsure = items.Count(q => q.State == Delivery.Unsure);
        return string.Join("　", new[] { items.Length > unsure ? $"{items.Length - unsure} 句排隊中" : "", unsure > 0 ? $"{unsure} 句等你決定" : "" }.Where(t => t.Length > 0));
    }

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
        return new Live(() => new { items = Items(), hint = Hint(session) }, () =>
        {
            var items = Items();
            if (items.Length == 0) return null;
            var shown = items.Where((item, at) => at >= items.Length - 6 || item.State == Delivery.Unsure).ToArray(); // 等使用者決定的一定要看得到
            var rows = shown.Select(item =>
            {
                var (icon, color, label) = item.State switch
                {
                    Delivery.Delivered => (Sign.Done, "Good", "已送達"),
                    Delivery.Sending => (Sign.Send, "Shade", "正在送"),
                    _ when item.Problem.Length > 0 => (Sign.Warning, "Warn", "還沒送到"),
                    Delivery.Unsure => (Sign.Question, "Warn", "不確定有沒有送到"),
                    _ => (Sign.Clock, "Muted", "排隊中"),
                };
                // 要使用者決定再不再送的，看得到內容才能決定
                var words = item.State == Delivery.Unsure ? Kit.Caption(item.Text).Lines(6) : Kit.Caption(item.Text.ReplaceLineEndings(" ")).One();
                var line = Kit.Row(7, Kit.Glyph(icon, 12, color).Wide(14), words.Fill(), Kit.Caption(label).Ink(color),
                    item.State == Delivery.Waiting ? Kit.Mark(Sign.Close, "不送了", () => App.Cancel(item.Id), 9) : null).Tip(item.Text);
                return item.State != Delivery.Unsure ? (UIElement)line : Kit.Column(3, line,
                    Kit.Row(10, Kit.Caption(item.Problem).Ink("Warn").Fill(), Small("再送一次", () => App.Again(item.Id)), Small("不送了", () => App.Cancel(item.Id))));
            }).ToList();
            if (items.Length > shown.Length) rows.Add(Kit.Small($"前面還有 {items.Length - shown.Length} 句").Muted());
            if (items.FirstOrDefault(i => i.State == Delivery.Waiting && i.Problem.Length > 0) is { } stuck)
                rows.Add(Kit.Column(3, Kit.Row(8, Kit.Caption(stuck.Problem).Ink("Warn").Fill(), Small("再試一次", () => App.Retry(session))), Download(stuck.Problem)));
            if (items.Any(i => i.State == Delivery.Waiting && i.Problem.Length == 0) && Hint(session) is { } hint) rows.Add(Kit.Caption(hint).Muted());
            return new Border { CornerRadius = new(10), Padding = new(9), Child = Kit.Column(5, [.. rows]) }.Use(Border.BackgroundProperty, "FieldBack");
        });
    }

    /// <summary>對話沒接上時，怎麼讓它醒來。Claude 同時開著太多對話時，打開還不會醒，要在輸入框打字才會。</summary>
    private static string? Hint(string session) => App.Status(session) switch
    {
        "asleep" => "這個對話還沒醒，醒了就會自動送過去。沒有動靜時，在 Claude 打開它，在輸入框打一個字就會醒。",
        "elsewhere" => "這個對話在 Claude 裡開著，還沒接上。等一下還是沒接上的話，把 Claude 結束再重新打開一次。",
        "gone" => Talk.Gone,
        _ => null,
    };

    // MARK: - 還沒打開「跟人物對話」

    private static UIElement Connect() => Kit.Column(9, Bar(() => "跟 Claude 說話"),
        Kit.Callout("要先打開「跟人物對話」。它會在 Claude 的全域設定加上一個外掛和一個 hook，讓你在這裡說話、回答 Claude 的問題；隨時可以在控制台的「互動」關掉。"),
        Kit.Row(0, Kit.Spacer(), new Button { Content = "打開", Style = (Style)Kit.Styles["MainPill"] }.Busy(async () =>
        {
            await Talk.TurnOn("/api/feature", new { key = "avatar_chat", on = true });
            App.Browse();
        })));
}
