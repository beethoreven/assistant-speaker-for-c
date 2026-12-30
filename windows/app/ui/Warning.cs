// 對話框標題右邊的警示：說不出話時，告訴使用者是哪一個開關沒開。只顯示最上層的那一個。對應 ui/Warning.swift。
using System.Windows.Threading;

namespace AssistantSpeakerForCDesktop;

/// <summary>還沒打開的開關，由上往下：朗讀 → 念步驟名稱 → 這個對話的 speak。</summary>
record Missing(string Text, string Path, object Body)
{
    private static readonly string[] Order = ["speak", "step_announce"];

    /// <summary>session 是對話框裡選的對話；還沒開始的新對話是 null。</summary>
    public static Missing? First(IEnumerable<(string Key, string Name, bool On)> features, IEnumerable<string> speaking, string? session)
    {
        foreach (var key in Order)
            foreach (var feature in features)
                if (feature.Key == key && !feature.On) return new($"{feature.Name}：off", "/api/feature", new { key, on = true });
        return session is null || speaking.Contains(session) ? null : new("speak：off", "/api/speak/session", new { session, on = true });
    }
}

/// <summary>紅字只說明哪個沒開，旁邊的「on」才是按鈕。</summary>
static class WarningView
{
    private static Missing? Now(string? session) => Service.State is not { } state ? null : Missing.First(state.Features.Select(f => (f.Key, f.Name, f.On)), state.Speech.Sessions ?? [], session);

    public static UIElement Build(string? session) => new Live(() => Now(session)?.Text, () => Now(session) is not { } missing ? null
        : Kit.Row(6, Kit.Caption(missing.Text).Ink("Bad").With(t => t.FontWeight = FontWeights.SemiBold),
            new Button { Content = "on", Style = (Style)Kit.Styles["MainPill"], Height = 22, Padding = new(10, 0, 10, 1), FontSize = 11.5 }
                .Busy(() => Service.Act(missing.Path, missing.Body)).Tip("打開").Named($"{missing.Text}，打開")));
}

/// <summary>開關可能在別的地方改（控制台、在對話裡輸入 /speak on），檔案一變就重新讀。由系統通知，不用一直查。</summary>
sealed class SwitchWatch : IDisposable
{
    private readonly List<FileSystemWatcher> watchers = [];
    private readonly DispatcherTimer pending = new() { Interval = TimeSpan.FromMilliseconds(200) };

    public SwitchWatch()
    {
        pending.Tick += (_, _) =>
        {
            pending.Stop();
            _ = Service.Refresh();
        };
        var spoken = Path.Combine(Store.Folder, "speak");
        Directory.CreateDirectory(spoken);
        var main = Dispatcher.CurrentDispatcher;
        foreach (var (folder, name) in new[] { (Store.Folder, "features.json"), (spoken, "*") })
        {
            var watcher = new FileSystemWatcher(folder, name) { NotifyFilter = NotifyFilters.FileName | NotifyFilters.LastWrite };
            void Changed(object sender, FileSystemEventArgs e) => main.BeginInvoke(() => { pending.Stop(); pending.Start(); });
            watcher.Changed += Changed;
            watcher.Created += Changed;
            watcher.Deleted += Changed;
            watcher.Renamed += Changed;
            watcher.EnableRaisingEvents = true;
            watchers.Add(watcher);
        }
        First();
    }

    /// <summary>剛登入時背景服務可能比較慢才好。</summary>
    private static async void First()
    {
        await Service.Refresh();
        while (Service.State is null)
        {
            await Task.Delay(TimeSpan.FromSeconds(10));
            if (Service.State is null) await Service.Refresh();
        }
    }

    public void Dispose() => watchers.ForEach(w => w.Dispose());
}
