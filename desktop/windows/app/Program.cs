// 程式從這裡開始：先看是哪一種用法。-bridge 和 -ask 由 Claude Code 啟動，數量多、要快，所以不能碰到任何視窗的東西。對應 src/main.rs。
using System.Runtime.CompilerServices;

namespace AssistantArthurDesktop;

static class Program
{
    /// <summary>只讓人物出現，不打開控制台。assistant_arthur/avatar.py 也用這個參數。</summary>
    public const string Alone = "--no-dashboard";

    [STAThread]
    private static int Main(string[] args)
    {
        if (args.Contains("--bridge")) return Wait(Link.Bridge(args));
        if (args.Contains("--ask")) return Wait(Link.Ask());
        if (args.Contains("--exit")) return Link.Exit().GetAwaiter().GetResult();
#if DEBUG
        if (args is ["--screenshots", var folder, ..]) return Shoot(folder);
#endif
        return Start(args.Contains(Alone));
    }

    private static int Wait(Task work)
    {
        work.GetAwaiter().GetResult();
        return 0;
    }

    // 另外一個函式：執行到這裡才會載入 WPF
    [MethodImpl(MethodImplOptions.NoInlining)]
    private static int Start(bool alone) => App.Run(alone);

#if DEBUG
    [MethodImpl(MethodImplOptions.NoInlining)]
    private static int Shoot(string folder) => Screenshots.Take(folder);
#endif
}
