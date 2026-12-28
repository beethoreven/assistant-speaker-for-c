"""把回覆整理成適合念的文字，在背景用選好的聲音（voices.py）念出來；那個來源不能用（例如沒有微軟金鑰）
或產生失敗，就改用系統內建聲音（macOS 的 say、Windows 的 SAPI）。Mac 與 Windows 的差異都集中在這個檔案的「播放控制」段落。"""

from __future__ import annotations

import math
import os
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from assistant_speaker_for_c import avatar, sections, state, voices

DEFAULT_VOICE = "Meijia"  # macOS 內建的台灣中文聲音（美佳），只在選的聲音不能用時當備援
# Windows 沒指定 ASSISTANT_SPEAKER_FOR_C_VOICE 時，挑第一個台灣中文（zh-TW）的 SAPI 聲音，沒有就用別的中文聲音，再沒有才用系統預設聲音

_FENCE = re.compile(r"^(```|~~~).*?^\1[^\n]*$", re.S | re.M)
_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
# 網址停在第一個不能放在網址裡的字（中文、全形標點、引號）；結尾的標點是句子的，不是網址的。
# 網址中間的 <帳號> 這種要使用者代換的部分也算網址
_URL_PART = r"(?:[A-Za-z0-9\-._~:/?#\[\]@!$&()*+,;=%{}]|(?<=[/=])<[^<>\s]+>)+(?<![.,;:!?()\[\]*])"
_URL = re.compile(rf"<?(?:https?://|www\.){_URL_PART}>?")
# 同一行寫完的只拿掉那一行；標題自己一行的，連下面的來源清單一起拿掉，到空行或別的內容為止。
# 開頭或結尾是連結的項目才算來源：「- 打開（網址），按允許」是接在後面的步驟，要念
_LINK = rf"(?:\[[^\]\n]*\]\([^)\n]*\)|<?https?://{_URL_PART}>?)"
_BULLET = r"(?:[-*+]|\d+[.)]|\[\d+\])"
_SOURCES = re.compile(
    r"^[ \t]*(?:Sources|資料來源|參考資料)[ \t]*[:：]"
    rf"(?:[ \t]*\n(?:[ \t]*\n)?(?:[ \t]*(?:(?:{_BULLET}[ \t]*)?{_LINK}.*|{_BULLET}.*{_LINK}[ \t)）。.]*)(?:\n|\Z))+|.*)", re.M)
_BARE_URL = re.compile(  # 沒寫 https 的，留下網站名稱
    rf"(?<![A-Za-z0-9.-])((?:(?:[A-Za-z0-9-]+\.)+(?:com|org|net|io|dev|app|ai|tw)|localhost|\d+(?:\.\d+){{3}})(?::\d+)?)/[\w.~-]+/{_URL_PART}", re.A)
