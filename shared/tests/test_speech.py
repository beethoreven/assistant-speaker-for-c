import subprocess
import sys
import time
from pathlib import Path

import pytest

from assistant_speaker_for_c import dashboard, speech, state
from assistant_speaker_for_c.speech import to_speech_text


def test_strips_markdown_code_tables_and_links():
    reply = """## 結果

**做好了**，請看 [說明文件](https://example.com/docs)。

```bash
rm -rf build
```

| 欄位 | 值 |
|---|---|
| a | b |

- 第一點：設定檔在 `~/.claude/settings.json`
- 第二點：網址 https://example.com 不用念

Sources:
- [Some English title](https://example.com)
"""
    text = to_speech_text(reply)
    assert "做好了" in text and "說明文件" in text
    assert "rm -rf" not in text and "程式碼略過" in text
    assert "表格略過" in text and "| a |" not in text
    assert "http" not in text and "Sources" not in text
    assert "**" not in text and "#" not in text and "`" not in text
    assert ".claude/settings.json" not in text


def test_empty_when_only_code():
    assert to_speech_text("```\nls\n```") == "（程式碼略過。）"


@pytest.mark.parametrize("reply, spoken", [
    # 網址停在第一個不屬於它的字，後面的步驟要念出來
    ("請打開 https://example.com/x/y/settings，然後按「開始設定」。", "請打開 ，然後按「開始設定」。"),
    ("到 https://example.com/a（右上角）按「允許」", "到 （右上角）按「允許」"),
    ("網址是 www.example.com，請你打開。", "網址是 ，請你打開。"),
    ("看https://example.com/a然後按「好」", "看然後按「好」"),
    ('"https://example.com/a" 和「https://example.com/b」', '"" 和「」'),
    ("看(https://example.com/a), 再看 https://example.com/b?x=1.", "看(), 再看 ."),
    ("<https://example.com/a> 和 **https://example.com/b** 要重開", "和 要重開"),
    ("打開 https://example.com/<帳號>/settings，按儲存", "打開 ，按儲存"),
    ("打開 example.com/settings/tokens 和 localhost:3000/admin/users 看", "打開 example.com 和 localhost:3000 看"),
    # 日期、用斜線分開的詞、比較符號、角括號裡的字都是內容
    ("會議改到2026/12/24下午三點，地點不變。", "會議改到2026/12/24下午三點，地點不變。"),
    ("Mac/Windows/Linux 都測過，早/中/晚都要記。", "Mac/Windows/Linux 都測過，早/中/晚都要記。"),
    ("繁體/English/Japanese 三種都有", "繁體/English/Japanese 三種都有"),
    ("C++/Java/Go、C#/Java/Go 和 50%/30/20", "C++/Java/Go、C#/Java/Go 和 50%/30/20"),
    ("**Mac**/Windows/Linux 和 `Mac`/Windows/Linux，v1/v2/v3.x 都行", "Mac/Windows/Linux 和 Mac/Windows/Linux，v1/v2/v3.x 都行"),
    ("（甲）/B/C、「早」/Mid/Late", "（甲）/B/C、「早」/Mid/Late"),
    ("請把 <檔名> 換掉，如果 A < 3 而且 B > 5 就停", "請把 <檔名> 換掉，如果 A < 3 而且 B > 5 就停"),
])
def test_content_next_to_links_and_slashes_is_kept(reply, spoken):
    assert to_speech_text(reply) == spoken


@pytest.mark.parametrize("reply, spoken", [
    ("在 ~/.config/app/a.json 和 /usr/local/bin/tool", "在 和"),
    ("放在/usr/local/bin這個資料夾", "放在這個資料夾"),
    ("放在 **/data/app/x**、`/data/app/x`、「/data/app/x」和（/data/app/x）", "放在 、、「」和（）"),
    ("打開 /Users/me/文件/報告.docx，看 `~/Library/Application Support/App/a.json`", "打開 ，看"),
    ("改了src/app/main.py、src/core/main.c 和 `desktop/windows/ui`", "改了、 和"),
    ('第一行<br>第二行<b class="x">重點</b><a href="https://example.com/x">連結</a><!-- 註解 -->', "第一行第二行重點連結"),
])
def test_paths_and_html_tags_are_not_read(reply, spoken):
    assert to_speech_text(reply) == spoken


def test_sources_only_drop_themselves():
    assert to_speech_text("資料來源：官方文件。\n還沒做的是發布。\n要請你按允許。") == "還沒做的是發布。\n要請你按允許。"
    links = "- [文件](https://example.com/a)\n- https://example.com/b\n"
    assert to_speech_text(f"改好了。\n\nSources:\n{links}\n- 打開 https://example.com/c，按允許") == "改好了。\n打開 ，按允許"
    assert to_speech_text(f"參考資料：\n\n{links}- 打開設定頁\n- 按允許") == "打開設定頁\n按允許"
    more = "1. [文件](https://example.com/a) - 官方網站\n- 維基百科：https://example.com/b\n[3] https://example.com/c\n"
    assert to_speech_text(f"資料來源：\n{more}- 打開 https://example.com/d，按允許") == "打開 ，按允許"


