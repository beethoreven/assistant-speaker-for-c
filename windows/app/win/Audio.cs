// 播放一段聲音，並算好每一刻的嘴型。對應 src/mac/audio.rs。
// Windows 這邊收到的都是 WAV（背景服務跟微軟要的就是這種格式），用系統內建的 waveOut 播放：它問得到播到哪裡，才對得上嘴。
using System.Buffers.Binary;
using System.Runtime.InteropServices;

namespace AssistantSpeakerForCDesktop;

sealed class Playback : IDisposable
{
    [StructLayout(LayoutKind.Sequential, Pack = 1)]
    internal struct Format { public ushort Tag, Channels; public uint Rate, Bytes; public ushort Block, Bits, Extra; }

    [StructLayout(LayoutKind.Sequential)]
    private struct Header { public nint Data; public uint Length, Recorded; public nint User; public uint Flags, Loops; public nint Next, Reserved; }

    [StructLayout(LayoutKind.Sequential)]
    private struct Time { public uint Kind, Value, More; }

    private const uint Default = uint.MaxValue, Done = 1, Samples = 2, Bytes = 4;

    private readonly nint device, header;
    private readonly Format format;
    private readonly Lips lips;
    private readonly long started = Environment.TickCount64;
    private bool closed;

    public double Seconds { get; }

    /// <summary>開始播放；播不了就丟出原因。</summary>
    public Playback(string path)
    {
        var (sound, from, length) = Open(File.ReadAllBytes(path), out format);
        var samples = new float[length / format.Block];
        for (var at = 0; at < samples.Length; at++) samples[at] = BinaryPrimitives.ReadInt16LittleEndian(sound.AsSpan(from + at * format.Block)) / 32768f; // 只看第一個聲道
        lips = new(samples, format.Rate);
        Seconds = samples.Length / (double)format.Rate;
        // 自動測試用：照樣播放和對嘴，只是沒有聲音
        if (Environment.GetEnvironmentVariable("ASSISTANT_SPEAKER_FOR_C_DESKTOP_MUTED") is { Length: > 0 }) Array.Clear(sound, from, length);

        if (waveOutOpen(out device, Default, format, 0, 0, 0) != 0) throw new IOException("這台電腦現在沒有可以用的喇叭");
        header = Marshal.AllocHGlobal(Marshal.SizeOf<Header>() + length);
        var data = header + Marshal.SizeOf<Header>();
        Marshal.Copy(sound, from, data, length);
        Marshal.StructureToPtr(new Header { Data = data, Length = (uint)length }, header, false);
        if (waveOutPrepareHeader(device, header, Marshal.SizeOf<Header>()) == 0 && waveOutWrite(device, header, Marshal.SizeOf<Header>()) == 0) return;
        Dispose();
        throw new IOException("無法開始播放");
    }

    /// <summary>找出聲音資料在檔案裡的位置。</summary>
    internal static (byte[] File, int From, int Length) Open(byte[] file, out Format format)
    {
        static Exception Bad() => new InvalidDataException("聲音格式不支援");
        format = default;
        if (file.Length < 12 || !file.AsSpan(0, 4).SequenceEqual("RIFF"u8) || !file.AsSpan(8, 4).SequenceEqual("WAVE"u8)) throw Bad();
        for (var at = 12; at + 8 <= file.Length;)
        {
            var name = file.AsSpan(at, 4);
            var length = (int)Math.Min(BinaryPrimitives.ReadUInt32LittleEndian(file.AsSpan(at + 4)), (uint)(file.Length - at - 8));
            if (name.SequenceEqual("fmt "u8) && length >= 16)
            {
                format = MemoryMarshal.Read<Format>([.. file.AsSpan(at + 8, 16), 0, 0]);
                // 0xFFFE 是同一種格式的另一種寫法，真正的種類寫在後面
                if (format.Tag == 0xFFFE && length >= 26) format.Tag = BinaryPrimitives.ReadUInt16LittleEndian(file.AsSpan(at + 8 + 24));
            }
            else if (name.SequenceEqual("data"u8))
            {
                if (format.Tag != 1 || format.Bits != 16 || format.Channels == 0 || format.Rate == 0) throw Bad();
                format.Block = (ushort)(format.Channels * 2);
                format.Bytes = format.Rate * format.Block;
                return (file, at + 8, length - length % format.Block);
            }
            at += 8 + length + length % 2;
        }
        throw Bad();
    }

    /// <summary>說到一半拔掉唯一的喇叭時，系統不一定會說播完了，所以時間過了也算；多等的幾秒留給藍牙喇叭醒來。</summary>
    public bool Playing => !closed && (Marshal.PtrToStructure<Header>(header).Flags & Done) == 0 && Environment.TickCount64 - started < Seconds * 1000 + 5000;

    public float Mouth
    {
        get
        {
            var time = new Time { Kind = Samples };
            if (closed || waveOutGetPosition(device, ref time, Marshal.SizeOf<Time>()) != 0) return 0;
            return lips.At(time.Kind switch { Samples => time.Value, Bytes => time.Value / (double)format.Block, _ => 0 } / format.Rate);
        }
    }

    public void Dispose()
    {
        if (closed) return;
        closed = true;
        waveOutReset(device);
        waveOutUnprepareHeader(device, header, Marshal.SizeOf<Header>());
        waveOutClose(device);
        Marshal.FreeHGlobal(header);
    }

    [DllImport("winmm.dll")] private static extern uint waveOutOpen(out nint device, uint which, in Format format, nint callback, nint instance, uint flags);
    [DllImport("winmm.dll")] private static extern uint waveOutPrepareHeader(nint device, nint header, int size);
    [DllImport("winmm.dll")] private static extern uint waveOutUnprepareHeader(nint device, nint header, int size);
    [DllImport("winmm.dll")] private static extern uint waveOutWrite(nint device, nint header, int size);
    [DllImport("winmm.dll")] private static extern uint waveOutReset(nint device);
    [DllImport("winmm.dll")] private static extern uint waveOutClose(nint device);
    [DllImport("winmm.dll")] private static extern uint waveOutGetPosition(nint device, ref Time time, int size);
}