_NAME = r"[A-Za-z0-9_.@~+-]"
_PATH = re.compile(rf"""
    # 斜線、~/、./ 開頭。前面緊接著字的是「早/中/晚」和日期，不是路徑（「C++/Java」、「**Mac**/Windows」也算）；只有常見的根目錄例外。
    # 中文資料夾、檔名要後面還有斜線或副檔名才算，不然會吃掉接在路徑後面的句子
    (?: (?<![\w+\#%)\]）」』])(?<![A-Za-z0-9][`*])(?<![A-Za-z0-9]\*\*)(?:~|\.{{1,2}})? | (?<![A-Za-z0-9_])(?=/(?:Users|home|usr|etc|var|opt|tmp)/) )
    /{_NAME}+ (?: /(?: Application\ Support | {_NAME}+ | [\w.@~+-]+(?=/) | [\w@~+-]+\.[A-Za-z0-9]+ ) )+ /?
    # 開頭沒有斜線的：要包在反引號裡，或小寫開頭而且結尾有副檔名（「v3.x」不是），才看得出來不是「Mac/Windows/Linux」
  | (?<=`)\.?[A-Za-z_]{_NAME}*(?:/{_NAME}+){{2,}}/?(?=`)
  | (?<![A-Za-z0-9_.~/-])\.?[a-z_][A-Za-z0-9_@~+-]*(?:/{_NAME}+)+/{_NAME}*\.(?!x(?![A-Za-z0-9]))[A-Za-z][A-Za-z0-9]{{0,4}}(?![A-Za-z0-9])
""", re.X)
# 只認真的 HTML 標籤和註解：<檔名>、「A < 3 而且 B > 5」都是要念的內容
_HTML_TAG = re.compile(
    r"<!(?:--.*?--|doctype[^<>\n]*)>|</?(?:a|abbr|article|aside|audio|b|blockquote|body|br|button|canvas|caption|center|cite|code|col|colgroup|"
    r"dd|del|details|dfn|dialog|div|dl|dt|em|fieldset|figcaption|figure|font|footer|form|h[1-6]|head|header|hr|html|i|iframe|img|input|ins|"
    r"kbd|label|legend|li|link|main|mark|meta|nav|ol|optgroup|option|p|picture|pre|progress|q|s|samp|script|section|select|small|source|span|"
    r"strike|strong|style|sub|summary|sup|svg|table|tbody|td|template|textarea|tfoot|th|thead|title|tr|u|ul|var|video|wbr)"
    r"""(?:\s+[a-z_:@][\w:.-]*(?:\s*=\s*(?:"[^"\n]*"|'[^'\n]*'|[^\s"'<>]+))?)*\s*/?>""", re.I | re.A)
_FACE_MARK = re.compile(r"\x02([^\x03]*)\x03")  # 文字檔裡用控制字元記住表情，不會被當成要念的內容


def _drop_tables(text: str) -> str:
    out: list[str] = []
    in_table = False
    for line in text.splitlines():
        if line.lstrip().startswith("|"):
            if not in_table:
                out.append("（表格略過，請看畫面。）")
                in_table = True
            continue
        in_table = False
        out.append(line)
    return "\n".join(out)


def to_speech_text(reply: str) -> str:
    text = sections.FACE.sub("\x02\\1\x03\n", reply)  # 記號自己一行，下一行開頭的項目符號、表格才認得出來
    text = _SOURCES.sub("", text)
    text = _FENCE.sub("（程式碼略過。）", text)
    text = _drop_tables(text)
    text = _MD_LINK.sub(r"\1", text)
    text = _HTML_TAG.sub("", text)
    text = _URL.sub("", text)
    text = _BARE_URL.sub(r"\1", text)
    text = _PATH.sub("", text)
    text = text.replace("`", "")
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.M)  # 標題記號
    text = re.sub(r"^\s*>\s?", "", text, flags=re.M)  # 引用記號
    text = re.sub(r"^\s*[-*+]\s+", "", text, flags=re.M)  # 項目符號
    text = re.sub(r"\*\*|__|\*", "", text)  # 粗體、斜體
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{2,}", "\n", text)
    return text.strip()


def segments(text: str) -> list[tuple[str | None, str]]:
    """依表情記號切開：[(表情, 要念的文字)]。沒有記號就是整段、沒有表情。"""
    parts = _FACE_MARK.split(text)
    pairs = [(None, parts[0]), *zip(parts[1::2], parts[2::2])]
    return [(face or None, body.strip()) for face, body in pairs if re.search(r"\w", body)]  # 只剩標點的（例如只有一個網址）不念


def plain(text: str) -> str:
    """拿掉表情記號，只留要念的文字。"""
    return "\n".join(body for _, body in segments(text))


# ---- 播放控制 ----

LOCK = "speaking.lock"


def _pidfile() -> Path:
    return state.state_dir() / "speaking.pid"


def _Lock():
    """「停掉舊的、啟動新的」要一次做完，避免兩個 session 同時觸發時聲音疊在一起。
    最多等 5 秒：這段在有時限的 Stop hook 裡跑，等不到就放棄這次（由呼叫端記錄）。"""
    return state.FileLock(LOCK, wait=5)


