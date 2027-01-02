// 控制台的「用量」與「Skill」兩頁，都是打開才讀。對應 ui/Pages.swift。
using System.Globalization;
using Microsoft.Win32;

namespace AssistantSpeakerForCDesktop;

// MARK: - 用量

static class UsagePage
{
    private static readonly Kit.Choice[] Periods = [new("today", "今天"), new("week", "這一週"), new("month", "近 30 天")];
    private static string period = "week";

    public static UIElement Build()
    {
        var place = new ContentControl { Focusable = false };
        var folder = "";
        var round = 0;
        Button again = null!;

        async void Load()
        {
            var mine = ++round;
            place.Content = Kit.Card(Kit.Waiting("計算中，第一次要十幾秒。"));
            again.IsEnabled = false;
            UIElement shown;
            try
            {
                var usage = await Service.Get<Usage>($"/api/usage?period={period}");
                if (mine != round) return; // 等的時候又換了期間
                if (!usage.Sessions.Any(s => s.Project == folder)) folder = "";
                shown = Kit.Column(16, [.. Summary(usage), Charts(usage), Sessions(usage, () => folder, f => folder = f), Weeks(usage, Load)]);
            }
            catch (Exception error)
            {
                if (mine != round) return;
                shown = Kit.Card(Kit.Warn($"算不出來：{error.Message}"));
            }
            place.Content = shown;
            again.IsEnabled = true;
        }

        again = Kit.Button("重新計算", Load);
        var board = Kit.Board("用量", () => "占比照官方的百分比分配，1 代表整個上限", Kit.Row(10, Kit.Segments(Periods, period, p => { period = p; Load(); }), again), place);
        Load();
        return board;
    }

    private static IEnumerable<UIElement> Summary(Usage usage)
    {
        yield return new Tiles { Columns = 3, Gap = 14 }.Sized([
            Kit.Tile(Sign.Sum, usage.Sync.Machines.Length == 0 ? "這台電腦合計" : "所有電腦合計", Show.Tokens(usage.Total.Tokens), "token"),
            Kit.Tile(Sign.Calendar, "占一週上限", Show.Ratio(usage.Total.Share.Week)),
            Kit.Tile(Sign.Flame, "最忙的 5 小時", Show.Ratio(usage.Total.Peak)),
        ]);
        if (usage.Promotion is { } offer)
            yield return Kit.Callout($"{offer.Name}進行中（到 {Show.Moment(offer.End)}），這期間的用量只算 {offer.Factor.ToString(CultureInfo.InvariantCulture)}，占比已經折算。").Muted();
        yield return Kit.Callout(Sync(usage.Sync)).Muted();
    }

    /// <summary>別台電腦的用量拿到哪裡了。</summary>
    internal static string Sync(Usage.Syncing sync)
    {
        if (!sync.On) return "「用量在幾台電腦之間同步」是關的，只看得到這台。還有別台也在用 Claude 的話，它用掉的會算到這台的對話上；到總覽打開，每台都要開。";
        var said = sync.Machines.Length == 0 ? "還沒有別台電腦的用量。另一台也要打開同步，它每小時傳一次。" : string.Concat(sync.Machines.Select(m => $"{m.Name} 最後一次用量：{Show.Moment(m.Last)}。"));
        return sync.Problem.Length == 0 ? said : $"{said}這次沒有同步成功，先用上次的：{sync.Problem}";
    }

