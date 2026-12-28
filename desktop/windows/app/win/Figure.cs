// 人物本身的視窗：只有人物的形狀，透明的地方滑鼠直接點到後面。對應 src/mac/mod.rs 裡的 make_panel。
//
// 不用 WPF 的視窗畫人物：引擎畫好的像素可以直接交給系統，少繞顯示晶片兩趟。
using System.Runtime.InteropServices;

namespace AssistantSpeakerForCDesktop;

[StructLayout(LayoutKind.Sequential)]
record struct Box(int Left, int Top, int Right, int Bottom)
{
    public readonly int Width => Right - Left;
    public readonly int Height => Bottom - Top;
    public readonly int Middle => (Left + Right) / 2;
}

/// <summary>建立和操作都在主執行緒；只有 Paint 由畫圖的執行緒呼叫。</summary>
sealed class Figure
{
    private delegate nint Procedure(nint window, uint message, nint wide, nint narrow);

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct Kind
    {
        public int Size, Style;
        public nint Procedure;
        public int ClassExtra, WindowExtra;
        public nint Instance, Icon, Cursor, Background;
        public string? Menu, Name;
        public nint SmallIcon;
    }

    [StructLayout(LayoutKind.Sequential)] private struct Spot { public int X, Y; }
    [StructLayout(LayoutKind.Sequential)] private struct Extent { public int Wide, High; }
    [StructLayout(LayoutKind.Sequential, Pack = 1)] private struct Blend { public byte Operation, Flags, Opacity, Format; }
    [StructLayout(LayoutKind.Sequential)] private struct Bitmap { public int Size, Width, Height; public short Planes, Depth; public int Compression, Bytes, X, Y, Used, Important; }
    [StructLayout(LayoutKind.Sequential)] private struct Screen { public int Size; public Box All, Work; public int Flags; }

    private const string Name = "assistant-speaker-for-c-desktop-figure";
    private const int Topmost = 0x8, ToolWindow = 0x80, NoActivate = 0x8000000, Layered = 0x80000, Popup = unchecked((int)0x80000000);
    private static readonly Guid DisplayState = new("6fe69556-704a-47a0-8f24-c28d936fda47");

    private readonly Procedure procedure; // 系統只記得位址，這裡要留著才不會被回收
    private Spot? grabbed;
    private bool on = true, locked;

    public nint Handle { get; }
    /// <summary>拖動中，或螢幕的設定變了。</summary>
    public Action? Moved, Dropped, Rearranged, Asked;
    /// <summary>看不看得到螢幕：關掉或鎖定的時候不用畫。</summary>
    public Action<bool>? Lit;

    public Figure(Box box, bool top)
    {
        procedure = Handled;
        var kind = new Kind { Size = Marshal.SizeOf<Kind>(), Procedure = Marshal.GetFunctionPointerForDelegate(procedure), Instance = GetModuleHandle(null), Cursor = LoadCursor(0, 32512), Name = Name };
        RegisterClassEx(kind);
        Handle = CreateWindowEx(Layered | ToolWindow | NoActivate | (top ? Topmost : 0), Name, "語音助教", Popup, box.Left, box.Top, box.Width, box.Height, 0, 0, kind.Instance, 0);
        if (Handle == 0) throw new System.ComponentModel.Win32Exception();
        RegisterPowerSettingNotification(Handle, DisplayState, 0);
        WTSRegisterSessionNotification(Handle, 0);
    }

    public Box Bounds
    {
        get
        {
            GetWindowRect(Handle, out var box);
            return box;
        }
    }

    /// <summary>這個視窗所在的螢幕，1 是一般大小。</summary>
    public double Scale => GetDpiForWindow(Handle) / 96.0;

    public void Show(bool on) => ShowWindow(Handle, on ? 4 : 0); // 4：顯示但不搶焦點

    /// <summary>先放下來再放上去：直接要求放到最上層，系統有時會當作已經在最上層而不理會。</summary>
    public void Raise(bool top)
    {
        SetWindowPos(Handle, -2, 0, 0, 0, 0, 0x13);
        if (top) SetWindowPos(Handle, -1, 0, 0, 0, 0, 0x13);
    }

