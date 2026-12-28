// 對嘴、聲音檔和取景。對嘴跟 src/lips.rs、取景跟 src/engine.rs 的測試一一對應。
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace AssistantSpeakerForCDesktop;

[TestClass]
public class VoiceTests
{
    private const int Rate = 24_000;

    private static float[] Tone(double seconds, float volume) => [.. Enumerable.Range(0, (int)(seconds * Rate)).Select(i => MathF.Sin(i * 0.08f) * volume)];

    [TestMethod]
    public void Opens_with_sound_and_closes_in_silence()
    {
        var lips = new Lips([.. Tone(0.5, 0.4f), .. new float[Rate / 2]], Rate);
        Assert.IsGreaterThan(0.7f, lips.At(0.3));
        Assert.IsLessThan(0.05f, lips.At(0.95));
        Assert.AreEqual(0, lips.At(5)); // 聲音結束之後
    }

    [TestMethod]
    public void Quiet_voices_still_open_the_mouth()
    {
        Assert.IsGreaterThan(0.6f, new Lips(Tone(1, 0.03f), Rate).At(0.5));
        Assert.IsLessThan(0.05f, new Lips(Tone(1, 0.001f), Rate).At(0.5)); // 雜訊不算
    }

    private static byte[] Chunk(string name, byte[] data) => [.. System.Text.Encoding.ASCII.GetBytes(name), .. BitConverter.GetBytes(data.Length), .. data, .. new byte[data.Length % 2]];

    private static byte[] Wav(ushort tag, ushort channels, ushort bits, params byte[][] chunks)
    {
        byte[] format = [.. BitConverter.GetBytes(tag), .. BitConverter.GetBytes(channels), .. BitConverter.GetBytes(Rate), .. BitConverter.GetBytes(Rate * channels * bits / 8),
            .. BitConverter.GetBytes((ushort)(channels * bits / 8)), .. BitConverter.GetBytes(bits)];
        if (tag == 0xFFFE) format = [.. format, 22, 0, .. BitConverter.GetBytes(bits), 0, 0, 0, 0, 1, 0, .. new byte[14]];
        return [.. "RIFF\0\0\0\0WAVE"u8, .. Chunk("fmt ", format), .. chunks.SelectMany(c => c)];
    }

    [TestMethod]
    public void Finds_the_sound_in_every_kind_of_wav_the_voices_produce()
    {
        byte[] sound = [1, 0, 2, 0, 3, 0, 4, 0];
        foreach (var file in new[] { Wav(1, 1, 16, Chunk("data", sound)), Wav(1, 2, 16, Chunk("LIST", [9, 9, 9]), Chunk("data", sound)), Wav(0xFFFE, 1, 16, Chunk("data", sound)) })
        {
            var (_, from, length) = Playback.Open(file, out var format);
            CollectionAssert.AreEqual(sound, file[from..(from + length)]);
            Assert.AreEqual((uint)Rate, format.Rate);
        }
        // 邊錄邊寫的檔，長度欄位會是最大值：讀到檔案結尾為止
        var open = Wav(1, 1, 16, Chunk("data", sound));
        BitConverter.GetBytes(uint.MaxValue).CopyTo(open, open.Length - sound.Length - 4);
        Assert.AreEqual(sound.Length, Playback.Open(open, out _).Length);
    }

    [TestMethod]
    public void Refuses_what_it_cannot_play()
    {
        foreach (var file in new[] { "ID3\u0004mp3 檔"u8.ToArray(), Wav(3, 1, 32, Chunk("data", [0, 0, 0, 0])), Wav(1, 1, 16), [] })
            Assert.ThrowsExactly<InvalidDataException>(() => Playback.Open(file, out _));
    }