    /// <summary>每天花了多少（照 API 價目折算，只用來比較大小）、哪個專案用最多。</summary>
    private static UIElement Charts(Usage usage)
    {
        var days = new SortedDictionary<string, double>(StringComparer.Ordinal);
        var projects = new Dictionary<string, (double Cost, double? Share)>();
        foreach (var session in usage.Sessions)
        {
            var (cost, share) = projects.GetValueOrDefault(session.Project, (0, 0));
            projects[session.Project] = (cost + session.Cost, share + session.Share.Week); // 有一個算不出占比，合計就算不出來
            if (session.Detail.Days.Length == 0) days[Show.Day(session.Last)] = days.GetValueOrDefault(Show.Day(session.Last)) + session.Cost;
            foreach (var day in session.Detail.Days) days[day.Name] = days.GetValueOrDefault(day.Name) + day.Cost;
        }
        var outside = usage.Elsewhere >= 0.001;
        if (outside) projects["別處"] = (0, usage.Elsewhere);
        var top = projects.OrderByDescending(p => p.Value.Share ?? 0).ThenByDescending(p => p.Value.Cost).Take(6).ToArray();
        // 算不出占比時用金額比長短
        double Size((double Cost, double? Share) one) => top[0].Value.Share is null or 0 ? one.Cost : one.Share ?? 0;
        return new Tiles { Least = 330 }.Sized([
            Kit.Card("每天的用量", "照 API 價目折算成美元，只用來比較大小，不是要付的錢。", null, new Bars([.. days.Select(d => (d.Key[^5..], d.Value))]) { Height = 176 }),
            Kit.Card("哪個專案用最多", outside ? "占一週上限。「別處」是這裡沒有紀錄的用量，例如 Claude 的聊天。" : "占一週上限", null, [.. top.Select(p => Kit.Column(6,
                Kit.Row(8, Kit.Callout(p.Key).One().Fill(), Kit.Callout(Show.Ratio(p.Value.Share)).With(t => t.FontWeight = FontWeights.SemiBold)), Kit.Meter(Size(p.Value) / Math.Max(Size(top[0].Value), 0.0001))))]),
        ]);
    }

    private static UIElement Sessions(Usage usage, Func<string> folder, Action<string> choose)
    {
        var list = new ContentControl { Focusable = false };
        var count = Kit.Caption("").Muted();

        void Fill()
        {
            var shown = usage.Sessions.Where(s => folder().Length == 0 || s.Project == folder()).ToArray();
            count.Text = $"{shown.Length} 個";
            var column = Kit.Column(14, shown.Length == 0 ? Kit.Text("這段期間沒有用量。").Muted() : null);
            list.Content = column;
            Slowly(column, shown.Select(s => Line(s, usage.Sync)).GetEnumerator());
        }

        Fill();
        Kit.Choice[] choices = [new("", "全部資料夾"), .. usage.Sessions.Select(s => s.Project).Distinct().Order(StringComparer.CurrentCulture).Select(p => new Kit.Choice(p, p))];
        return Kit.Card(Kit.Row(8, Kit.Column(3, Kit.Head("每個對話"), count).Fill(), Kit.Picker("資料夾", choices, folder(), f => { choose(f); Fill(); })), list);
    }

    /// <summary>一個月可能有幾百個對話：先放看得到的，其他的趁有空再補，畫面才不會卡住。</summary>
    private static void Slowly(Panel panel, IEnumerator<UIElement> items)
    {
        for (var count = 0; count < 15; count++)
        {
            if (!items.MoveNext()) return;
            panel.Children.Add(items.Current);
        }
        panel.Dispatcher.BeginInvoke(System.Windows.Threading.DispatcherPriority.Background, () => { if (panel.Parent is not null) Slowly(panel, items); });
    }

    private static UIElement Line(Usage.Session session, Usage.Syncing sync) => Kit.Fold($"usage-{session.Id}",
        Kit.Row(6, Kit.Column(2, Kit.Text(session.Title).One().Tip(session.Title), Kit.Caption($"{session.Project}　{(sync.Machines.Length == 0 ? "" : (session.Machine.Length == 0 ? sync.Here : session.Machine) + "　")}{Show.Day(session.Last)}").Muted().One()).Fill(),
            Number("token", Show.Tokens(session.Tokens)), Number("最忙 5 小時", Show.Ratio(session.Peak)), Number("一週", Show.Ratio(session.Share.Week))),
        () => Kit.Column(10,
            Breakdown("誰用掉的", session.Detail.Sources), Breakdown("用在哪一種 token", session.Detail.Kinds), Breakdown("哪個模型", session.Detail.Models),
            session.Detail.Days.Length > 1 ? Breakdown("哪一天", session.Detail.Days) : null,
            Kit.Caption($"共 {session.Calls:N0} 次呼叫，照 API 價目折算約 {session.Cost:0.00} 美元。").Muted()));