def _created(pid: int) -> float:
    """程序的建立時間（Windows）；沒有這個程序就是無限大。直接問系統：開 PowerShell 查要一秒以上，電腦忙的時候還會查不到。"""
    import ctypes

    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return math.inf
    times = [ctypes.c_ulonglong() for _ in range(4)]  # 建立、結束、核心、使用者時間
    found = kernel32.GetProcessTimes(ctypes.c_void_p(handle), *map(ctypes.byref, times))
    kernel32.CloseHandle(ctypes.c_void_p(handle))
    return times[0].value / 1e7 - 11644473600 if found else math.inf  # 從 1601 年起算、單位 100 奈秒，換成 time.time() 的算法


def _is_our_worker(pid: int) -> bool:
    """pid 可能已被系統重用，確認它真的是我們的朗讀程序才動它。查不出來就拋 TimeoutError。"""
    if state.IS_WINDOWS:
        # pid 檔是朗讀程序一啟動就寫的：重用同一個編號的程序，建立時間一定比 pid 檔晚（留 1 秒給時鐘的誤差）
        return _created(pid) <= _pidfile().stat().st_mtime + 1
    try:
        result = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=5)
    except subprocess.TimeoutExpired:
        raise TimeoutError("查不出正在念的是不是這個程式，這次先不念")
    return "assistant_speaker_for_c.speech --worker" in result.stdout


