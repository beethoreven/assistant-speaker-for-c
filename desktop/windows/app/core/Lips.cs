// 對嘴：把聲音樣本變成每一刻嘴巴該張開多少。對應 src/lips.rs。
namespace AssistantSpeakerForCDesktop;

sealed class Lips
{
    private const int FramesPerSecond = 60;
    private const float Gate = 0.003f; // 約 -50 dB，比這還小聲當成沒有聲音
    private const float PeakFloor = 0.01f;
    private const float PeakDecayPerSecond = 0.5f; // 最大音量慢慢往下降，小聲的句子嘴巴也張得開
    private const float Attack = 0.030f, Release = 0.075f;

    private readonly float[] levels;

    public Lips(ReadOnlySpan<float> samples, double rate)
    {
        var step = (int)Math.Max(rate / FramesPerSecond, 1);
        const float dt = 1f / FramesPerSecond;
        var decay = MathF.Pow(PeakDecayPerSecond, dt);
        var (peak, level) = (PeakFloor, 0f);
        levels = new float[(samples.Length + step - 1) / step];
        for (var index = 0; index < levels.Length; index++)
        {
            var part = samples.Slice(index * step, Math.Min(step, samples.Length - index * step));
            var sum = 0f;
            foreach (var sample in part) sum += sample * sample;
            var rms = MathF.Sqrt(sum / part.Length);
            peak = MathF.Max(MathF.Max(rms, peak * decay), PeakFloor);
            var target = rms < Gate ? 0 : MathF.Pow(rms / peak, 1.4f);
            level += (target - level) * (1 - MathF.Exp(-dt / (target > level ? Attack : Release)));
            levels[index] = level;
        }
    }

    public float At(double seconds) => seconds >= 0 && seconds * FramesPerSecond < levels.Length ? levels[(int)(seconds * FramesPerSecond)] : 0;
}
