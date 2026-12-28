// 管理聲音：選單上留哪些聲音，由使用者自己加、自己刪。對應 ui/Voices.swift。
namespace AssistantSpeakerForCDesktop;

/// <summary>選單上的和可以加的聲音。有聲音正在下載的話，一直看到它做完。</summary>
sealed class VoiceList
{
    /// <summary>下載中多久看一次。</summary>
    internal static TimeSpan Pause = TimeSpan.FromSeconds(2);
    public VoiceChoices? Choices;
    public string Problem = "";
    /// <summary>正在下載的聲音，沒有就是 null。</summary>
    public string? Fetching;
    public bool Open = true;
    private int reading;

    public async Task Load()
    {
        var mine = ++reading;
        var missed = 0;
        while (Open && mine == reading) // 下載中才一直看，下載完就停
        {
            try
            {
                Show(await Service.Get<VoiceChoices>("/api/voices"));
                missed = 0;
            }
            catch (Exception error)
            {
                if (Fetching is null) Problem = error.Message;
                else if (++missed == 5) // 偶爾一次沒讀到，下載還在做。一直讀不到才停
                    (Problem, Fetching) = ($"看不到「{Fetching}」下載到哪裡了，過一會兒再打開這個視窗看看。（{Service.Explain(error)}）", null);
            }
            Ui.Refresh();
            if (Fetching is null) break;
            await Task.Delay(Pause);
        }
        await Service.Refresh();
    }

    private void Show(VoiceChoices now)
    {
        var was = Fetching;
        (Choices, Fetching) = (now, now.Job is { Running: true } job ? job.Name : null);
        if (now.Job?.Error is { Length: > 0 } failed) Problem = failed;
        else if (was is not null && Fetching is null && now.Voices.All(v => v.Name != was)) Problem = $"「{was}」下載中斷了，請再按一次。"; // 背景服務重新啟動過
    }
}

static class VoiceManager
{
    public static void Open()
    {
        var list = new VoiceList();
        string? working = null; // 正在處理的聲音：處理完之前不能再按一次
        var search = Kit.Field("搜尋名字或特色");
        search.TextChanged += (_, _) => Ui.Refresh();

        IEnumerable<Voice> Matching(IEnumerable<Voice> voices) => voices.Where(v => $"{v.Name} {v.Note} {v.Group}".Contains(search.Text, StringComparison.CurrentCultureIgnoreCase));

        async Task Change(Voice voice, bool adding)
        {
            (list.Problem, working) = ("", voice.Id);
            Ui.Refresh();
            try
            {
                var answer = Service.Read<Dictionary<string, System.Text.Json.JsonElement>>(await Service.Post(adding ? "/api/speak/voice/add" : "/api/speak/voice/remove", new { voice = voice.Id }));
                if (answer.TryGetValue("installing", out var installing) && installing.ValueKind == System.Text.Json.JsonValueKind.True) // 在背景下載，還沒真的加進去
                {
                    (working, list.Fetching) = (null, voice.Name);
                    await list.Load();
                    return;
                }
                // 直接在畫面上移過去：重新問一次微軟要等好幾秒
                list.Choices?.Voices.RemoveAll(v => v.Id == voice.Id);
                list.Choices?.Offered.RemoveAll(v => v.Id == voice.Id);
                if (adding) list.Choices?.Voices.Add(voice);
                else list.Choices?.Offered.Insert(0, voice);
            }
            catch (Exception error)
            {
                list.Problem = error.Message;
            }
            working = null;
            await Service.Refresh();
        }

        async Task Preview(Voice voice)
        {
            list.Problem = "";
            try { await Service.Preview(voice.Id); }
            catch (Exception error) { list.Problem = error.Message; }
            Ui.Refresh();
        }

        // 先講剛才做的事有沒有成功，再來是試聽失敗的原因，最後才是清單本身的說明
        string Message() => list.Fetching is { } name ? $"正在下載「{name}」，完成後會自動出現在選單上，可以先關掉這個視窗。"
            : list.Choices is not null && list.Problem.Length > 0 ? list.Problem
            : Service.State?.Speech.Problem is { Length: > 0 } failed ? failed : list.Choices?.Note ?? "";

        UIElement Row(Voice voice, params UIElement?[] act) => Kit.Row(8, [
            Kit.Column(1, Kit.Row(8, Kit.Text(voice.Name), voice.Id == Service.State?.Speech.Voice ? Kit.Tag("使用中") : null),
                Kit.Caption(string.Join("　", new[] { voice.Note, voice.Group, voice.Waits ? $"要先下載{voice.Download}" : "" }.Where(t => t.Length > 0))).Muted()).Fill(),
            Kit.Button("試聽", () => Ui.Run(() => Preview(voice))).With(b => b.IsEnabled = !voice.Waits).Tip(voice.Waits ? "下載之後才能試聽" : ""),
            .. act,
        ]);

        var body = new Live(() => new { list.Choices, list.Problem, list.Fetching, working, search.Text, Service.State?.Speech.Voice }, () =>
        {
            if (list.Choices is not { } choices) return list.Problem.Length == 0 ? Kit.Waiting("正在問微軟有哪些聲音…") : Kit.Column(10, Kit.Head("讀不到聲音清單"), Kit.Warn(list.Problem));
            var only = choices.Voices.Count == 1;
            return Kit.Column(11, [
                Kit.Callout($"選單上的聲音（{choices.Voices.Count} 個）").Muted(),
                .. Matching(choices.Voices).Select(v => Row(v, Kit.Danger("刪除", () => Ui.Run(() => Change(v, false))).With(b => b.IsEnabled = working is null && !only).Tip(only ? "至少要留一個" : "從選單拿掉，之後可以再加回來"))),
                Kit.Line(),
                Kit.Callout($"可以加的聲音（{choices.Offered.Count} 個）").Muted(),
                choices.Offered.Count == 0 ? Kit.Text("全部都在選單上了。").Muted() : null,
                .. Matching(choices.Offered).Select(v => Row(v, list.Fetching == v.Name ? Kit.Spinner() : null,
                    Kit.Button(v.Waits ? "下載並加入" : "加入", () => Ui.Run(() => Change(v, true))).With(b => b.IsEnabled = working is null && !(list.Fetching is not null && v.Waits)))),
            ]);
        });

        Dashboard.Sheet(SheetView.Build(Kit.Row(12, Kit.Text("管理聲音", 17, true).Fill(), search.Wide(230)), body, Kit.Row(14, Kit.Say(Message, 13).Muted().Fill(), Kit.Main("完成", Dashboard.Dismiss))), 640, 600, () => list.Open = false);
        Ui.Run(list.Load);
    }
}

/// <summary>面板的版面：上面是標題，中間捲動，下面是按鈕。</summary>
static class SheetView
{
    public static UIElement Build(FrameworkElement? head, UIElement body, FrameworkElement foot)
    {
        var dock = new DockPanel();
        void Edge(FrameworkElement part, Dock side)
        {
            var line = new Border { Height = 1 }.Use(Border.BackgroundProperty, "Track");
            DockPanel.SetDock(part, side);
            DockPanel.SetDock(line, side);
            dock.Sized([part.Space(20, 14, 20, 14), line]);
        }
        if (head is not null) Edge(head, Dock.Top);
        Edge(foot, Dock.Bottom);
        return dock.Sized([new ScrollViewer { Content = new Border { Child = body, Padding = new(20, 16, 20, 18) }, VerticalScrollBarVisibility = ScrollBarVisibility.Auto, Focusable = false }]);
    }
}