    /// <summary>每週額度什麼時候重設。查到過官方時間就以官方的為準，沒有才讓使用者自己填。</summary>
    private static UIElement ResetTime(Usage.Clock reset, Action reload)
    {
        const string name = "額度重設的時間";
        if (reset.Source == "official") return Kit.Item(name, Kit.Callout($"{Show.Weekdays[reset.Weekday]} {reset.Time}（官方的時間）").Muted());
        var day = reset.Weekday;
        var time = Kit.Field("08:00", reset.Time).Wide(72).Named("時間");
        string? Written() => TimeOnly.TryParse(time.Text.Trim().Replace('：', ':'), CultureInfo.InvariantCulture, out var at) ? at.ToString("HH:mm", CultureInfo.InvariantCulture) : null;
        var save = Kit.Button("儲存", () => Ui.Run(async () =>
        {
            await Service.Act("/api/usage/reset", new { weekday = day, time = Written() }, "已記住額度重設的時間");
            reload();
        })).Follow(b => b.IsEnabled = Written() is { } now && !(reset.Source == "own" && day == reset.Weekday && now == reset.Time));
        time.TextChanged += (_, _) => Ui.Refresh();
        return Kit.Item(name, reset.Source == "unknown" ? Kit.Caption("還不知道，先從星期一算").Ink("Warn") : null,
            Kit.Picker("星期", Show.Weekdays.Select((text, index) => new Kit.Choice($"{index}", text)), $"{day}", d => { day = int.Parse(d, CultureInfo.InvariantCulture); Ui.Refresh(); }), time, save)
            .Tip("在 Claude 的用量畫面看得到每週額度什麼時候重設");
    }

    private static UIElement Weeks(Usage usage, Action reload) => Kit.Card("每週總結", "額度重設時結算上一週，永久保留。", null, [
        ResetTime(usage.Reset, reload), Kit.Line(),
        usage.Weeks.Length > 0 ? null : Kit.Text(usage.WeeklyOn ? "還沒有結束的一週可以存。" : "「每週用量總結」是關的，到總覽打開就會開始存。").Muted(),
        .. usage.Weeks.Select(week => Kit.Fold($"week-{week.Start}",
            Kit.Row(6, Kit.Text($"{week.Start[..10]} 到 {week.End[..10]}").Fill(), Number("token", Show.Tokens(week.Tokens)), Number("最忙 5 小時", Show.Ratio(week.PeakMax)), Number("一週", Show.Ratio(week.ShareMax))),
            () => Kit.Column(10, [Breakdown("哪個資料夾", week.Folders), Kit.Caption("用最多的對話").Muted().With(t => t.FontWeight = FontWeights.SemiBold),
                .. week.Sessions.Take(8).Select(s => Kit.Row(8, Kit.Callout($"{s.Project}：{s.Title}").One().Fill(), Kit.Callout(Show.Tokens(s.Tokens)), Right(Show.Ratio(s.ShareMax), 74)))]))),
    ]);

    private static UIElement Number(string name, string value) => Kit.Column(1, Right(value, 84, 14), Right(name, 84, 11.5).Muted());
    private static TextBlock Right(string text, double width, double size = 13) => Kit.Text(text, size).One().Wide(width).With(t => t.TextAlignment = TextAlignment.Right);

