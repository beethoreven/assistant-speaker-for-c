// 控制台的「互動」頁。說話和哪些對話要念出來，有沒有人物都有用，所以放最上面；人物和聲音在下面。對應 ui/Interaction.swift。
namespace AssistantSpeakerForCDesktop;

static class InteractionPage
{
    public static UIElement Build()
    {
        _ = Modeling.Refresh();
        return Kit.Board("互動", () => "說話、對話、人物與聲音", null, new Live(() => Service.State is null, () => Service.State is null ? Kit.Waiting("讀取中") : Kit.Column(16,
            Kit.Card("說話", "", null, FeatureRow.List(f => f.Tab == "interaction" && f.Key != "avatar", rows => Kit.Column(16, [.. rows]))),
            Spoken(), Person(), VoiceCard.Build())));
    }

    private static UIElement Person() => Kit.Card("人物", "改名、刪除、個性和配的聲音都在「管理」裡。", Kit.Button("做新的角色", () => Dashboard.Open(Page.Modeling)),
        new Live(() => App.State.Error, () => App.State.Error is { } error ? Kit.Warn(error) : null),
        CharacterRows.Build(),
        Kit.Line(),
        Kit.Toggle("顯示人物", () => App.State.Visible, on => Do(() => App.SetVisible(on))),
        Kit.Toggle("永遠在最上面", () => App.State.OnTop, on => Do(() => App.SetOnTop(on))));

    private static Task Do(Action act)
    {
        act();
        return Task.CompletedTask;
    }

    // MARK: 哪些對話要念出來。只列開著的；關掉就從這裡消失，要加的從選單挑

    private record Known(string Id, string Name, string Place);

    private static List<Known> All()
    {
        var library = App.Library;
        var connected = App.State.Sessions.Where(s => library.All(l => l.Id != s.Id)).Select(s => new Known(s.Id, s.Name, s.Folder));
        return [.. connected, .. library.Select(l => new Known(l.Id, l.Name, l.Folder.Length == 0 ? "未分類" : Path.GetFileName(l.Folder.TrimEnd('/', '\\'))))];
    }

    private static UIElement Spoken()
    {
        static string[] Speaking() => Service.State?.Speech.Sessions ?? [];
        static Task Set(string session, bool on) => Service.Act("/api/speak/session", new { session, on });
        IEnumerable<Known> Off() => All().Where(k => !Speaking().Contains(k.Id));

        var add = Kit.Menu("加一個對話", () => Off().Take(25).Select(k => new Kit.Entry($"{Shorten(k.Name)}　{k.Place}", () => Ui.Run(() => Set(k.Id, true))))).Unless(() => !Off().Any());
        return Kit.Card("哪些對話要念出來", "只列開著的，關掉就會從這裡消失。在人物旁邊問的，回覆一定會說出來，不用另外打開；做到一半關掉的，那一次只有字幕。", add,
            new Live(() => All().Where(k => Speaking().Contains(k.Id)).Select(k => new { k, status = App.Status(k.Id) }), () =>
            {
                var on = All().Where(k => Speaking().Contains(k.Id)).ToArray();
                if (on.Length == 0) return Kit.Text("目前沒有。").Muted();
                return Kit.Column(14, [.. on.Select(k => Kit.Toggle(
                    Kit.Row(10, StatusDot.Build(App.Status(k.Id)), Kit.Column(1, Kit.Text(k.Name).One(), Kit.Caption(k.Place).Muted().One()).Fill()),
                    () => Speaking().Contains(k.Id), value => Set(k.Id, value)).Named(k.Name))]);
            }));
    }

    private static string Shorten(string text) => text.Length > 28 ? text[..28] + "…" : text;
}

/// <summary>對話現在的狀態。</summary>
static class StatusDot
{
    public static (string Color, string Text) Look(string status) => status switch
    {
        "busy" => ("Warn", "正在忙"),
        "waiting" => ("Bad", "在等你"),
        "asleep" => ("Track", "休息中"),
        "elsewhere" => ("Warn", "在 Claude 裡開著，還沒接上"),
        "gone" => ("Track", "已經不在清單上"),
        _ => ("Good", "已接上"),
    };

    public static UIElement Build(string status)
    {
        var (color, text) = Look(status);
        return new System.Windows.Shapes.Ellipse { Width = 8, Height = 8, VerticalAlignment = VerticalAlignment.Center, Opacity = status == "elsewhere" ? 0.65 : 1 }
            .Use(System.Windows.Shapes.Shape.FillProperty, color).Tip(text).Named(text);
    }
}

/// <summary>角色清單，互動和建模兩頁共用。</summary>
static class CharacterRows
{
    public static UIElement Build() => new Live(() => new { Modeling.State?.Characters, App.State.Avatar, voices = Service.State?.Speech.Voices, tuned = Modeling.State?.Characters.Select(c => CharacterEditor.Tuned(c.Id)) }, () =>
    {
        var characters = Modeling.State?.Characters ?? [];
        if (characters.Length == 0) return Kit.Text(Modeling.State is null ? "讀取中" : "還沒有角色。").Muted();
        return Kit.Column(14, [.. characters.Select(character =>
        {
            var current = App.State.Avatar == character.Id;
            return Kit.Row(13, Kit.Portrait(character.Portrait, 50),
                Kit.Column(3, Kit.Row(8, Kit.Text(character.Name, 14, true), current ? Kit.Tag("使用中") : null), Kit.Caption(VoiceOf(character.Voice)).Muted(), Tuned(character.Id)).Fill(),
                current ? null : Kit.Button("使用", () => App.SetAvatar(character.Id)),
                Kit.Button("管理…", () => CharacterEditor.Open(character)));
        })]);
    });

