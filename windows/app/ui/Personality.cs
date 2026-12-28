// 角色的個性與聲音。改了馬上存，桌面上的人物會跟著變。對應 ui/Personality.swift。
using Microsoft.VisualBasic.FileIO;

namespace AssistantSpeakerForCDesktop;

static class CharacterEditor
{
    private record Answer(Persona.Manner Style, Dictionary<string, string> Replace, string Summary);

    /// <summary>請 Claude 照描述調個性：還在等，還是調好了、沒調成。</summary>
    internal record Tuning(bool Running, bool Ok = true, string Note = "");

    // 關掉面板之後事情還在做，所以記在面板外面
    private static readonly Dictionary<string, Tuning> tunings = [];
    private static Task<bool> saving = Task.FromResult(true); // 最後一次存檔，結果是有沒有存成
    private static (string Id, Action<Answer> Take)? open; // 開著的面板

    /// <summary>這個角色調到哪裡了；沒有在調，或結果已經看過了，就是 null。</summary>
    internal static Tuning? Tuned(string id) => tunings.GetValueOrDefault(id);

    public static void Open(Persona from) => Dashboard.Sheet(Panel(from), 640, 700, () => Ui.Run(() => Closed(from.Id)));

    internal static async Task Closed(string id)
    {
        open = null;
        if (Tuned(id) is { Running: false }) tunings.Remove(id);
        await saving; // 剛改的存好再重讀，不然再打開會是舊的
        await Modeling.Refresh();
    }

    private static async Task Tune(string id, string description, string[] faces)
    {
        if (Tuned(id) is { Running: true }) return;
        Turn(new(true));
        try
        {
            var answer = Service.Read<Answer>(await Service.Post("/api/characters/tune", new { description, faces }));
            if (open?.Id != id) // 面板關掉了：只存調好的這兩樣，名字、描述和聲音後來可能又改過
            {
                await saving;
                await Service.Post("/api/characters/save", new { id, style = answer.Style.Fields, replace = answer.Replace });
                await Modeling.Refresh();
            }
            if (open is { } panel && panel.Id == id) panel.Take(answer); // 由面板存，才不會跟正在拉的拉桿互相蓋掉
            Turn(new(false, true, answer.Summary));
        }
        catch (Exception error)
        {
            Turn(new(false, false, Service.Explain(error)));
        }

        void Turn(Tuning now)
        {
            tunings[id] = now;
            Ui.Refresh();
        }
    }