    private static UIElement Breakdown(string title, Part[] parts) => Kit.Column(5, [Kit.Caption(title).Muted().With(t => t.FontWeight = FontWeights.SemiBold),
        .. parts.Where(p => p.Cost > 0).Select(p => Kit.Row(10, Kit.Callout(p.Name).One().Fill(), ((FrameworkElement)Kit.Meter(p.Share)).Wide(130), Right(p.Tokens is { } tokens ? Show.Tokens(tokens) : "", 62), Right(Show.Ratio(p.Share), 74)))]);
}

/// <summary>長條圖：每天一條，左邊是刻度。</summary>
sealed class Bars((string Name, double Value)[] days) : FrameworkElement
{
    private const double Left = 40, Bottom = 22, Top = 6;

    // 換風格時這些屬性會跟著變，圖就會重畫
    private static DependencyProperty Ink(string name) => DependencyProperty.Register(name, typeof(Brush), typeof(Bars), new FrameworkPropertyMetadata(null, FrameworkPropertyMetadataOptions.AffectsRender));
    private static readonly DependencyProperty Bar = Ink("Bar"), Grid = Ink("Grid"), Words = Ink("Words");

    private readonly List<(Rect Area, string Text)> spots = [];

    protected override void OnInitialized(EventArgs e)
    {
        base.OnInitialized(e);
        SetResourceReference(Bar, "Accent");
        SetResourceReference(Grid, "Track");
        SetResourceReference(Words, "Muted");
        ToolTip = new ToolTip();
        ToolTipService.SetInitialShowDelay(this, 150);
        ToolTipOpening += (_, args) =>
        {
            var at = System.Windows.Input.Mouse.GetPosition(this);
            var text = spots.FirstOrDefault(s => s.Area.Contains(at)).Text;
            if (text is null) args.Handled = true;
            else ((ToolTip)ToolTip).Content = text;
        };
    }

    private FormattedText Write(string text) => new(text, CultureInfo.CurrentUICulture, FlowDirection.LeftToRight, new(new(Kit.Letters), FontStyles.Normal, FontWeights.Normal, FontStretches.Normal),
        11.5, (Brush?)GetValue(Words) ?? Brushes.Gray, VisualTreeHelper.GetDpi(this).PixelsPerDip);

    protected override void OnRender(DrawingContext context)
    {
        spots.Clear();
        context.DrawRectangle(Brushes.Transparent, null, new(RenderSize)); // 整塊都接得到滑鼠
        var (wide, high) = (ActualWidth - Left, ActualHeight - Bottom - Top);
        if (days.Length == 0 || wide <= 0 || high <= 0) return;
        var step = Nice(days.Max(d => d.Value) / 4);
        var most = Math.Max(Math.Ceiling(days.Max(d => d.Value) / step) * step, step);
        var pen = new Pen((Brush?)GetValue(Grid), 1);
        for (var value = 0.0; value <= most + step / 2; value += step)
        {
            var y = Math.Round(Top + high * (1 - value / most)) + 0.5;
            context.DrawLine(pen, new(Left, y), new(ActualWidth, y));
            var label = Write(value.ToString("0.##", CultureInfo.InvariantCulture));
            context.DrawText(label, new(Left - 8 - label.Width, y - label.Height / 2));
        }
        var slot = wide / days.Length;
        var bar = Math.Min(slot * 0.55, 46);
        var skip = (int)Math.Ceiling(Write("00-00").Width * 1.25 / slot); // 天數多的時候，日期隔幾天寫一次才不會疊在一起
        for (var index = 0; index < days.Length; index++)
        {
            var (name, value) = days[index];
            var middle = Left + slot * (index + 0.5);
            var tall = high * value / most;
            if (tall > 0)
            {
                context.PushClip(new RectangleGeometry(new(middle - bar / 2, Top, bar, high)));
                context.DrawRoundedRectangle((Brush?)GetValue(Bar), null, new(middle - bar / 2, Top + high - tall, bar, tall + 6), Math.Min(5, bar / 2), Math.Min(5, bar / 2));
                context.Pop();
            }
            spots.Add((new(Left + slot * index, 0, slot, ActualHeight), $"{name}　{value:0.00} 美元"));
            if (index % skip != 0) continue;
            var label = Write(name);
            context.DrawText(label, new(middle - label.Width / 2, ActualHeight - label.Height));
        }
    }

