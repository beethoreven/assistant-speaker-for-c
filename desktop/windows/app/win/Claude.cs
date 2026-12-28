// 打開 Claude 桌面版：新對話，或已經有的對話。話由使用者在那裡送出，或等對話接上之後從這裡送。對應 src/mac/claude.rs。
using System.ComponentModel;

namespace AssistantSpeakerForCDesktop;

static class Claude
{
    /// <summary>畫面認得後面的網址，會多放一個可以按的連結。</summary>
    internal const string NotOpened = $"打不開 Claude 桌面版，從這裡開對話要有它。還沒安裝的話，先到這裡下載：{Setup.Download}";
    /// <summary>Windows 打開連結時只收大約 2,080 個字，超過就打不開。中文編碼之後一個字佔 9 個。</summary>
    internal const int Longest = 2000;

    /// <summary>開新對話的連結，以及話有沒有放進去；太長的不放。連結只會填好輸入框，不會送出。</summary>
    public static (string Link, bool Whole) Begin(string folder, string text)
    {
        // 除了一定安全的字，其他都編碼：空白、換行、「&」、「+」照原樣放進去會變成別的意思
        var link = $"claude://code/new?folder={Uri.EscapeDataString(folder)}";
        var full = $"{link}&q={Uri.EscapeDataString(text.ReplaceLineEndings("\n"))}";
        return full.Length <= Longest ? (full, true) : (link, false);
    }

    /// <summary>打開一個對話的連結。桌面版的清單裡還沒有的，請它接過去。</summary>
    public static string Existing(Conversation conversation) =>
        conversation.Desktop is { } id ? $"claude://claude.ai/epitaxy/{id}" : $"claude://resume?session={conversation.Id}";

    public static void Open(string link)
    {
        try { Ui.Browse(link); }
        catch (Win32Exception) { throw new ServiceError(NotOpened); }
    }
}
