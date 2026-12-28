// 表情：共用的表情表，加上每個角色的個性，算出這個角色實際會做的表情。對應 src/face.rs，規則兩邊要一樣。
using System.Text.Json;
using Expression = System.Collections.Generic.Dictionary<string, float>;

namespace AssistantSpeakerForCDesktop;

/// <summary>個性的四個數字，套用在每一種表情上。Smile 0 完全不會笑、1 正常；Energy 小於 1 冷淡、大於 1 誇張；Eyes 是平常眼睛張開的程度；Mouth 是平常嘴角的位置，負的往下。</summary>
record Nature(float Smile = 1, float Energy = 1, float Eyes = 1, float Mouth = 0);

/// <summary>角色個性。全部省略也能用：固定正面、用共用的表情。</summary>
record Profile
{
    public string Name { get; init; } = "";
    /// <summary>固定正面：拿掉所有轉頭、歪頭、轉身的動作。自動綁定的側臉容易變形，所以預設開。</summary>
    public bool FrontOnly { get; init; } = true;
    public Nature Style { get; init; } = new();
    /// <summary>參數的上下限，套用在每一種表情上，例如嘴角永遠不上揚。</summary>
    public Dictionary<string, float[]> Limits { get; init; } = [];
    /// <summary>這個角色不做的表情 → 改做哪一種。</summary>
    public Dictionary<string, string> Replace { get; init; } = [];
    /// <summary>這個角色自己的表情；跟共用的同名時以這裡為準。</summary>
    public Dictionary<string, Expression> Expressions { get; init; } = [];
}

sealed class Faces
{
    public const string Neutral = "平常";
    /// <summary>嘴巴至少張開多少，不是角色的參數。</summary>
    private const string Mouth = "_mouth";
    /// <summary>給使用者看的順序：預設的排最前面，相近的放一起。這裡沒有的（角色自己的）接在後面。</summary>
    private static readonly string[] Order = [Neutral, "微笑", "大笑", "害羞", "驚訝", "認可", "疑惑", "思考", "難過", "生氣", "冷眼", "別開視線", "想睡"];

    private readonly SortedDictionary<string, Expression> all = new(StringComparer.Ordinal);
    private readonly Dictionary<string, string> replace;

    private static Dictionary<string, Expression> Common()
    {
        using var stream = typeof(Faces).Assembly.GetManifestResourceStream("expressions.json")!;
        return JsonSerializer.Deserialize<Dictionary<string, Expression>>(stream)!;
    }

    public Faces(Profile profile)
    {
        replace = profile.Replace;
        foreach (var (name, face) in Common().Concat(profile.Expressions)) all[name] = new(face);
        foreach (var face in all.Values)
        {
            if (profile.Style != new Nature()) Apply(profile.Style, face);
            if (profile.FrontOnly)
                foreach (var id in face.Keys.Where(k => k.StartsWith("ParamAngle") || k.StartsWith("ParamBodyAngle")).ToArray()) face.Remove(id);
            foreach (var (id, limit) in profile.Limits)
                if (limit is [var low, var high]) face[id] = Math.Min(Math.Max(face.GetValueOrDefault(id), low), high);
        }
    }

    private static void Apply(Nature style, Expression face)
    {
        foreach (var (id, value) in face.ToArray())
        {
            face[id] = id switch
            {
                "ParamMouthForm" or Mouth or "ParamBlush" => value, // 臉紅是害羞的重點，再冷淡的角色也看得出來
                _ when id.EndsWith("Smile") => value * Math.Min(style.Smile, 1) * style.Energy,
                _ when id.StartsWith("ParamEye") && id.EndsWith("Open") => 1 + (value - 1) * style.Energy, // 1 是正常張開，縮放的是跟它的差距
                _ => value * style.Energy,
            };
        }
        foreach (var id in new[] { "ParamEyeLOpen", "ParamEyeROpen" }) face[id] = face.GetValueOrDefault(id, 1) * style.Eyes;
        var corner = face.GetValueOrDefault("ParamMouthForm");
        corner = Math.Clamp((corner > 0 ? corner * style.Smile : corner) * style.Energy + style.Mouth, -1, 1);
        face["ParamMouthForm"] = style.Smile <= 0 ? Math.Min(corner, 0) : corner; // 不會笑：嘴角永遠不上揚
    }

    /// <summary>想要的表情 → 這個角色實際做的表情。不認得的名稱回到平常。</summary>
    public (string Name, Expression Face) Pick(string wanted)
    {
        var name = wanted;
        for (var round = 0; round < 4 && replace.TryGetValue(name, out var next); round++) name = next; // 替換可以接替換，但設定寫成循環時要停得下來
        return all.TryGetValue(name, out var face) && !replace.ContainsKey(name) ? (name, face) : (Neutral, all[Neutral]);
    }

    /// <summary>所有表情用到的參數，換表情時沒寫到的要回到預設值。</summary>
    public string[] Parameters() => [.. all.Values.SelectMany(f => f.Keys).Where(id => id != Mouth).Distinct().Order(StringComparer.Ordinal)];

    /// <summary>全部的表情，包含這個角色會改做別種的。</summary>
    public string[] AllNames() => [.. all.Keys.OrderBy(name => Array.IndexOf(Order, name) is >= 0 and var at ? at : Order.Length)];

    /// <summary>Claude 可以標註的表情：這個角色真的會做的。</summary>
    public string[] Names() => [.. AllNames().Where(name => !replace.ContainsKey(name))];

    /// <summary>這個表情原本的樣子，不管這個角色會不會改做別種。使用者要先看過才能決定要不要換掉。</summary>
    public Expression Exact(string name) => all.GetValueOrDefault(name) ?? all[Neutral];

    public static float MouthOf(Expression face) => face.GetValueOrDefault(Mouth);
}