def _kill(pid: int) -> bool:
    if state.IS_WINDOWS:
        # /T 連同正在播放的子程序（PowerShell 的 SAPI）一起停。強制結束時 worker 的 finally 不會跑，
        # 所以 speak_end 事件由這裡補記；暫存檔由 state.cleanup() 清。
        try:
            state.run_hidden([state.system_tool("taskkill"), "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=8)
        except subprocess.TimeoutExpired:
            pass
        # 不看 taskkill 的回傳碼：子程序先停掉時，上層的啟動器會自己跟著結束，taskkill 就回報它停不掉
        if state.pid_alive(pid):
            raise TimeoutError("停不掉正在念的聲音，這次先不念新的")
        state.emit("speak_end", returncode="stopped")
        return True
    try:
        os.killpg(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def is_speaking() -> bool:
    """朗讀程序真的還在。只看 pid 檔不夠：程序被強制結束或重開機時，pid 檔會留著。"""
    try:
        return state.pid_alive(int(_pidfile().read_text(encoding="utf-8").strip()))
    except (FileNotFoundError, ValueError):
        return False


def _stop_unlocked() -> bool:
    # 查不出來或停不掉時會拋 TimeoutError，這次就不念新的：pid 檔要留著，之後按停止才找得到還在念的
    try:
        pid = int(_pidfile().read_text(encoding="utf-8").strip())
        stopped = _is_our_worker(pid) and _kill(pid)
    except (FileNotFoundError, ValueError):
        return False
    _pidfile().unlink(missing_ok=True)
    return stopped


def stop() -> bool:
    """停止正在念的聲音；有停到東西就回傳 True。"""
    try:
        with _Lock():
            return _stop_unlocked()
    except TimeoutError as error:
        state.log_error("speech.stop", error)
        return False


def speak_async(reply: str, session_id: str = "", preview: str = "") -> bool:
    """在背景開始念；會先打斷正在念的。沒有可念的內容就回傳 False。

    preview 是試聽的聲音代號：不管目前選的是哪個，就用它念；失敗時不換成內建聲音，免得把備援當成要試聽的聲音。"""
    text = to_speech_text(reply)
    if not plain(text):
        return False
    state.cleanup()
    fd, path = tempfile.mkstemp(prefix="speak-", suffix=".txt", dir=state.state_dir())
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    with _Lock():
        _stop_unlocked()
        proc = state.spawn_detached([sys.executable, "-m", "assistant_speaker_for_c.speech", "--worker", path, session_id, preview])
        _pidfile().write_text(str(proc.pid), encoding="utf-8")  # 由啟動端立刻寫，不等 worker 自己寫
    return True


_SAPI = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
if ($env:ARG_VOICE) { $s.SelectVoice($env:ARG_VOICE) }
else {
  $all = @($s.GetInstalledVoices() | Where-Object { $_.Enabled } | ForEach-Object { $_.VoiceInfo })
  $v = @($all | Where-Object { $_.Culture.Name -eq 'zh-TW' }) + @($all | Where-Object { $_.Culture.Name -like 'zh-*' }) | Select-Object -First 1
  if ($v) { $s.SelectVoice($v.Name) } else { 'no-chinese' }
}
if ($env:ARG_SAVE) { $s.SetOutputToWaveFile($env:ARG_SAVE) }
$s.Speak([IO.File]::ReadAllText($env:ARG_TEXT, [Text.Encoding]::UTF8))
$s.Dispose()
"""


def _say_parts(text: str) -> int:
    """整則都用內建聲音念。有桌面人物時分段念，每段換上自己的表情。"""
    if not avatar.running():
        return _say(plain(text))
    returncode = 0
    for face, body in segments(text):
        returncode = _say(body, face)
    return returncode


def _say(text: str, face: str | None = None) -> int:
    """用系統內建聲音念；選的聲音不能用時的退路。開著桌面人物時先存成檔案再交給它播，備援的聲音也能對嘴。"""
    if avatar.running():
        fd, path = tempfile.mkstemp(prefix="speak-", suffix=".wav" if state.IS_WINDOWS else ".aiff", dir=state.state_dir())
        os.close(fd)
        try:
            if _builtin(text, path) == 0:
                return _play_file(path, face, text)
        finally:
            Path(path).unlink(missing_ok=True)
    return _builtin(text)


def _builtin(text: str, save_to: str = "") -> int:
    """內建聲音直接念出來，或存成檔案。"""
    if state.IS_WINDOWS:
        # 文字寫成 UTF-8 檔再讓 PowerShell 讀：直接走指令列或 stdin 會被主控台的 cp950 弄壞。
        fd, path = tempfile.mkstemp(prefix="speak-", suffix=".txt", dir=state.state_dir())
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        try:
            result = state.run_hidden(
                [state.system_tool("powershell"), "-NoProfile", "-NonInteractive", "-Command", _SAPI],
                capture_output=True, text=True,
                env={**os.environ, "ARG_TEXT": path, "ARG_SAVE": save_to, "ARG_VOICE": os.environ.get("ASSISTANT_SPEAKER_FOR_C_VOICE", "")},
            )
        finally:
            Path(path).unlink(missing_ok=True)
        if "no-chinese" in (result.stdout or ""):
            _no_chinese_voice(text)
    else:
        chosen = os.environ.get("ASSISTANT_SPEAKER_FOR_C_VOICE", "")
        # 前面加一個空白：文字開頭是「-」時（例如「--port 改好了」）才不會被當成 say 的選項
        say = lambda *voice: subprocess.run(["say", *voice, *(["-o", save_to] if save_to else []), " " + text], capture_output=True, text=True)
        result = say("-v", chosen or DEFAULT_VOICE)
        if result.returncode != 0 and not chosen:  # 這台沒有美佳
            if voice := _mac_chinese_voice():
                result = say("-v", voice)
            else:
                _no_chinese_voice(text)
                result = say()
    if result.returncode != 0:
        state.log_error("say", RuntimeError(result.stderr.strip() or result.returncode))
    return result.returncode


def _mac_chinese_voice() -> str:
    """這台 Mac 裝了的中文聲音，台灣的優先；一個都沒有就是空字串。每一行是「名稱  zh_TW  # 例句」，名稱裡可能有空格。"""
    listed = subprocess.run(["say", "-v", "?"], capture_output=True, text=True).stdout
    found = re.findall(r"^(.+?)\s+(zh[_-]\w+)\s+#", listed, re.M)
    return next((name for name, where in sorted(found, key=lambda one: not one[1].endswith("TW"))), "")


def _no_chinese_voice(text: str) -> None:
    """記下來給控制台顯示：別的語言的聲音碰到中文會直接跳過，聽起來像沒有在念。"""
    if re.search(r"[\u4e00-\u9fff]", text):
        state.emit("speak_error", note="這台電腦沒有裝中文的系統聲音，中文念不出來。請在系統的語音設定加上中文，或在「管理聲音」改用別的聲音。")


def _play_voice(text: str, voice: voices.Voice, config, preview: bool = False) -> int:
    """切段後邊產生邊播：播第 N 段時，背景已在產生第 N+1 段。某段失敗就把剩下的交給內建聲音（試聽則直接結束）。"""
    import queue
    import threading

    source = voices.SOURCES[voice.source]
    chunks = [(face, chunk) for face, body in segments(text) for chunk in source.split_chunks(body)]
    rate = state.speech_rate()
    pause = state.pause_ms()
    ready: queue.Queue = queue.Queue(maxsize=2)

    def produce() -> None:
        for index, (face, chunk) in enumerate(chunks):
            try:  # 產生和寫檔（例如磁碟滿）都算：這個執行緒默默結束的話，播放那邊會一直等下去
                audio = source.synthesize(chunk, config, voice.id, rate, pause)
                fd, path = tempfile.mkstemp(prefix="speak-", suffix=source.file_suffix(), dir=state.state_dir())
                with os.fdopen(fd, "wb") as fh:
                    fh.write(audio)
            except Exception as error:
                state.log_error(f"voice {voice.id}", error)
                state.emit("speak_error", voice=voice.id, source=voice.source, error=str(error), preview=preview)
                ready.put(("failed", "".join(rest for _, rest in chunks[index:]), None, ""))
                return
            ready.put(("file", path, face, chunk))
        ready.put(("done", None, None, ""))

    threading.Thread(target=produce, daemon=True).start()
    returncode = 0
    while True:
        kind, value, face, spoken = ready.get()
        if kind == "done":
            return returncode
        if kind == "failed":
            return 1 if preview else _say(value)
        try:
            returncode = _play_file(value, face, spoken)
        finally:
            Path(value).unlink(missing_ok=True)


def _play_file(path: str, face: str | None = None, text: str = "") -> int:
    """播一段音檔，播完才回傳。text 是這段的文字，人物用它顯示字幕。開了桌面人物就由它播（才能對嘴），它沒開或播不了就自己播。
    Windows 用內建的 winsound，所以音檔要是 WAV。"""
    if avatar.play(path, face, text):
        return 0
    if state.IS_WINDOWS:
        import winsound

        try:
            winsound.PlaySound(path, winsound.SND_FILENAME)
        except RuntimeError as error:
            state.log_error("winsound", error)
            return 1
        return 0
    return subprocess.run(["afplay", path], capture_output=True).returncode


def _worker(text_path: str, session_id: str, preview: str = "") -> None:
    # 被 stop() 打斷時照樣跑 finally，清掉暫存檔並記下結束事件。
    if not state.IS_WINDOWS:  # Windows 是 taskkill 強制結束，收不到訊號
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    pidfile = _pidfile()
    returncode = None
    try:
        text = Path(text_path).read_text(encoding="utf-8")
        if not preview:
            avatar.sync_voice()
        voice = voices.known(preview) if preview else voices.current()
        config = voices.SOURCES[voice.source].load_config()
        builtin = not preview and (not config or os.environ.get("ASSISTANT_SPEAKER_FOR_C_TTS") == "say")
        state.emit("speak_start", session_id=session_id, text_file=text_path, engine="say" if builtin else voice.source,
                   voice="" if builtin else voice.id, text=plain(text)[:2000])  # text 給儀表板顯示正在念什麼
        returncode = _say_parts(text) if builtin else _play_voice(text, voice, config or {}, preview=bool(preview))
    finally:
        avatar.quiet()
        state.emit("speak_end", session_id=session_id, returncode=returncode)
        Path(text_path).unlink(missing_ok=True)
        try:
            # Windows 的 venv python.exe 是啟動器：啟動端記的 pid 是啟動器，worker 自己是它的子程序
            if pidfile.read_text(encoding="utf-8").strip() in (str(os.getpid()), str(os.getppid())):
                pidfile.unlink()
        except FileNotFoundError:
            pass


if __name__ == "__main__" and len(sys.argv) >= 3 and sys.argv[1] == "--worker":
    _worker(*sys.argv[2:5])