    public void Place(Box box) => SetWindowPos(Handle, 0, box.Left, box.Top, box.Width, box.Height, 0x14);

    /// <summary>某個視窗移到某個位置，不改大小、不搶焦點。</summary>
    public static void Move(nint window, int left, int top) => SetWindowPos(window, 0, left, top, 0, 0, 0x15);

    // ---- 螢幕 ----

    private static Box Work(nint monitor)
    {
        var screen = new Screen { Size = Marshal.SizeOf<Screen>() };
        GetMonitorInfo(monitor, ref screen);
        return screen.Work;
    }

    /// <summary>扣掉工作列之後可以用的範圍。</summary>
    public Box WorkArea => Work(MonitorFromWindow(Handle, 2));

    /// <summary>上次的位置還在某個螢幕上就用它，不然放在主螢幕右下角（例如拔掉外接螢幕之後）。下面留一行字幕的位置。</summary>
    public static Box Placement(Preferences preferences)
    {
        const double edge = 20, caption = 40;
        (int, int) Size(nint monitor)
        {
            var scale = GetDpiForMonitor(monitor, 0, out var dpi, out _) == 0 ? dpi / 96.0 : 1;
            return ((int)Math.Round(preferences.Width * scale), (int)Math.Round(preferences.Width * Performer.Ratio * scale));
        }
        if (preferences.Position is [var x, var y])
        {
            var (wide, high) = Size(MonitorFromPoint(new() { X = (int)x + 60, Y = (int)y - 60 }, 2)); // 大小跟著最近的螢幕；有一部分拖到螢幕外沒關係，看中間就好
            if (MonitorFromPoint(new() { X = (int)x + wide / 2, Y = (int)y - high / 2 }, 0) != 0) return new((int)x, (int)y - high, (int)x + wide, (int)y);
        }
        var main = MonitorFromPoint(default, 1);
        var (width, height) = Size(main);
        var (area, unit) = (Work(main), width / preferences.Width);
        var (right, bottom) = (area.Right - (int)(edge * unit), area.Bottom - (int)((edge + caption) * unit));
        return new(right - width, bottom - height, right, bottom);
    }

    // ---- 滑鼠與系統的通知 ----

    private nint Handled(nint window, uint message, nint wide, nint narrow)
    {
        switch (message)
        {
            case 0x21: // 按下去也不要變成使用中的視窗
                return 3;
            case 0x201: // 按住就能拖
                GetCursorPos(out var from);
                GetWindowRect(window, out var box);
                grabbed = new Spot { X = from.X - box.Left, Y = from.Y - box.Top };
                SetCapture(window);
                return 0;
            case 0x200 when grabbed is { } grab:
                GetCursorPos(out var now);
                Move(window, now.X - grab.X, now.Y - grab.Y);
                Moved?.Invoke();
                return 0;
            case 0x202 when grabbed is not null:
                ReleaseCapture();
                return 0;
            case 0x215 when grabbed is not null: // 放開了，或被別的視窗打斷
                grabbed = null;
                Dropped?.Invoke();
                return 0;
            case 0x205:
                Asked?.Invoke();
                return 0;
            case 0x7E or 0x2E0 or 0x1A when grabbed is null: // 螢幕、縮放或工作列變了
                Rearranged?.Invoke();
                return 0;
            case 0x218 when wide == 0x8013 && Marshal.PtrToStructure<Guid>(narrow) == DisplayState:
                on = Marshal.ReadInt32(narrow, 20) != 0;
                Lit?.Invoke(on && !locked);
                return 1;
            case 0x2B1 when wide is 7 or 8: // 鎖定、解除鎖定
                locked = wide == 7;
                Lit?.Invoke(on && !locked);
                return 0;
        }
        return DefWindowProc(window, message, wide, narrow);
    }

    // ---- 畫面 ----