    internal static UIElement Panel(Persona from)
    {
        var character = from;
        var note = "";
        var saves = 0;
        var shown = 0; // 個性由 Claude 改過，拉桿要重畫
        var exported = "";
        open = (from.Id, answer =>
        {
            shown++;
            Change(character with { Style = answer.Style, Replace = answer.Replace });
        });

        string[] Faces() => App.State.Avatars.FirstOrDefault(a => a.Id == character.Id)?.Faces ?? [];
        bool Current() => App.State.Avatar == character.Id;
        bool Asking() => Tuned(character.Id) is { Running: true };
        Persona? Mine() => Modeling.State?.Characters.FirstOrDefault(c => c.Id == character.Id);
        ModelingState.Project? Making() => Modeling.State?.Projects.FirstOrDefault(p => p.Id == character.Id && p.Step != "done");
        ModelingState.Finished? Finished() => Modeling.State?.Projects.FirstOrDefault(p => p.Id == character.Id)?.Finished;

        // 重做的樣子：正在做、做完的訊息、停下來的原因，或是可以重做和放圖
        IEnumerable<UIElement?> Remake(ModelingState.Shut second)
        {
            Button Redo(string label) => Kit.Button(label, () => { }).Busy(() => Modeling.Act("retry", new { id = character.Id }));
            var making = Making();
            if (making is { Working: true }) return [Kit.Waiting(making.Message)];
            return [
                Finished() is { } finished ? ModelingPage.Note(character.Id, finished) : null,
                making is null ? Kit.Item("程式更新過，換成新的做法", Redo("重做一次")) : Kit.Warn($"沒有重做成功，角色還是原本的樣子。{making.Message}"),
                making is { Step: "failed" } ? Redo("再試一次").Left() : null,
                Kit.Callout("補一張閉著眼睛和嘴巴的圖，眨眼和閉嘴就會照那張。").Muted(),
                .. ModelingPage.SecondPicture(character.Id, second),
            ];
        }

        void Change(Persona now)
        {
            if (now == character) return;
            character = now;
            Ui.Refresh();
            saving = Save(now);
        }

        // 拉桿會連續變動，停下來一下再存
        async Task<bool> Save(Persona now)
        {
            var mine = ++saves;
            await Task.Delay(300);
            if (mine != saves) return true;
            try
            {
                await Service.Post("/api/characters/save", new { id = now.Id, name = now.Name, description = now.Description, style = now.Style.Fields, replace = now.Replace, voice = now.Voice });
                note = ""; // 上一次沒存成的說明
                Ui.Refresh();
                return true;
            }
            catch (Exception error)
            {
                note = error.Message;
                Ui.Refresh();
                return false;
            }
        }

        // 剛改的可能還沒存，存完再匯出，對方拿到的才是現在看到的樣子
        async Task Export()
        {
            exported = "";
            Ui.Refresh();
            var saved = await saving || await (saving = Save(character)); // 上次沒存成就再試一次
            exported = saved ? await Modeling.Export(character) : "剛改的沒存成，先不匯出";
            Ui.Refresh();
        }

        Task Remove()
        {
            saves++; // 等著要存的不用存了，不然會把資料夾寫回來
            try
            {
                FileSystem.DeleteDirectory(Path.Combine(Store.Avatars, character.Id), UIOption.OnlyErrorDialogs, RecycleOption.SendToRecycleBin);
                App.Reload();
                _ = Modeling.Refresh();
                Service.Say($"「{character.Name}」已移到資源回收筒");
            }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException or OperationCanceledException)
            {
                Service.Say($"刪不掉：{error.Message}");
            }
            return Task.CompletedTask;
        }

        UIElement Slider(string name, string low, string high, Func<Persona.Manner, double> get, Func<Persona.Manner, double, Persona.Manner> set, double least, double most)
        {
            var slider = new Slider { Minimum = least, Maximum = most, Value = get(character.Style), Width = 210, SmallChange = 0.05, LargeChange = 0.1, Style = (System.Windows.Style)Kit.Styles["Level"] }.Named(name);
            slider.ValueChanged += (_, e) => Change(character with { Style = set(character.Style, Math.Round(e.NewValue, 3)) });
            return Kit.Item(name, Kit.Caption(low).Muted(), slider, Kit.Caption(high).Muted().Wide(44));
        }

        var title = Kit.Field("名字", character.Name);
        title.TextChanged += (_, _) => Change(character with { Name = title.Text });
        var words = Kit.Field("用一句話描述，例如：很冷淡，從來不笑，但其實很關心人", character.Description, 5);
        words.TextChanged += (_, _) => Change(character with { Description = words.Text });