def test_face_marks_survive_next_to_links_and_lists():
    text = to_speech_text("<!-- 表情：認可 -->\n- 改好了\n- 看 https://example.com/a <!-- 表情：疑惑 -->\n| a |\n請按允許")
    assert speech.segments(text) == [("認可", "改好了\n看"), ("疑惑", "（表格略過，請看畫面。）\n請按允許")]


def test_only_a_link_is_not_read():
    for reply in ("https://example.com/a", "https://example.com/a。", "（https://example.com/a）"):
        assert speech.plain(to_speech_text(reply)) == ""


def test_disk_error_falls_back_instead_of_hanging(tmp_path, monkeypatch):
    from assistant_speaker_for_c import azure_tts, speech, voices

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(azure_tts, "synthesize", lambda *a: b"audio")
    monkeypatch.setattr(speech.tempfile, "mkstemp", lambda **kw: (_ for _ in ()).throw(OSError("磁碟滿了")))
    spoken = []
    monkeypatch.setattr(speech, "_say", lambda text: spoken.append(text) or 0)
    assert speech._play_voice("要念的內容。", voices.VOICES[0], {}) == 0 and spoken == ["要念的內容。"]


def test_speak_on_says_when_the_main_switch_is_off(tmp_path, monkeypatch, capsys):
    from assistant_speaker_for_c import features, speakctl

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s1")
    speakctl.main(["on"])
    assert "總開關" not in capsys.readouterr().out
    features.set_enabled("speak", False)
    speakctl.main(["on"])
    speakctl.main(["status"])
    assert capsys.readouterr().out.count("總開關現在是關的") == 2


def test_cleanup_removes_old_files_but_keeps_todos(tmp_path, monkeypatch):
    import os
    import time

    from assistant_speaker_for_c import state

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = state.state_dir()

    def make(name, days):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
        os.utime(path, (time.time() - days * 86400,) * 2)
        return path

    gone = [make("steps/old.json", 20), make("handoffs/a-1/s.md", 91), make("speak-x.mp3", 1), make("runs.json.abc.tmp", 1), make("open_dashboard.html", 1)]
    kept = [make("steps/new.json", 1), make("handoffs/b-1/s.md", 89), make("handoffs/b-1/todo.md", 400), make("features.json", 400)]
    state.set_speak_mode("s1", "on")
    os.utime(root / "speak" / "s1", (0, 0))
    state.keep_speak_mode("s1")  # 還在用的開關不能被清掉
    state.cleanup()
    assert not any(p.exists() for p in gone) and all(p.exists() for p in kept)
    assert not (root / "handoffs/a-1").exists() and state.speak_mode("s1") == "on"


VOICES = """Alex                en_US    # Most people recognize me by my voice.
Ting-Ting           zh_CN    # 您好，我叫Ting-Ting。
"""


@pytest.mark.parametrize("listed, used, silent", [
    (VOICES + "Li-mu (Enhanced)    zh_TW    # 你好，我叫 Li-mu。\n", ["-v", "Li-mu (Enhanced)"], False),
    (VOICES, ["-v", "Ting-Ting"], False),
    (VOICES.splitlines()[0], [], True),
])
def test_a_mac_without_the_usual_voice_uses_another_chinese_one(tmp_path, monkeypatch, listed, used, silent):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("ASSISTANT_SPEAKER_FOR_C_VOICE", raising=False)
    monkeypatch.setattr(state, "IS_WINDOWS", False)
    ran = []

    def say(args, **kw):
        ran.append(args[1:-1])
        return subprocess.CompletedProcess(args, int("Meijia" in args), listed if args[-1] == "?" else "", "Voice `Meijia' not found.")

    monkeypatch.setattr(speech.subprocess, "run", say)
    assert speech._builtin("改好了") == 0 and ran[-1] == used
    assert ("中文念不出來" in dashboard.speech_state()["problem"]) is False  # 還沒有朗讀過，不顯示
    state.emit("speak_start", text="念")
    speech._builtin("改好了"), speech._builtin("也推送了")
    assert dashboard.speech_state()["problem"].count("中文念不出來") == int(silent)
    state.emit("speak_start", text="念")
    speech._builtin("done")  # 沒有中文，別的語言的聲音念得出來
    assert dashboard.speech_state()["problem"] == ""