    [STATestMethod]
    public void Quitting_answers_for_what_was_playing_and_refuses_the_rest()
    {
        var file = Path.GetTempFileName();
        File.WriteAllBytes(file, Wav(1, 1, 16, Chunk("data", new byte[Rate * 2 * 5]))); // 五秒的安靜
        var figure = new Figure(new(0, 0, 10, 10), false); // 沒有叫它出現，畫面上看不到
        var performer = new Performer(figure) { Failed = _ => { }, Saying = (_, _) => { }, Silent = () => { } };
        performer.Start();
        try
        {
            var playing = performer.Play(file, null, null);
            if (playing.Wait(500)) Assert.Inconclusive($"這裡沒辦法播聲音：{playing.Result}");
            Assert.IsTrue(performer.End().Wait(3000));
            Assert.IsTrue(playing.Wait(1000));
            Assert.IsNull(playing.Result); // 不是失敗，對方不用再念一次
            var next = performer.Play(file, null, null);
            Assert.IsTrue(next.Wait(1000), "要結束了還開始播下一段"); // 播到一半就結束的話，對方會再念一次
            Assert.IsNotNull(next.Result);
        }
        finally
        {
            File.Delete(file);
        }
        GC.KeepAlive(figure);
    }

    /// <summary>App 靠這個知道角色載入做完了，不管有沒有成功。</summary>
    [STATestMethod]
    public void A_report_asked_for_after_loading_comes_back_when_loading_is_over()
    {
        var said = "";
        var figure = new Figure(new(0, 0, 10, 10), false); // 沒有叫它出現，畫面上看不到
        var performer = new Performer(figure) { Failed = message => { Thread.Sleep(200); said = message; }, Saying = (_, _) => { }, Silent = () => { } };
        performer.Start();
        performer.Load(new("a", "小青", Path.Combine(Path.GetTempPath(), "沒有這個角色.p2lrt"), new(), default));
        Assert.IsTrue(performer.Report().Wait(TimeSpan.FromSeconds(20)));
        Assert.AreNotEqual("", said);
        GC.KeepAlive(figure);
    }

    // ---- 取景與貼圖 ----

    [TestMethod]
    public void The_face_is_centered_and_the_head_touches_the_top_margin()
    {
        foreach (var framing in new[] { Framing.Of(600, 200, 40, 500), Framing.Of(600, 200, 40, 1).Times(500) })
        {
            Assert.AreEqual(250, 600 * framing.Scale + framing.X, 0.01);
            Assert.AreEqual(14, 40 * framing.Scale + framing.Y, 0.01);
        }
    }

    [TestMethod]
    public void Shrinking_keeps_clear_pixels_from_tinting_the_edge()
    {
        // 左邊紅色，右邊是全透明的綠色
        var image = BitmapSource.Create(2, 2, 96, 96, PixelFormats.Bgra32, null, new byte[] { 0, 0, 255, 255, 0, 255, 0, 0, 0, 0, 255, 255, 0, 255, 0, 0 }, 8);
        var file = new MemoryStream();
        var encoder = new PngBitmapEncoder { Frames = { BitmapFrame.Create(image) } };
        encoder.Save(file);
        var small = Texture.Decode(file.ToArray(), 1);
        Assert.AreEqual((1, 1), (small.Width, small.Height));
        Assert.AreEqual(0, small.Pixels[1], "混進了綠色");
        foreach (var part in new[] { small.Pixels[2], small.Pixels[3] }) Assert.AreEqual(128, part, 1);
        Assert.AreEqual((2, 2), (Texture.Decode(file.ToArray(), 2).Width, Texture.Decode(file.ToArray(), 2).Height));
    }

    [TestMethod]
    public void A_line_thinner_than_a_pixel_gets_lighter_instead_of_disappearing()
    {
        const uint skin = 0xFFC0C8F0, line = 0xFF202040, clear = 0;
        uint[] large =
        [
            skin, skin, line, line, clear, clear,
            line, line, skin, skin, clear, 0xFFFFFFFF,
            skin, skin, skin, skin, 0xFFFFFFFF, 0xFFFFFFFF,
            skin, skin, skin, skin, 0xFFFFFFFF, 0xFFFFFFFF,
        ];
        var small = new uint[6];
        Canvas2D.Halve(large, small, 3);
        CollectionAssert.AreEqual(new uint[] { 0xFF707498, 0xFF707498, 0x40404040, skin, skin, 0xFFFFFFFF }, small); // 線在上半格或下半格都一樣看得到
    }