    private nint memory, picture, pixels;
    private Extent size;

    /// <summary>把畫好的一張（預乘透明度的 RGBA）放上去。</summary>
    public unsafe bool Paint(ReadOnlySpan<byte> rgba, int width, int height)
    {
        if (size.Wide != width || size.High != height)
        {
            if (memory == 0) memory = CreateCompatibleDC(0);
            var info = new Bitmap { Size = Marshal.SizeOf<Bitmap>(), Width = width, Height = -height, Planes = 1, Depth = 32 };
            var fresh = CreateDIBSection(memory, info, 0, out pixels, 0, 0);
            if (fresh == 0) return false;
            SelectObject(memory, fresh);
            if (picture != 0) DeleteObject(picture);
            (picture, size) = (fresh, new() { Wide = width, High = height });
        }
        var from = MemoryMarshal.Cast<byte, uint>(rgba);
        var to = new Span<uint>((void*)pixels, width * height);
        for (var at = 0; at < to.Length; at++) to[at] = from[at] & 0xFF00FF00 | from[at] << 16 & 0xFF0000 | from[at] >> 16 & 0xFF; // 系統要的順序是 BGRA
        GdiFlush();
        var (zero, blend) = (new Spot(), new Blend { Opacity = 255, Format = 1 });
        return UpdateLayeredWindow(Handle, 0, 0, size, memory, zero, 0, blend, 2);
    }

    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)] private static extern ushort RegisterClassEx(in Kind kind);
    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)] private static extern nint CreateWindowEx(int extra, string kind, string name, int style, int x, int y, int width, int height, nint parent, nint menu, nint instance, nint data);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern nint DefWindowProc(nint window, uint message, nint wide, nint narrow);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] private static extern nint GetModuleHandle(string? name);
    [DllImport("user32.dll", EntryPoint = "LoadCursorW")] private static extern nint LoadCursor(nint instance, nint name);
    [DllImport("user32.dll")] private static extern bool ShowWindow(nint window, int how);
    [DllImport("user32.dll")] private static extern bool SetWindowPos(nint window, nint after, int x, int y, int width, int height, uint flags);
    [DllImport("user32.dll")] private static extern bool GetWindowRect(nint window, out Box box);
    [DllImport("user32.dll")] private static extern uint GetDpiForWindow(nint window);
    [DllImport("shcore.dll")] private static extern int GetDpiForMonitor(nint monitor, int kind, out uint x, out uint y);
    [DllImport("user32.dll")] private static extern bool GetCursorPos(out Spot spot);
    [DllImport("user32.dll")] private static extern nint SetCapture(nint window);
    [DllImport("user32.dll")] private static extern bool ReleaseCapture();
    [DllImport("user32.dll")] private static extern nint MonitorFromWindow(nint window, uint otherwise);
    [DllImport("user32.dll")] private static extern nint MonitorFromPoint(Spot spot, uint otherwise);
    [DllImport("user32.dll", EntryPoint = "GetMonitorInfoW")] private static extern bool GetMonitorInfo(nint monitor, ref Screen screen);
    [DllImport("user32.dll")] private static extern nint RegisterPowerSettingNotification(nint window, in Guid setting, uint flags);
    [DllImport("wtsapi32.dll")] private static extern bool WTSRegisterSessionNotification(nint window, uint which);
    [DllImport("user32.dll")] private static extern bool UpdateLayeredWindow(nint window, nint screen, nint place, in Extent size, nint memory, in Spot from, uint key, in Blend blend, uint flags);
    [DllImport("gdi32.dll")] private static extern nint CreateCompatibleDC(nint device);
    [DllImport("gdi32.dll")] private static extern nint CreateDIBSection(nint device, in Bitmap info, uint use, out nint pixels, nint section, uint offset);
    [DllImport("gdi32.dll")] private static extern nint SelectObject(nint device, nint item);
    [DllImport("gdi32.dll")] private static extern bool DeleteObject(nint item);
    [DllImport("gdi32.dll")] private static extern bool GdiFlush();
}
