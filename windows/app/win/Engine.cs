// 角色引擎的包裝：載入角色、設定參數、推進時間、畫成一張圖。引擎本身是 C 介面，指標只留在這個檔案裡。對應 src/engine.rs。
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Media.Imaging;
using static PSD2Live.Runtime.P2lNative;

namespace AssistantSpeakerForCDesktop;

/// <summary>一張貼圖：預乘透明度的 BGRA。</summary>
sealed record Texture(int Width, int Height, byte[] Pixels)
{
    /// <summary>解開 PNG，每次縮一半，直到最長邊不超過 limit：視窗很小，用原尺寸只會多佔記憶體。</summary>
    public static Texture Decode(byte[] png, int limit)
    {
        var frame = BitmapFrame.Create(new MemoryStream(png), BitmapCreateOptions.PreservePixelFormat | BitmapCreateOptions.IgnoreColorProfile, BitmapCacheOption.None);
        BitmapSource image = new FormatConvertedBitmap(frame, PixelFormats.Pbgra32, null, 0); // 先預乘再縮，透明邊緣才不會混進雜色
        var scale = 1.0;
        while (Math.Max(frame.PixelWidth, frame.PixelHeight) * scale > limit) scale /= 2;
        if (scale < 1) image = new TransformedBitmap(image, new ScaleTransform(scale, scale));
        var pixels = new byte[image.PixelWidth * image.PixelHeight * 4];
        image.CopyPixels(pixels, image.PixelWidth * 4, 0);
        return new(image.PixelWidth, image.PixelHeight, pixels);
    }
}

/// <summary>畫面取景：角色座標乘上 Scale 再加位移，就是視窗像素。</summary>
readonly record struct Framing(float Scale, float X, float Y)
{
    public static Framing Of(float center, float face, float top, float width)
    {
        var scale = width / (Math.Max(face, 1) * 2.7f);
        return new(scale, width / 2 - center * scale, width * 0.028f - top * scale);
    }

    /// <summary>三個數字都跟視窗的寬度成正比，所以寬度 1 的取景放大就是任何大小的。</summary>
    public Framing Times(float width) => new(Scale * width, X * width, Y * width);
}

/// <summary>一個角色。同一時間只能有一條執行緒使用。</summary>
sealed class Rig : IDisposable
{
    private const uint Blink = 1, Breath = 2, LipSync = 8;

    public nint Handle { get; private set; }

    public Rig(string path)
    {
        var error = new byte[512];
        Handle = p2l_rig_load_file(Encoding.UTF8.GetBytes(path + '\0'), 1, error, (nuint)error.Length);
        if (Handle == 0) throw new InvalidDataException(Text(error));
        p2l_behaviors(Handle, Blink | Breath | LipSync);
        p2l_behavior_strength(Handle, 0.35f, 0, 0);
        p2l_evaluate(Handle);
    }

    internal static string Text(byte[] error) => Encoding.UTF8.GetString(error, 0, Array.IndexOf(error, (byte)0) is >= 0 and var end ? end : error.Length);

    /// <summary>引擎內部出錯後，這個角色就不能再用了；回傳原因。</summary>
    public string? Failure => Marshal.PtrToStringUTF8(p2l_rig_failure(Handle)) is { Length: > 0 } text ? text : null;

    public void Update(float seconds) => p2l_update(Handle, seconds);

    /// <summary>參數的編號與預設值；角色沒有這個參數就是 null。</summary>
    public (uint Index, float Default)? Parameter(string id)
    {
        var index = p2l_parameter_index(Handle, Encoding.UTF8.GetBytes(id + '\0'));
        return index >= 0 && p2l_parameter_range(Handle, (uint)index, out _, out _, out var standard) ? ((uint)index, standard) : null;
    }

    public void Set(uint index, float value) => p2l_set_parameter(Handle, index, value);
    public void Mouth(float open) => p2l_lip_sync(Handle, Math.Clamp(open, 0, 1));
    public void Wind(float x) => p2l_physics_wind(Handle, x, 0);

    public Texture[] Textures(int limit)
    {
        var all = new Texture[p2l_texture_count(Handle)];
        for (uint index = 0; index < all.Length; index++)
        {
            var data = p2l_texture_png(Handle, index, out var length, out _, out _);
            if (data == 0) throw new InvalidDataException($"第 {index} 張貼圖不是內嵌的 PNG");
            var png = new byte[(int)length];
            Marshal.Copy(data, png, 0, png.Length);
            all[index] = Texture.Decode(png, limit);
        }
        return all;
    }

    private (float Left, float Top, float Right)? Bounds(Func<string, bool> wanted)
    {
        (float Left, float Top, float Right)? found = null;
        for (uint index = 0; index < p2l_mesh_count(Handle); index++)
        {
            if (Marshal.PtrToStringUTF8(p2l_mesh_id(Handle, index)) is not { } id || !wanted(id.ToLowerInvariant())) continue;
            if (!p2l_mesh_bounds(Handle, index, out var left, out var top, out var right, out _)) continue;
            found = found is { } f ? (Math.Min(f.Left, left), Math.Min(f.Top, top), Math.Max(f.Right, right)) : (left, top, right);
        }
        return found;
    }

    /// <summary>以臉為中心取上半身，視窗寬度當作 1。找不到臉的圖層時，用整個角色的寬度估。</summary>
    public Framing UpperBody()
    {
        var all = Bounds(_ => true) ?? (0, 0, 1);
        return Bounds(id => id.Contains("face")) is { } face
            ? Framing.Of((face.Left + face.Right) / 2, face.Right - face.Left, all.Top, 1)
            : Framing.Of((all.Left + all.Right) / 2, (all.Right - all.Left) / 3, all.Top, 1);
    }