    private static void NeedsTheEngine()
    {
        if (!System.Runtime.InteropServices.NativeLibrary.TryLoad("p2l_runtime", typeof(Rig).Assembly, null, out _)) Assert.Inconclusive("這裡沒有人物引擎的 DLL");
    }

    [TestMethod]
    public void A_computer_without_a_graphics_card_still_gets_a_figure()
    {
        NeedsTheEngine();
        using var plain = new Canvas2D(plain: true);
        Assert.IsFalse(plain.OnCard);
        using var any = new Canvas2D(); // 有沒有顯示卡都要能建立
    }

    [TestMethod]
    public void A_missing_file_is_an_error_not_a_crash()
    {
        NeedsTheEngine();
        Assert.ThrowsExactly<InvalidDataException>(() => new Rig(@"Z:\沒有\這個\檔案.p2lrt"));
    }

    /// <summary>引擎讀得懂的最小角色檔：一個參數、一個三角形，沒有貼圖。</summary>
    private static byte[] Smallest()
    {
        static byte[] Bytes(params object[] values) => [.. values.SelectMany(value => value switch
        {
            byte one => [one],
            ushort two => BitConverter.GetBytes(two),
            int four => BitConverter.GetBytes(four),
            long eight => BitConverter.GetBytes(eight),
            float real => BitConverter.GetBytes(real),
            _ => (byte[])value,
        })];
        const byte no = 0, yes = 1;
        byte[] numbers = [0, 0, 0, 0], indices = [16, 0, 0, 0]; // 後面接的是一串小數，或一串頂點編號
        (string Name, byte[] Data)[] parts =
        [
            ("STRS", Bytes(2, 0, 1, 2, "AM"u8.ToArray())),
            ("CANV", Bytes(100f, 80f, 0f, 0f, -1f)),
            ("PARM", Bytes(1, 0, 0, -1f, 1f, 0f, no)),
            ("DEFM", Bytes(0)),
            ("PART", Bytes(0)),
            ("MESH", Bytes(1, 1, 1, -1, no, no, 0, (byte)12, -1, no, numbers, 6, 0f, 0f, 10f, 0f, 0f, 10f, numbers, 6, 0f, 0f, 1f, 0f, 0f, 1f, indices, 3, (ushort)0, (ushort)1, (ushort)2,
                ushort.MaxValue, no, 500f, 1f, 1f, 1f, 1f, 0f, 0f, 0f, (ushort)0)),
            ("DRAW", Bytes(-1, 500, no, no, 1, yes, 0)),
        ];
        var table = Bytes("P2LRT\0\0\0"u8.ToArray(), (ushort)2, (ushort)0, 0, parts.Length, 32, 0L);
        byte[] body = [];
        foreach (var (name, data) in parts)
        {
            table = [.. table, .. Bytes(System.Text.Encoding.ASCII.GetBytes(name), (ushort)1, (ushort)1, (long)(32 + 40 * parts.Length + 8 + body.Length), (long)data.Length, (long)data.Length, 0L)];
            body = [.. body, .. data, .. new byte[(16 - data.Length % 16) % 16]];
        }
        return [.. table, .. new byte[8], .. body]; // 每一段都從 16 的倍數開始
    }

    [TestMethod]
    public void A_character_in_use_can_still_be_replaced_renamed_and_deleted()
    {
        NeedsTheEngine();
        var folder = Directory.CreateTempSubdirectory();
        var file = Path.Combine(folder.FullName, "character.p2lrt");
        File.WriteAllBytes(file, Smallest());
        using (File.Open(file, FileMode.Open, FileAccess.Read, FileShare.Read)) Assert.ThrowsExactly<IOException>(() => File.Move(file, file + ".old")); // 占著的話就會失敗
        using var rig = new Rig(file);
        Assert.IsNotNull(rig.Parameter("A")); // 真的載入了
        File.WriteAllBytes(file + ".new", Smallest());
        File.Move(file + ".new", file, overwrite: true); // 重做角色時換掉正在用的
        File.Move(file, file + ".old");
        folder.MoveTo(folder.FullName + "-moved");
        folder.Delete(recursive: true); // 刪角色、移除時連資料一起刪
        rig.Update(0.1f);
        Assert.IsNull(rig.Failure);
    }
}
