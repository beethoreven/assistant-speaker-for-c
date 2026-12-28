// 表演的執行緒：擁有角色、表情與聲音，決定每一刻的樣子並畫到人物的視窗。對應 src/mac/render.rs。
//
// 畫圖和等待都會卡住執行緒，放在主執行緒會讓選單和拖曳沒有反應，所以獨立一條。
using System.Collections.Concurrent;
using System.Diagnostics;
using System.Runtime.InteropServices;

namespace AssistantSpeakerForCDesktop;

sealed class Performer
{
    /// <summary>人物視窗的高是寬的幾倍。</summary>
    public const double Ratio = 1.32;
    private const int TextureLimit = 2048;
    private const double BusyRate = 30, IdleRate = 15;
    /// <summary>表情靠近目標的時間常數（秒）：大約三倍時間後看起來就到位。</summary>
    private const float FaceTime = 0.14f;
    /// <summary>一則回覆分成好幾段播放；停這麼久還沒有下一段，就當作對方已經不在了。</summary>
    private const double NextPartWithin = 20;

    /// <summary>目前表演的角色。parameters：參數名稱 → 編號、預設值、目前的值。</summary>
    private sealed class Actor(string id, Rig rig, Faces faces) : IDisposable
    {
        public readonly string Id = id;
        public readonly Rig Rig = rig;
        /// <summary>載入時的樣子算一次就好：每一格重算的話，臉一動畫面就跟著晃。</summary>
        public readonly Framing Framing = rig.UpperBody();
        public Faces Faces = faces;
        private readonly Dictionary<string, (uint Index, float Default, float Now)> parameters = [];
        private float mouth;

        /// <summary>換個性：用到的參數可能變多，目前的樣子接著動，不會跳一下。</summary>
        public void Restyle(Profile profile)
        {
            Faces = new(profile);
            foreach (var name in Faces.Parameters())
                if (!parameters.ContainsKey(name) && Rig.Parameter(name) is { } found) parameters[name] = (found.Index, found.Default, found.Default);
        }

        /// <summary>往目標表情靠近一步並推進動作，回傳表情是否還在變。exact：照原本的樣子做，不換成這個角色的替代表情。</summary>
        public bool Step(string wanted, bool exact, float voice, float seconds, float time)
        {
            var goal = exact ? Faces.Exact(wanted) : Faces.Pick(wanted).Face;
            var share = 1 - MathF.Exp(-seconds / FaceTime);
            var moving = false;
            foreach (var (name, (index, standard, now)) in parameters)
            {
                var target = goal.GetValueOrDefault(name, standard);
                moving |= Math.Abs(target - now) > 0.01f;
                var next = now + (target - now) * share;
                parameters[name] = (index, standard, next);
                Rig.Set(index, next);
            }
            mouth += (Faces.MouthOf(goal) - mouth) * share;
            Rig.Mouth(Math.Max(voice, mouth));
            Rig.Wind((MathF.Sin(time * 0.55f) + 0.5f * MathF.Sin(time * 1.27f)) * 0.35f); // 頭不動，只讓頭髮輕輕飄
            Rig.Update(seconds);
            return moving;
        }

        public void Dispose() => Rig.Dispose();
    }

    private readonly Figure figure;
    private readonly BlockingCollection<Action> messages = [];
    private readonly Mood mood = new(Now);
    private (int Width, int Height) size;
    private byte[] pixels = [];
    private Canvas2D? canvas;
    /// <summary>畫圖的裝置壞掉過幾次。</summary>
    private int lost;
    private Actor? actor;
    private (Playback Sound, TaskCompletionSource<string?> Done)? speaking;
    private double? silentSince;
    private bool visible, sharp, ended;
    private double last = Now, next = Now;
    private float rate;

    /// <summary>要讓使用者知道的事；開始說一段話、會說幾秒；說完了。都在這條執行緒上呼叫。</summary>
    public required Action<string> Failed { private get; init; }
    public required Action<string, double> Saying { private get; init; }
    public required Action Silent { private get; init; }

    private static double Now => Stopwatch.GetTimestamp() / (double)Stopwatch.Frequency;

    public Performer(Figure figure)
    {
        this.figure = figure;
        var box = figure.Bounds;
        size = (box.Width, box.Height);
    }

    public void Start() => new Thread(Run) { IsBackground = true, Name = "performer" }.Start();

    // ---- 其他執行緒叫它做的事 ----

    private void Send(Action work) => messages.Add(work);

    public void Load(Avatar avatar) => Send(() =>
    {
        Rig? rig = null;
        try
        {
            canvas ??= new();
            rig = new(avatar.Model);
            var fresh = new Actor(avatar.Id, rig, new(avatar.Profile));
            fresh.Restyle(avatar.Profile);
            canvas.Upload(rig, TextureLimit);
            actor?.Dispose();
            actor = fresh;
            GC.Collect(); // 解開的貼圖有好幾十 MB；載入角色很少發生，直接還回去
        }
        catch (Exception error)
        {
            rig?.Dispose();
            Failed(error is DllNotFoundException ? "人物引擎的檔案不見了，請重新安裝語音助教。" : $"無法載入「{avatar.Name}」：{error.Message}");
        }
    });

