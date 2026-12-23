// 管理聲音：選單上留哪些聲音，由使用者自己加、自己刪。對應 ui/Voices.swift。
namespace AssistantArthurDesktop;

static class VoiceManager
{
    public static void Open()
    {
        VoiceChoices? choices = null;
        var problem = "";
        string? working = null; // 正在處理的聲音：處理完之前不能再按一次
        var open = true;
        var reading = 0;
        var search = Kit.Field("搜尋名字或特色");
        search.TextChanged += (_, _) => Ui.Refresh();

        bool Downloading() => choices?.Job?.Running == true;
        IEnumerable<Voice> Matching(IEnumerable<Voice> voices) => voices.Where(v => $"{v.Name} {v.Note} {v.Group}".Contains(search.Text, StringComparison.CurrentCultureIgnoreCase));

        async Task Load()
        {
            var mine = ++reading;
            try
            {
                while (open && mine == reading) // 下載中才一直看，下載完就停
                {
                    choices = await Service.Get<VoiceChoices>("/api/voices");
                    Ui.Refresh();
                    if (!Downloading()) break;
                    await Task.Delay(2000);
                }
                if (choices?.Job?.Error is { Length: > 0 } failed) problem = failed;
                await Service.Refresh();
            }
            catch (Exception error)
            {
                problem = error.Message;
                Ui.Refresh();
            }
        }

        async Task Change(Voice voice, bool adding)
        {
            (problem, working) = ("", voice.Id);
            Ui.Refresh();
            try
            {
                var answer = Service.Read<Dictionary<string, System.Text.Json.JsonElement>>(await Service.Post(adding ? "/api/speak/voice/add" : "/api/speak/voice/remove", new { voice = voice.Id }));
                if (answer.TryGetValue("installing", out var installing) && installing.ValueKind == System.Text.Json.JsonValueKind.True) // 在背景下載，還沒真的加進去
                {
                    working = null;
                    await Load();
                    return;
                }
                // 直接在畫面上移過去：重新問一次微軟要等好幾秒
                choices?.Voices.RemoveAll(v => v.Id == voice.Id);
                choices?.Offered.RemoveAll(v => v.Id == voice.Id);
                if (adding) choices?.Voices.Add(voice);
                else choices?.Offered.Insert(0, voice);
            }
            catch (Exception error)
            {
                problem = error.Message;
            }
            working = null;
            await Service.Refresh();
        }

        async Task Preview(Voice voice)
        {
            problem = "";
            try { await Service.Preview(voice.Id); }
            catch (Exception error) { problem = error.Message; }
            Ui.Refresh();
        }

        // 先講剛才做的事有沒有成功，再來是試聽失敗的原因，最後才是清單本身的說明
        string Message() => choices?.Job is { Running: true } job ? $"正在下載「{job.Name}」，完成後會自動出現在選單上，可以先關掉這個視窗。"
            : choices is not null && problem.Length > 0 ? problem
            : Service.State?.Speech.Problem is { Length: > 0 } failed ? failed : choices?.Note ?? "";

        UIElement Row(Voice voice, params UIElement?[] act) => Kit.Row(8, [
            Kit.Column(1, Kit.Row(8, Kit.Text(voice.Name), voice.Id == Service.State?.Speech.Voice ? Kit.Tag("使用中") : null),
                Kit.Caption(string.Join("　", new[] { voice.Note, voice.Group, voice.Waits ? $"要先下載{voice.Download}" : "" }.Where(t => t.Length > 0))).Muted()).Fill(),
            Kit.Button("試聽", () => Ui.Run(() => Preview(voice))).With(b => b.IsEnabled = !voice.Waits).Tip(voice.Waits ? "下載之後才能試聽" : ""),
            .. act,
        ]);

        var list = new Live(() => new { choices, problem, working, search.Text, Service.State?.Speech.Voice }, () =>
        {
            if (choices is null) return problem.Length == 0 ? Kit.Waiting("正在問微軟有哪些聲音…") : Kit.Column(10, Kit.Head("讀不到聲音清單"), Kit.Warn(problem));
            var only = choices.Voices.Count == 1;
            return Kit.Column(11, [
                Kit.Callout($"選單上的聲音（{choices.Voices.Count} 個）").Muted(),
                .. Matching(choices.Voices).Select(v => Row(v, Kit.Danger("刪除", () => Ui.Run(() => Change(v, false))).With(b => b.IsEnabled = working is null && !only).Tip(only ? "至少要留一個" : "從選單拿掉，之後可以再加回來"))),
                Kit.Line(),
                Kit.Callout($"可以加的聲音（{choices.Offered.Count} 個）").Muted(),
                choices.Offered.Count == 0 ? Kit.Text("全部都在選單上了。").Muted() : null,
                .. Matching(choices.Offered).Select(v => Row(v, Downloading() && choices.Job?.Name == v.Name ? Kit.Spinner() : null,
                    Kit.Button(v.Waits ? "下載並加入" : "加入", () => Ui.Run(() => Change(v, true))).With(b => b.IsEnabled = working is null && !(Downloading() && v.Waits)))),
            ]);
        });

        Dashboard.Sheet(SheetView.Build(Kit.Row(12, Kit.Text("管理聲音", 17, true).Fill(), search.Wide(230)), list, Kit.Row(14, Kit.Say(Message, 13).Muted().Fill(), Kit.Main("完成", Dashboard.Dismiss))), 640, 600, () => open = false);
        Ui.Run(Load);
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
