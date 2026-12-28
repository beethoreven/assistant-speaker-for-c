// 登入時自動打開：登錄檔的 Run，只影響目前這個使用者。對應 src/mac/login.rs。
using Microsoft.Win32;

namespace AssistantSpeakerForCDesktop;

static class Login
{
    private const string Key = @"Software\Microsoft\Windows\CurrentVersion\Run", Name = "assistant-speaker-for-c-desktop"; // assistant_speaker_for_c/avatar.py 也用這個名稱

    public static bool Enabled
    {
        get
        {
            if (Store.Isolated) return false;
            using var key = Registry.CurrentUser.OpenSubKey(Key);
            return key?.GetValue(Name) is string;
        }
    }

    public static void Set(bool on)
    {
        if (Store.Isolated) return;
        using var key = Registry.CurrentUser.CreateSubKey(Key);
        if (on) key.SetValue(Name, $"\"{Environment.ProcessPath}\" {Program.Alone}");
        else key.DeleteValue(Name, false);
    }
}
