// 整理 skill 的分類：兩層，由使用者自己決定。改的只是分類，skill 本身不動。對應 ui/Categories.swift。
namespace AssistantSpeakerForCDesktop;

/// <summary>把一個 skill 放進還不存在的分類。</summary>
static class NewCategory
{
    public static void Open(Skill skill, string[] groups, Action<string, string> done)
    {
        var (group, sub) = (Kit.Field("大分類"), Kit.Field("細分"));
        bool Empty() => group.Text.Trim().Length == 0 || sub.Text.Trim().Length == 0;
        void Go()
        {
            if (Empty()) return;
            Dashboard.Dismiss();
            done(group.Text, sub.Text);
        }
        foreach (var field in new[] { group, sub }) field.Enter(Go).TextChanged += (_, _) => Ui.Refresh();
        Dashboard.Sheet(Kit.Column(14, Kit.Head($"把「{skill.Name}」放進新的分類"),
            Kit.Row(8, group.Fill(), groups.Length == 0 ? null : Kit.Menu("現有的", () => groups.Select(name => new Kit.Entry(name, () => group.Text = name)))),
            sub, Kit.Row(8, Kit.Spacer(), Kit.Button("取消", Dashboard.Dismiss), Kit.Main("放進去", Go).Unless(Empty))).Space(22, 20, 22, 22), 420);
    }
}

/// <summary>改名、刪除、換順序。按「儲存」才算數。</summary>
static class CategoryEditor
{
    private sealed class Sub(string name, string[] skills) { public string Name = name; public readonly string[] Skills = skills; }
    private sealed class Group(string name, List<Sub> subs) { public string Name = name; public readonly List<Sub> Subs = subs; }

    public static void Open(Skills.Group[] now, Action saved, Action? closing = null)
    {
        var groups = now.Select(g => new Group(g.Name, [.. g.Subs.Select(s => new Sub(s.Name, s.Names))])).ToList();
        var (problem, working, round) = ("", false, 0);

        void Change(Action act) // 增減和換順序才重畫；打字時不能重畫，不然游標會跑掉
        {
            act();
            round++;
            Ui.Refresh();
        }

        TextBox Name(string hint, string name, Action<string> set) => Kit.Field(hint, name).With(f => f.TextChanged += (_, _) => set(f.Text));

        UIElement Buttons<T>(List<T> list, T item, string name)
        {
            var at = list.IndexOf(item);
            void Move(int by) => Change(() => { list.RemoveAt(at); list.Insert(at + by, item); });
            return Kit.Row(9, Kit.Mark("\uE70E", $"{name} 往上移", () => Move(-1)).With(b => b.IsEnabled = at > 0), Kit.Mark("\uE70D", $"{name} 往下移", () => Move(1)).With(b => b.IsEnabled = at < list.Count - 1),
                Kit.Mark("\uE74D", $"刪除 {name}", () => Change(() => list.Remove(item))));
        }

        UIElement Row(Group group) => Kit.Card([
            Kit.Row(12, Name("大分類的名稱", group.Name, text => group.Name = text).With(f => f.FontWeight = FontWeights.SemiBold).Fill(), Buttons(groups, group, group.Name)),
            .. group.Subs.Select(sub => Kit.Row(12, Name("細分的名稱", sub.Name, text => sub.Name = text).Fill(),
                Kit.Caption($"{sub.Skills.Length} 個").Muted().Wide(38).With(t => t.TextAlignment = TextAlignment.Right), Buttons(group.Subs, sub, sub.Name)).Space(18, 0, 0, 0)),
            Kit.Words("加一個細分", () => Change(() => group.Subs.Add(new("", [])))).Space(18, 0, 0, 0),
        ]);

        async Task Save()
        {
            (problem, working) = ("", true);
            Ui.Refresh();
            try
            {
                await Service.Post("/api/skills/categories", new
                {
                    categories = groups.Select(g => new { name = g.Name, subs = g.Subs.Select(s => new { name = s.Name, skills = s.Skills }) }),
                    // 打開時的樣子。整理到一半，另一台的修改剛好進來的話，背景服務靠它把兩邊合在一起
                    before = now.Select(g => new { name = g.Name, subs = g.Subs.Select(s => new { name = s.Name, skills = s.Names }) }),
                });
                Dashboard.Dismiss();
                saved();
            }
            catch (Exception error)
            {
                problem = Service.Explain(error);
            }
            working = false;
            Ui.Refresh();
        }

        Dashboard.Sheet(SheetView.Build(Kit.Row(12, Kit.Text("整理分類", 17, true).Fill(), Kit.Button("加一個大分類", () => Change(() => groups.Add(new("", [new("", [])]))))),
            new Live(() => round, () => groups.Count == 0 ? Kit.Text("還沒有分類。").Muted() : Kit.Column(14, [.. groups.Select(Row)])),
            Kit.Row(14, new Live(() => problem, () => problem.Length > 0 ? Kit.Warn(problem) : Kit.Callout("刪掉分類，裡面的 skill 會變成未分類，不會被刪除。").Muted()).Fill(),
                Kit.Button("取消", Dashboard.Dismiss), Kit.Main("儲存", () => Ui.Run(Save)).Unless(() => working))), 600, 600, closing);
    }
}