        var body = Kit.Column(16,
            Kit.Card(Kit.Row(14, Kit.Portrait(character.Portrait, 64), Kit.Column(5, Kit.Caption("名字").Muted(), title).Fill()),
                new Live(() => new { current = Current(), character.Name }, () => Current() ? null : Kit.Item("換成這個角色，才看得到調整的效果", Kit.Main($"換成{character.Name}", () => App.SetAvatar(character.Id))))),
            Kit.Card("個性", "", null, words,
                Kit.Row(10, Kit.Button("請 Claude 照描述調整", () => { note = ""; Ui.Run(() => Tune(character.Id, character.Description, Faces())); }).Unless(() => Asking() || character.Description.Trim().Length == 0),
                    new Live(() => Asking(), () => Asking() ? Kit.Spinner() : null), Kit.Say(() => note.Length > 0 ? note : Tuned(character.Id)?.Note ?? "", 13).Muted().Fill()),
                new Live(() => shown, () => Kit.Column(12,
                    Slider("笑的程度", "不會笑", "愛笑", s => s.Smile, (s, v) => s with { Smile = v }, 0, 1),
                    Slider("表情的幅度", "冷淡", "誇張", s => s.Energy, (s, v) => s with { Energy = v }, 0.3, 1.5),
                    Slider("眼睛", "慵懶", "有精神", s => s.Eyes, (s, v) => s with { Eyes = v }, 0.5, 1.2),
                    Slider("嘴角", "往下", "往上", s => s.Mouth, (s, v) => s with { Mouth = v }, -0.8, 0.6))),
                Kit.Button("恢復預設", () => { shown++; Change(character with { Style = new() }); }).Left().Follow(b => b.Visibility = character.Style == new Persona.Manner() ? Visibility.Collapsed : Visibility.Visible)),
            Kit.Card("表情", "按表情的名字，人物會做出它原本的樣子給你看。覺得不適合這個角色，右邊可以改成別的，隨時能改回原本的。", null,
                new Live(() => new { faces = Faces(), current = Current(), shown }, () => Kit.Column(9, [.. Faces().Select(face => Kit.Row(8,
                    Kit.Button(face, () => App.TryFace(face)).With(b => { b.IsEnabled = Current(); b.MinWidth = 96; }), Kit.Spacer(),
                    face == AssistantSpeakerForCDesktop.Faces.Neutral ? null : Kit.Picker($"{face}改成", [new(face, $"做「{face}」（原本的）"), .. Faces().Where(f => f != face).Select(f => new Kit.Choice(f, $"改成「{f}」"))],
                        character.Replace.GetValueOrDefault(face, face), to =>
                        {
                            var replace = new Dictionary<string, string>(character.Replace);
                            if (to == face) replace.Remove(face);
                            else replace[face] = to;
                            Change(character with { Replace = replace });
                        })))]))),
            new Live(() => new { Mine()?.Second, making = Making(), finished = Finished() }, () => Mine()?.Second is not { } second ? null
                : Kit.Card("重做和補圖", "用原本切好的圖重做一次，大約兩分鐘，不用切圖額度。名字、個性和聲音都留著，沒做成功的話角色還是原本的樣子。", null,
                    [.. Remake(second)])),
            new Live(() => Service.State?.Speech.Voices, () => Service.State?.Speech is not { } speech ? null : Kit.Card("聲音", "換成這個角色時，會自動換成這個聲音。", null, Kit.Item("配的聲音",
                Kit.Picker("聲音", [.. speech.Voices.Any(v => v.Id == character.Voice) ? Array.Empty<Kit.Choice>() : [new(character.Voice, "還沒配，用目前選的")], .. VoiceCard.Choices(speech.Voices)], character.Voice, id => Change(character with { Voice = id })),
                Kit.Button("試聽", () => Ui.Run(async () =>
                {
                    try { await Service.Preview(character.Voice); }
                    catch (Exception error) { note = error.Message; Ui.Refresh(); }
                })).Unless(() => character.Voice.Length == 0)))));

        return SheetView.Build(null, body, Kit.Row(8, Kit.Danger("刪除這個角色…", () => Dashboard.Ask($"刪除「{character.Name}」？", "角色檔和調好的個性會移到資源回收筒，後悔了可以從那裡放回去。", ("移到資源回收筒", true, Remove))),
            Kit.Button("匯出模型…", () => { }).Busy(Export).Tip("存成一個檔案，連同個性、表情和配的聲音。對方匯入就能用；參考圖、畫風和金鑰都不在裡面"),
            Kit.Say(() => exported, 13).One().Muted().Fill(), Kit.Main("完成", Dashboard.Dismiss)));
    }
}