    /// <summary>刻度取 1、2、5 的倍數。</summary>
    internal static double Nice(double rough)
    {
        if (rough <= 0) return 1;
        var size = Math.Pow(10, Math.Floor(Math.Log10(rough)));
        return new[] { 1.0, 2, 5, 10 }.First(n => n * size >= rough * 0.999) * size;
    }
}

// MARK: - Skill

static class SkillsPage
{
    private static readonly Dictionary<string, string> Icons = new()
    {
        ["開發"] = Sign.Tool, ["測試"] = Sign.Check, ["除錯"] = Sign.Bug, ["建置"] = Sign.Box, ["功能"] = Sign.Star, ["文件"] = Sign.Document,
        ["語音助教"] = Sign.Chat, ["參考別人"] = Sign.Books, ["外面抓的"] = Sign.Download,
    };

    public static UIElement Build()
    {
        Skills? data = null;
        var (problem, group, sub) = ("", "", "");
        var selected = new SortedSet<string>(StringComparer.Ordinal);
        var (saving, arranging, watching) = (false, false, false);
        FrameworkElement? page = null;
        var asked = 0;
        var search = Kit.Field("搜尋名稱或說明");
        search.TextChanged += (_, _) => Ui.Refresh();

        IEnumerable<Skill> Shown() => (data?.All ?? []).Where(s => (group.Length == 0 || (s.Group ?? "未分類") == group) && (sub.Length == 0 || s.Sub == sub)
            && (search.Text.Length == 0 || s.Name.Contains(search.Text, StringComparison.CurrentCultureIgnoreCase) || s.Description.Contains(search.Text, StringComparison.CurrentCultureIgnoreCase)));

        async Task Save()
        {
            var dialog = new SaveFileDialog { FileName = selected.Count == 1 ? $"{selected.First()}.zip" : "skills.zip", Filter = "安裝包 (*.zip)|*.zip", DefaultExt = ".zip" };
            if (dialog.ShowDialog(Dashboard.Shown) != true) return;
            saving = true;
            Ui.Refresh();
            try
            {
                await Service.Save("/api/skills/package", new { names = selected, file = dialog.FileName });
                Service.Say($"已儲存 {Path.GetFileName(dialog.FileName)}");
            }
            catch (Exception error)
            {
                Service.Say($"打包失敗：{error.Message}");
            }
            finally
            {
                saving = false;
                Ui.Refresh();
            }
        }

        async Task Load()
        {
            var round = ++asked; // 又問了一次的話，比較早的回答就不要了，不然舊的分類會蓋掉新的
            try
            {
                var got = await Service.Get<Skills>("/api/skills");
                if (round != asked) return;
                (data, problem) = (got, "");
                // 正在看的分類被改名或刪掉
                var now = data.Categories.FirstOrDefault(c => c.Name == group);
                if (now is null && group != "未分類") group = "";
                if (now?.Subs.Contains(sub) != true) sub = "";
            }
            catch (Exception error)
            {
                if (round != asked) return;
                problem = error.Message;
            }
            Ui.Refresh();
            if (data?.Sync.Running == true && !watching) Ui.Run(Watch);
        }

        // 正在跟另一台同步：看到做完，拿到新的分類馬上換。正在整理分類時先不換
        async Task Watch()
        {
            watching = true;
            while (data?.Sync.Running == true)
            {
                await Task.Delay(1000);
                if (page?.IsLoaded != true) break;
                if (!arranging) await Load();
            }
            watching = false;
        }

        void Act(string action, object body) => Ui.Run(async () =>
        {
            await Service.Act($"/api/skills/{action}", body);
            await Load();
        });

        void Put(Skill skill, string group, string sub) => Act("category", new { skill = skill.Name, group, sub });

        // 分類標籤，按下去就能換
        Button Category(Skill skill)
        {
            var name = new[] { skill.Sub, skill.Group }.FirstOrDefault(n => !string.IsNullOrEmpty(n)) ?? "未分類";
            return Kit.Menu(Kit.Tag(name), "Plain", () => [
                .. (data?.Categories ?? []).Where(c => c.Subs.Length > 0).SelectMany(c => c.Subs.Select(s => new Kit.Entry(s, () => Put(skill, c.Name, s), skill.Group == c.Name && skill.Sub == s)).Prepend(new(c.Name))),
                new("其他"),
                new("新的分類…", () => NewCategory.Open(skill, [.. (data?.Categories ?? []).Select(c => c.Name)], (g, s) => Put(skill, g, s))),
                .. string.IsNullOrEmpty(skill.Sub) ? Array.Empty<Kit.Entry>() : [new("變回未分類", () => Put(skill, "", ""))],
            ]).Left().Tip("換分類").Named($"{skill.Name} 的分類：{name}");
        }

        var save = Kit.Main("儲存安裝包", () => Ui.Run(Save)).Follow(b =>
        {
            b.Content = selected.Count == 0 ? "儲存安裝包" : $"儲存安裝包（{selected.Count} 個）";
            b.IsEnabled = selected.Count > 0 && !saving;
        });
        var filters = new Live(() => new { data?.Categories, group }, () =>
        {
            Skills.Category[] groups = [.. data?.Categories ?? [], .. data?.All.Any(s => string.IsNullOrEmpty(s.Sub)) == true ? [new Skills.Category("未分類", [])] : Array.Empty<Skills.Category>()];
            var subs = groups.FirstOrDefault(g => g.Name == group)?.Subs ?? [];
            return Kit.Row(10,
                Kit.Picker("分類", [new("", "全部"), .. groups.Select(g => new Kit.Choice(g.Name, g.Name))], group, g => { (group, sub) = (g, ""); Ui.Refresh(); }),
                subs.Length == 0 ? null : Kit.Picker("細分", [new("", "全部"), .. subs.Select(s => new Kit.Choice(s, s))], sub, s => { sub = s; Ui.Refresh(); }));
        });
        // 全選只選目前看得到的，再按一次就取消
        var all = Kit.Button("全選", () =>
        {
            var names = Shown().Select(s => s.Name).ToArray();
            if (names.All(selected.Contains)) selected.ExceptWith(names);
            else selected.UnionWith(names);
            Ui.Refresh();
        }).Follow(b => { b.Content = Shown().Any() && Shown().All(s => selected.Contains(s.Name)) ? "全部不選" : "全選"; b.IsEnabled = Shown().Any(); });

        // 分類跟其他電腦同步的樣子：拿到什麼、有沒有要選的、上次是什麼時候
        var synced = new Live(() => data?.Sync is { On: true } sync ? new { sync, ago = Show.Ago(sync.Time) } : null, () =>
        {
            if (data?.Sync is not { On: true } sync) return null;
            var news = sync.News is not { } got ? null : Kit.Row(12,
                Kit.Column(4, [Kit.Label("從你的另一台電腦拿到新的分類", Sign.Sync, "Good"), .. got.Changes.Select(c => Kit.Text($"• {c}")), Kit.Caption(Show.Moment(got.Time)).Muted()]).Fill(),
                Kit.Button("知道了", () => Act("seen", new { })).Top());
            // 分類的名稱可以很長：按鈕留刪節號，前面的問題才有地方放
            Button Use(string text, Skills.Apart item, string use) => Kit.Button(text, () => Act("choose", new { skill = item.Skill, use }))
                .With(b => (b.MaxWidth, b.Content) = (230, Kit.Callout(text).One())).Tip(text).Named(text);
            var apart = sync.Apart.Select(item => Kit.Row(12, Kit.Label($"「{item.Skill}」兩台放的地方不一樣，要用哪一個？", Sign.Question, "Warn").Fill(),
                Use($"這台的「{item.Here}」", item, "here"), Use($"另一台的「{item.There}」", item, "there")));
            return Kit.Column(12, news is null && sync.Apart.Length == 0 ? null : Kit.Card([news, .. apart]),
                Kit.Row(6, sync.Running ? Kit.Spinner(12) : null, Kit.Caption(sync.Running ? "正在跟你的其他電腦同步分類"
                    : sync.Problem.Length > 0 ? $"分類還沒同步，下次打開這頁會再試。（{sync.Problem}）"
                    : sync.Time is null ? "分類會跟你的其他電腦同步" : $"分類會跟你的其他電腦同步，上次同步：{Show.Ago(sync.Time)}").Muted().Fill()));
        });

        UIElement Tile(Skill skill)
        {
            var tick = new Live(() => selected.Contains(skill.Name), () =>
            {
                if (!selected.Contains(skill.Name)) return new System.Windows.Shapes.Ellipse { Width = 22, Height = 22, StrokeThickness = 1.6, Fill = Brushes.Transparent }.Use(System.Windows.Shapes.Shape.StrokeProperty, "Muted");
                return new Border { Width = 22, Height = 22, CornerRadius = new(11), Child = Kit.Glyph(Sign.Check, 11, "OnAccent") }.Use(Border.BackgroundProperty, "Accent");
            });
            var pick = Kit.Plain(tick, () =>
            {
                if (!selected.Remove(skill.Name)) selected.Add(skill.Name);
                Ui.Refresh();
            }).Named($"選取 {skill.Name}");
            var brief = Kit.Callout(skill.Short).Muted();
            return Kit.Card(
                Kit.Row(12, Kit.Badge(Icons.GetValueOrDefault(skill.Sub ?? "", Sign.Puzzle), size: 38).Top(),
                    Kit.Column(5, Kit.Text(skill.Name, 14, true).One().Tip(skill.Name), Category(skill)).Fill(), pick.Top()),
                skill.Description.Length > 0 && skill.Description != skill.Short
                    ? Kit.Fold($"skill-{skill.Name}", brief.Lines(3), () => Kit.Copyable(skill.Description).Muted())
                    : brief,
                Kit.Small($"{skill.Files} 個檔案，{Show.Size(skill.Size)}，更新於 {Show.Ago(skill.Updated)}").Muted());
        }

        var list = new Live(() => new { problem, ready = data is not null, shown = Shown().Select(s => new { s.Name, s.Group, s.Sub, s.Updated }), data?.Categories }, () =>
        {
            if (problem.Length > 0) return Kit.Card(Kit.Warn($"讀不到 skill 清單：{problem}"));
            if (data is null) return Kit.Waiting("讀取中");
            var shown = Shown().ToArray();
            if (shown.Length == 0) return Kit.Card(Kit.Text("沒有符合的 skill。").Muted());
            return new Tiles { Least = 320 }.Sized(shown.Select(Tile));
        });

        Ui.Run(Load);
        var arrange = Kit.Button("整理分類…", () =>
        {
            arranging = true;
            CategoryEditor.Open(data!.Editable, () => Ui.Run(Load), () => arranging = false);
        }).Unless(() => data is null);
        page = (FrameworkElement)Kit.Board("Skill", () => data is null ? "讀取中" : $"共 {data.All.Length} 個，勾選後可以存成安裝包，按分類可以換", Kit.Row(10, arrange, save), Kit.Row(10, search.Fill(), filters, all), synced, list);
        return page;
    }
}