    /// <summary>只換個性，角色檔沒變。</summary>
    public void Restyle(Avatar avatar) => Send(() => { if (actor?.Id == avatar.Id) actor.Restyle(avatar.Profile); });
    public void TryFace(string name) => Send(() => mood.TryOn(name, Now));
    /// <summary>接上的對話裡有沒有人正在忙。</summary>
    public void Busy(bool busy) => Send(() => mood.Busy(busy, Now));
    public void Work(string session, Work work) => Send(() => mood.Work(session, work, Now));
    public void Resize(int width, int height) => Send(() => size = (width, height));

    public void Visible(bool on) => Send(() =>
    {
        visible = on;
        last = next = Now; // 藏起來的時間不算，免得一出現就跳一大步
    });

    /// <summary>播完才結束；回傳沒播成的原因。</summary>
    public Task<string?> Play(string path, string? face, string? text)
    {
        var done = new TaskCompletionSource<string?>(TaskCreationOptions.RunContinuationsAsynchronously);
        Send(() =>
        {
            if (ended)
            {
                done.SetResult("語音助教正在結束");
                return;
            }
            Finish(); // 被打斷不是失敗，對方不需要重播
            try
            {
                var sound = new Playback(path);
                mood.Speak(face, Now);
                if (!string.IsNullOrEmpty(text)) Saying(text, sound.Seconds);
                speaking = (sound, done);
                silentSince = null;
                next = Now;
            }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException or InvalidDataException or ArgumentException)
            {
                done.SetResult(error.Message);
            }
        });
        return done.Task;
    }

    public void Stop() => Send(() =>
    {
        Finish();
        silentSince = null;
        mood.Quiet(Now);
        Silent();
    });

    /// <summary>App 要結束了：停下來，之後的都不播。停好了才算做完。</summary>
    public Task End()
    {
        var reply = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        Send(() =>
        {
            ended = true;
            Finish();
            reply.SetResult();
        });
        return reply.Task;
    }

    public Task<(string Face, bool Speaking, float Rate)> Report()
    {
        var reply = new TaskCompletionSource<(string, bool, float)>(TaskCreationOptions.RunContinuationsAsynchronously);
        Send(() =>
        {
            var wanted = mood.Face(Now);
            reply.SetResult((actor?.Faces.Pick(wanted).Name ?? wanted, speaking is not null, visible ? rate : 0));
        });
        return reply.Task;
    }

    // ---- 這條執行緒自己的 ----

    private void Finish()
    {
        if (speaking is not { } current) return;
        speaking = null;
        current.Sound.Dispose();
        current.Done.SetResult(null);
    }

    private void Run()
    {
        var (counted, frames) = (Now, 0);
        while (true)
        {
            // 看不見又沒在說話時完全不用動，只等下一個指令
            var wait = visible || speaking is not null ? Math.Max((int)Math.Ceiling((next - Now) * 1000), 0) : Timeout.Infinite;
            if (messages.TryTake(out var work, wait))
            {
                work();
                continue;
            }
            var now = Now;
            var moving = Step(now, ref frames);
            if (now - counted >= 2) (rate, counted, frames) = (frames / (float)(now - counted), now, 0);
            var busy = speaking is not null || moving;
            Sharpen(busy);
            next = Math.Max(next + 1 / (busy ? BusyRate : IdleRate), now);
        }
    }

    private bool Step(double now, ref int frames)
    {
        var seconds = (float)Math.Min(now - last, 0.1);
        last = now;
        var voice = 0f;
        if (speaking is { } current)
        {
            if (current.Sound.Playing)
            {
                voice = current.Sound.Mouth;
            }
            else
            {
                Finish();
                silentSince = now; // 段與段之間保持說話的表情，等對方送來下一段或 stop
            }
        }
        if (silentSince is { } since && now - since > NextPartWithin)
        {
            mood.Quiet(now);
            Silent();
            silentSince = null;
        }
        if (actor is null || canvas is null) return false;
        var wanted = mood.Face(now);
        var moving = actor.Step(wanted, mood.Trying(now), voice, seconds, (float)(now % 10_000));
        if (actor.Rig.Failure is { } reason)
        {
            Failed($"角色「{actor.Id}」發生錯誤：{reason}");
            actor.Dispose();
            actor = null;
            return false;
        }
        if (!visible) return moving;
        var (width, height) = size;
        if (pixels.Length != width * height * 4) pixels = new byte[width * height * 4];
        if (!canvas.Draw(actor.Rig, actor.Framing.Times(width), width, height, pixels))
        {
            // 顯示卡的驅動程式更新或重設之後，原本的裝置就不能用了：換一個新的，再壞就改用 CPU 畫
            if (lost++ > 1) return false;
            canvas.Dispose();
            canvas = new(plain: lost > 1);
            canvas.Upload(actor.Rig, TextureLimit);
            return true;
        }
        if (figure.Paint(pixels, width, height)) frames++;
        return moving;
    }

    /// <summary>系統的計時預設只準到 15 毫秒，動作會一頓一頓；說話和換表情時才調準，平常省電。</summary>
    private void Sharpen(bool on)
    {
        if (sharp == on) return;
        sharp = on;
        if (on) timeBeginPeriod(1);
        else timeEndPeriod(1);
    }

    [DllImport("winmm.dll")] private static extern uint timeBeginPeriod(uint milliseconds);
    [DllImport("winmm.dll")] private static extern uint timeEndPeriod(uint milliseconds);
}