    /// <summary>請 Claude 調個性，等的時候關掉面板的話，做到哪裡、結果是什麼寫在這裡，打開「管理」看過才不見。</summary>
    private static UIElement? Tuned(string id) => CharacterEditor.Tuned(id) switch
    {
        null => null,
        { Running: true } => Kit.Row(6, Kit.Spinner(12), Kit.Caption("Claude 正在調整個性").Muted().Fill()),
        { Ok: true } done => Kit.Caption($"Claude 調好個性了：{done.Note}").Ink("Good"),
        { } failed => Kit.Caption($"個性沒有調成：{failed.Note}").Ink("Warn"),
    };

    private static string VoiceOf(string id) => id.Length == 0 ? "還沒配聲音，用目前選的"
        : $"聲音：{Service.State?.Speech.Voices.FirstOrDefault(v => v.Id == id)?.Name ?? "已經不在選單上"}";
}

static class VoiceCard
{
    public static UIElement Build()
    {
        static Speech Now() => Service.State!.Speech;
        static int Rate() => int.TryParse(Now().Rate.Replace("%", "").Replace("+", ""), out var rate) ? rate : 0;

        var tries = 0; // 換聲音沒成功時，選單要回到實際在用的那一個

        // 只要動過就以正在打的為準，畫面更新不會蓋掉
        var sample = Kit.Field("留空就念預設範例；按「試聽」後會記住", Service.Sample ?? Now().Sample ?? "", 8);
        var filling = false;
        sample.TextChanged += (_, _) => { if (!filling) { Service.Sample = sample.Text; Ui.Refresh(); } };
        sample.Follow(box =>
        {
            if (Service.Sample is not null || box.IsKeyboardFocused || box.Text == (Now().Sample ?? "")) return;
            filling = true;
            box.Text = Now().Sample ?? "";
            filling = false;
        });
        var standard = Kit.Words("用預設範例", () => sample.Text = "").Follow(b => b.Visibility = sample.Text.Length > 0 ? Visibility.Visible : Visibility.Collapsed);

        return Kit.Card(
            new Live(() => new { Now().Voices, Now().Voice, Now().CanManage, Now().Speaking, tries }, () => Kit.Column(14,
                Kit.Row(8, Kit.Column(3, Kit.Head("聲音"), Kit.Caption($"選單上有 {Now().Voices.Length} 個聲音").Muted()).Fill(), Now().CanManage == true ? Kit.Button("管理聲音…", VoiceManager.Open) : null),
                Kit.Item("目前的聲音",
                    Kit.Picker("聲音", Choices(Now().Voices), Now().Voice, id => Ui.Run(async () =>
                    {
                        await Service.Act("/api/speak/voice", new { voice = id }, $"聲音已換成{Now().Voices.FirstOrDefault(v => v.Id == id)?.Name}");
                        tries++;
                        Ui.Refresh();
                    })),
                    Kit.Main("試聽", () => Ui.Run(async () => { await Service.Preview(Now().Voice); Service.Say("開始試聽"); })),
                    Now().Speaking ? Kit.Button("停止", () => Ui.Run(() => Service.Act("/api/speak/stop", new { }, "已停止朗讀"))) : null))),
            new Live(() => Service.VoiceFailure, () => Service.VoiceFailure.Length == 0 ? null : Kit.Row(12, Kit.Warn(Service.VoiceFailure).Fill(), Kit.Button("知道了", Service.DismissVoiceFailure))),
            Now().Sample is null ? null : Kit.Column(7, Kit.Item("試聽時念的內容", standard), sample),
            Kit.Item("語速", Kit.Say(() => Now().Rate).Muted(), Kit.Stepper("語速", Rate, -50, 100, 10, rate => Service.Act("/api/speak/rate", new { rate = $"{(rate >= 0 ? "+" : "")}{rate}%" }))),
            Kit.Item("句子間停頓", Kit.Say(() => $"{Now().Pause} 毫秒").Muted(), Kit.Stepper("句子間停頓", () => Now().Pause, 0, 2000, 50, pause => Service.Act("/api/speak/pause", new { pause = $"{pause}" }))),
            new Live(() => new { Now().Problem, Now().Text, Now().Speaking, Now().Heard, ago = Show.Ago(Now().Time) }, () => Kit.Column(12,
                Now().Problem.Length == 0 ? null : Kit.Warn(Now().Problem),
                Now().Text.Length == 0 ? null : Kit.Fold("spoken-text", Now().Speaking ? $"正在念（{Now().Heard}）" : $"上一次念的內容，{Show.Ago(Now().Time)}", () => Kit.Copyable(Now().Text)))));
    }

    /// <summary>同一組的排在一起，照第一次出現的順序。</summary>
    public static IEnumerable<Kit.Choice> Choices(IEnumerable<Voice> voices) => voices.GroupBy(v => v.Group).SelectMany(g => g).Select(v => new Kit.Choice(v.Id, $"{v.Name}（{v.Note}）", v.Group));
}