    public void Dispose()
    {
        if (Handle != 0) p2l_rig_free(Handle);
        Handle = 0;
    }
}

/// <summary>畫圖用的裝置。每一張都讀回成像素，交給系統放到桌面上。</summary>
sealed class Canvas2D : IDisposable
{
    private const int Bgra = 0, Trilinear = 2;
    /// <summary>這麼多像素寬才畫得出最細的線，Mac 版就是固定畫這麼多。</summary>
    private const int Enough = 500;

    private readonly nint device, target;
    private uint[] pages = [];
    private byte[] large = [];

    /// <summary>優先用顯示卡，幾乎不佔 CPU，記憶體也比較省；沒有顯示卡或 plain 時用 CPU 畫。</summary>
    public Canvas2D(bool plain = false)
    {
        device = plain ? 0 : Card();
        if (device == 0) device = p2l_gpu_create_software();
        if (device == 0) throw new InvalidOperationException("引擎沒有回應");
        target = p2l_gpu_target_create(device);
    }

    /// <summary>用顯示卡畫的。</summary>
    public bool OnCard => p2l_gpu_backend(device) == GPU_BACKEND_D3D12;

    /// <summary>系統預設的顯示卡；沒有或太舊時是 0。</summary>
    private static unsafe nint Card()
    {
        var (card, queue) = ((nint)0, (nint)0);
        try
        {
            if (D3D12CreateDevice(0, 0xB000, new("189819f1-1db6-4b57-be54-1821339b85f7"), out card) < 0) return 0;
            var kind = stackalloc int[4]; // 一般的佇列，設定全部是 0
            var id = new Guid("0ec870a6-5d7e-4c22-8cfc-5baae07616ed");
            var create = (delegate* unmanaged[Stdcall]<nint, int*, Guid*, nint*, int>)(*(nint**)card)[8]; // ID3D12Device::CreateCommandQueue
            if (create(card, kind, &id, &queue) < 0) return 0;
            var error = new byte[256];
            var found = p2l_gpu_create_d3d12((ulong)card, (ulong)queue, error, (nuint)error.Length);
            // 沒有顯示卡時，系統會給一個用 CPU 模擬的，比引擎自己用 CPU 畫還慢
            if (found == 0 || Marshal.PtrToStringUTF8(p2l_gpu_adapter_name(found)) != "Microsoft Basic Render Driver") return found;
            p2l_gpu_destroy(found);
            return 0;
        }
        catch (Exception error) when (error is DllNotFoundException or EntryPointNotFoundException)
        {
            return 0;
        }
        finally
        {
            if (queue != 0) Marshal.Release(queue); // 引擎自己另外拿了一份
            if (card != 0) Marshal.Release(card);
        }
    }

    [DllImport("d3d12.dll")] private static extern int D3D12CreateDevice(nint adapter, int level, in Guid kind, out nint device);

    public void Upload(Rig rig, int limit)
    {
        var textures = rig.Textures(limit);
        foreach (var page in pages) p2l_gpu_free_texture(device, page);
        pages = [.. textures.Select(t => p2l_gpu_upload_texture(device, t.Pixels, (uint)t.Width, (uint)t.Height, Bgra, true, Trilinear))];
    }

    /// <summary>
    /// 一般縮放的螢幕上，閉起來的嘴巴只有半個像素粗，引擎的邊緣柔化又沒有作用，線沒壓到像素中心就整格不見。
    /// 所以像素不夠時先畫兩倍大再縮回來。用 CPU 畫的話來不及，維持原本的大小。
    /// </summary>
    public bool Draw(Rig rig, Framing framing, int width, int height, byte[] pixels)
    {
        if (!OnCard || width >= Enough) return Once(rig, framing, width, height, pixels);
        if (large.Length != pixels.Length * 4) large = new byte[pixels.Length * 4];
        if (!Once(rig, framing.Times(2), width * 2, height * 2, large)) return false;
        Halve(MemoryMarshal.Cast<byte, uint>(large), MemoryMarshal.Cast<byte, uint>(pixels), width);
        return true;
    }

    /// <summary>長寬各縮一半，四個像素取平均。width 是縮好之後的寬。像素要先預乘，透明邊緣才不會混進雜色。</summary>
    internal static void Halve(ReadOnlySpan<uint> large, Span<uint> small, int width)
    {
        const uint half = 0x00FF00FF; // 一次算兩個顏色，中間空出來的位數剛好放得下加總
        for (var row = 0; row < small.Length / width; row++)
        {
            var upper = large.Slice(row * width * 4, width * 2);
            var lower = large.Slice(row * width * 4 + width * 2, width * 2);
            var to = small.Slice(row * width, width);
            for (var x = 0; x < to.Length; x++)
            {
                var (a, b, c, d) = (upper[x * 2], upper[x * 2 + 1], lower[x * 2], lower[x * 2 + 1]);
                var even = (a & half) + (b & half) + (c & half) + (d & half) + 0x00020002;
                var odd = (a >> 8 & half) + (b >> 8 & half) + (c >> 8 & half) + (d >> 8 & half) + 0x00020002;
                to[x] = even >> 2 & half | (odd >> 2 & half) << 8;
            }
        }
    }

    private bool Once(Rig rig, Framing framing, int width, int height, byte[] pixels) =>
        p2l_gpu_target_ensure(device, target, (uint)width, (uint)height, 4, 1, out _, out _, out _, out _)
        && p2l_gpu_draw_rig(device, target, rig.Handle, pages, (uint)pages.Length, (uint)width, (uint)height, framing.Scale, framing.X, framing.Y)
        && p2l_gpu_target_read_pixels(device, target, (uint)width, (uint)height, pixels);

    public void Dispose()
    {
        p2l_gpu_target_destroy(device, target);
        p2l_gpu_destroy(device);
    }
}