@pytest.mark.skipif(not state.IS_WINDOWS, reason="Windows 的內建聲音")
@pytest.mark.parametrize("cultures, wanted, silent", [
    (["en-US", "zh-CN", "zh-TW"], "v-zh-TW", False), (["en-US", "zh-HK"], "v-zh-HK", False), (["en-US"], "", True),
])
def test_windows_picks_a_chinese_voice(cultures, wanted, silent):
    """用假的語音清單跑挑選的那一段。"""
    voices_listed = ",".join(f"[pscustomobject]@{{Enabled=$true; VoiceInfo=[pscustomobject]@{{Name='v-{c}'; Culture=[pscustomobject]@{{Name='{c}'}}}}}}" for c in cultures)
    pick = speech._SAPI[speech._SAPI.index("else {"):speech._SAPI.index("if ($env:ARG_SAVE)")].strip()
    script = ("$s = New-Object psobject; $s | Add-Member ScriptMethod GetInstalledVoices { @(" + voices_listed + ") };"
              "$s | Add-Member ScriptMethod SelectVoice { param($n) 'chose=' + $n | Out-Host };\nif ($false) {} " + pick)
    said = subprocess.run([state.system_tool("powershell"), "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True)
    assert said.returncode == 0, said.stderr
    assert (f"chose={wanted}" in said.stdout) == bool(wanted) and ("no-chinese" in said.stdout) == silent


def test_builtin_voice_does_not_take_text_as_options(monkeypatch):
    ran = []
    monkeypatch.setattr(state, "IS_WINDOWS", False)
    monkeypatch.setattr(speech.subprocess, "run", lambda args, **kw: ran.append(args) or subprocess.CompletedProcess(args, 0))
    speech._builtin("--port 改好了")
    assert ran[0][0] == "say" and ran[0][-1].strip() == "--port 改好了" and not ran[0][-1].startswith("-")


@pytest.fixture
def reading(tmp_path, monkeypatch):
    """一個不出聲、當成正在念的程序，和它的 pid 檔。"""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    proc = state.spawn_detached([sys.executable, "-c", "import time; time.sleep(60)", "assistant_speaker_for_c.speech --worker"])
    speech._pidfile().write_text(str(proc.pid), encoding="utf-8")
    yield proc
    proc.kill()
    proc.wait()


def test_stop_ends_the_reading_without_powershell(reading, monkeypatch):
    run = state.run_hidden

    def no_powershell(args, **kwargs):
        if Path(args[0]).stem.lower() == "powershell":
            raise subprocess.TimeoutExpired(args, 8)
        run(args, **kwargs)
        return subprocess.CompletedProcess(args, 255)  # 明明停了，taskkill 有時還是回報失敗

    monkeypatch.setattr(state, "run_hidden", no_powershell)
    assert speech.stop() and reading.wait(10) is not None
    if state.IS_WINDOWS:  # Mac 由朗讀程序自己收尾時記
        assert "speak_end" in (state.state_dir() / "events.jsonl").read_text(encoding="utf-8")
    assert not speech._pidfile().exists() and not speech.stop()


def test_reading_that_cannot_be_stopped_is_not_overlapped_or_forgotten(reading, monkeypatch):
    run = subprocess.run

    def busy(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 5)

    spawned = []
    monkeypatch.setattr(speech.subprocess, "run", busy)  # Mac 的 ps、Windows 的 taskkill 都逾時
    monkeypatch.setattr(state, "spawn_detached", lambda argv: spawned.append(argv) or reading)
    assert not speech.stop()
    with pytest.raises(TimeoutError):
        speech.speak_async("新的一段。")
    assert not spawned and speech.is_speaking()
    monkeypatch.setattr(speech.subprocess, "run", run)
    assert speech.stop() and reading.wait(10) is not None


def test_new_reading_replaces_the_old_one(reading, monkeypatch):
    spawn, started = state.spawn_detached, []

    def silent(argv):
        started.append(spawn([sys.executable, "-c", "import time; time.sleep(60)", "assistant_speaker_for_c.speech --worker"]))
        return started[-1]

    monkeypatch.setattr(state, "spawn_detached", silent)
    assert speech.speak_async("新的一段。") and reading.wait(10) is not None
    assert started[0].poll() is None and speech._pidfile().read_text(encoding="utf-8") == str(started[0].pid)
    assert speech.stop() and started[0].wait(10) is not None


@pytest.mark.skipif(not state.IS_WINDOWS, reason="Mac 看的是指令內容")
def test_reused_pid_is_left_alone(reading):
    import os

    earlier = time.time() - 60
    os.utime(speech._pidfile(), (earlier, earlier))  # pid 檔比這個程序還早：編號被別的程式重用了
    assert not speech.stop()
    assert reading.poll() is None and not speech._pidfile().exists()
