// 現在該做什麼表情：使用者在試的最優先，再來是說話時的標註，其次是 Claude 的工作狀態，最後是閒置多久。對應 src/mood.rs。
namespace AssistantSpeakerForCDesktop;

enum Work { Thinking, Done, /// <summary>出錯，或需要使用者處理。</summary>
    Asking }

/// <summary>時間一律由外面給（秒），測試才不用真的等。</summary>
sealed class Mood(double start)
{
    private const double DoneFor = 6, AskingFor = 25;
    /// <summary>試做一種表情給使用者看多久。</summary>
    private const double TryFor = 4;
    private const double SleepyAfter = 10 * 60;
    /// <summary>沒收到結束通知（例如程式被關掉）時，最多「思考」這麼久。</summary>
    private const double ThinkingLimit = 15 * 60;

    private readonly HashSet<string> thinking = [];
    private double thinkingSince = start, active = start;
    private (string Face, double Until)? flash, trying;
    private string? speaking;
    /// <summary>接上的對話裡有人正在忙；這是對方隨時回報的，不用猜多久算太久。</summary>
    private bool busy;

    public void Work(string session, Work work, double now)
    {
        active = now;
        if (work == AssistantSpeakerForCDesktop.Work.Thinking)
        {
            thinking.Add(session);
            thinkingSince = now;
            return;
        }
        thinking.Remove(session);
        flash = work == AssistantSpeakerForCDesktop.Work.Done ? ("微笑", now + DoneFor) : ("疑惑", now + AskingFor);
    }

    public void Busy(bool now, double at)
    {
        if (busy == now) return;
        busy = now;
        active = at;
    }

    public void TryOn(string face, double now)
    {
        active = now;
        trying = (face, now + TryFor);
    }

    /// <summary>開始說話；沒有標註表情時用平常的樣子說。</summary>
    public void Speak(string? face, double now)
    {
        active = now;
        speaking = face ?? Faces.Neutral;
    }

    public void Quiet(double now)
    {
        if (speaking is null) return;
        speaking = null;
        active = now;
        flash = null; // 話說完就回到平常，不再補一次「完成」的表情
    }

    /// <summary>正在試做給使用者看的表情。</summary>
    public bool Trying(double now) => trying is { } t && now < t.Until;

    public string Face(double now)
    {
        if (Trying(now)) return trying!.Value.Face;
        trying = null;
        if (speaking is not null) return speaking;
        if (flash is { } f && now < f.Until) return f.Face;
        flash = null;
        if (busy) return "思考";
        if (thinking.Count > 0)
        {
            if (now - thinkingSince < ThinkingLimit) return "思考";
            thinking.Clear();
        }
        return now - active > SleepyAfter ? "想睡" : Faces.Neutral;
    }
}
