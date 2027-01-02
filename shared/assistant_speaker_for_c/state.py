"""這台機器上的執行狀態（朗讀開關、播放中的程序），放在 repo 以外。"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent  # 放程式的資料夾：從 repo 執行是 shared/，裝好的是 backend/，裡面的樣子一樣
IS_WINDOWS = sys.platform == "win32"


def platform_name() -> str:
    """備份分機器存放用的名稱：mac、windows（其他系統用 sys.platform 原值）。"""
    return {"darwin": "mac", "win32": "windows"}.get(sys.platform, sys.platform)


def packaged() -> dict | None:
    """從安裝檔裝的，程式放在 App 裡面，不是 git clone：回傳打包時寫的 build.json（version、build、origin）；從 repo 執行就是 None。"""
    try:
        return json.loads((REPO / "build.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def codebase_dir() -> Path:
    """放所有專案的資料夾。看狀態資料夾的 codebase.txt（第一次設定時選），沒有記或那個資料夾不在了才猜：
    從 repo 執行是整個 repo 的上一層，repo 放在另一個 repo 裡面（submodule）就再往上一層；從安裝檔裝的是 ~/Codebase。
    可用 ASSISTANT_SPEAKER_FOR_C_CODEBASE 覆蓋。每次呼叫才讀，測試可以換。"""
    if chosen := os.environ.get("ASSISTANT_SPEAKER_FOR_C_CODEBASE"):
        return Path(chosen)
    try:
        saved = Path(read_text(codebase_file()).strip())
        if saved.is_absolute() and saved.is_dir():
            return saved
    except FileNotFoundError:
        pass
    if packaged():
        return Path.home() / "Codebase"
    return beside(REPO.parent)


def beside(repo: Path) -> Path:
    """放著這個 repo 的資料夾；它是別的 repo 的 submodule 時，是外面那個 repo 的旁邊。"""
    return repo.parent.parent if (repo.parent / ".git").exists() else repo.parent


def codebase_file() -> Path:
    return state_dir() / "codebase.txt"


# ---- 不碰的資料夾：使用者自己列在這台的設定檔，不進 repo；備份與 token 統計都不讀 ----

def config_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "assistant-speaker-for-c"


def off_limits() -> list[Path]:
    """off-limits.txt：一行一個，寫專案名稱（在 Codebase 底下）或完整路徑；# 開頭是註解。"""
    try:
        lines = (config_dir() / "off-limits.txt").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    names = [line.strip() for line in lines if line.strip() and not line.strip().startswith("#")]
    return [Path(n).expanduser() if re.search(r"[/\\]|^~", n) else codebase_dir() / n for n in names]


def encode_path(path: str | Path) -> str:
    """~/.claude/projects 底下的資料夾名稱：路徑裡英數字以外的字元都換成 -。"""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def is_off_limits(path: str | Path) -> bool:
    """比對編碼後的名稱，路徑和 projects 底下的資料夾名稱都能用；包含它底下的子資料夾。不去看資料夾本身。"""
    name = encode_path(path).lower()
    return any(name == x or name.startswith(x + "-") for x in (encode_path(p).lower() for p in off_limits()))


def is_too_broad(path: str | Path) -> bool:
    """Codebase 資料夾、家目錄，或它們的上層：底下包著所有專案，不能當成一個專案。"""
    here = Path(os.path.normcase(os.path.abspath(path)))
    for top in (codebase_dir(), Path.home()):
        top = Path(os.path.normcase(os.path.abspath(top)))
        if here == top or here in top.parents:
            return True
    return False


def project_folder(cwd: str) -> str:
    """worktree（<專案>/.claude/worktrees/<名稱>）算在原本的專案底下。"""
    path = Path(cwd)
    for parent in path.parents:
        if parent.name == "worktrees" and parent.parent.name == ".claude":
            return str(parent.parent.parent)
    return cwd


def venv_python(windowed: bool = False) -> Path:
    """repo 的 venv 裡的 Python。windowed=True 時在 Windows 用 pythonw（排程、常駐服務，不跳黑視窗）。"""
    if IS_WINDOWS:
        return REPO / ".venv" / "Scripts" / ("pythonw.exe" if windowed else "python.exe")
    return REPO / ".venv" / "bin" / "python"


def system_tool(name: str) -> str:
    """Windows 內建程式（powershell、taskkill）的完整位置。只寫檔名的話，Windows 會先找目前的資料夾，可能執行到別人放在那裡的。"""
    folder = Path(os.environ.get("SystemRoot") or "C:/Windows") / "System32"
    return str(folder / "WindowsPowerShell" / "v1.0" / "powershell.exe" if name == "powershell" else folder / f"{name}.exe")


def run_hidden(args: list[str], **kwargs) -> subprocess.CompletedProcess:
    """subprocess.run，但 Windows 上不開主控台視窗：排程與儀表板由沒有主控台的 pythonw 執行，
    每叫一次 git、powershell 都會閃一個黑視窗。text=True 時預設用 UTF-8 解碼、壞字元換掉。"""
    if IS_WINDOWS:
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
    if kwargs.get("text") and "encoding" not in kwargs:
        kwargs.update(encoding="utf-8", errors="replace")
    return subprocess.run(args, **kwargs)


def run_limited(args: list[str], timeout: float, env: dict[str, str] | None = None, text: str | None = None) -> subprocess.CompletedProcess:
    """有時限的 run_hidden（一律收輸出、UTF-8）。時間到就連同它開的子程序一起結束，再拋 TimeoutExpired。text：從標準輸入給它的內容。

    subprocess.run 的 timeout 只結束第一層：git 底下的 ssh、git-remote-https 還握著輸出管線，照樣會一直等。"""
    group = {"creationflags": subprocess.CREATE_NO_WINDOW} if IS_WINDOWS else {"start_new_session": True}
    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL if text is None else subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            encoding="utf-8", errors="replace", env=env, **group)
    try:
        out, err = proc.communicate(text, timeout=timeout)
    except subprocess.TimeoutExpired:
        if IS_WINDOWS:
            run_hidden([system_tool("taskkill"), "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
        else:
            import signal

            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        proc.communicate()
        raise
    return subprocess.CompletedProcess(args, proc.returncode, out, err)


def spawn_detached(argv: list[str]) -> subprocess.Popen:
    """開一個要活過自己（例如 hook）的背景程序：Mac 開新的 session；Windows 脫離這裡的主控台與工作物件（job）。"""
    common = dict(cwd=REPO, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not IS_WINDOWS:
        return subprocess.Popen(argv, start_new_session=True, **common)
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    try:
        # 跳出 Claude Code 的 job，hook 結束時才不會被一起收掉；job 不允許時退回不跳出
        return subprocess.Popen(argv, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **common)
    except OSError:
        return subprocess.Popen(argv, creationflags=flags, **common)


def pid_alive(pid: int) -> bool:
    if IS_WINDOWS:
        # Windows 的 os.kill(pid, 0) 不是「檢查」，是真的送出 Ctrl+C，所以改問系統
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


class FileLock:
    """跨程序的檔案鎖（Mac：flock；Windows：msvcrt.locking）。

    wait=None 一直等；wait=秒數 等到時間到就拋 TimeoutError，呼叫端決定略過或回報，
    不能在有時限的 hook 裡無限等下去。"""

    def __init__(self, name: str, wait: float | None = None):
        self.path = state_dir() / name
        self.wait = wait

    def __enter__(self):
        self.fh = open(self.path, "a+b")
        deadline = None if self.wait is None else time.monotonic() + self.wait
        while True:
            try:
                self._try_lock()
                return self
            except OSError:
                if deadline is not None and time.monotonic() >= deadline:
                    self.fh.close()
                    raise TimeoutError(f"{self.path.name} 被另一個程序鎖著")
                time.sleep(0.05)

    def _try_lock(self) -> None:
        if IS_WINDOWS:
            import msvcrt

            self.fh.seek(0)
            msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def __exit__(self, *exc):
        try:
            if IS_WINDOWS:
                import msvcrt

                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.fh, fcntl.LOCK_UN)
        finally:
            self.fh.close()


def write_atomic(path: Path, content: str | bytes, check=None) -> None:
    """先寫暫存檔再換上去。check 見 move。

    暫存檔名每次都不同：好幾個 session 會同時寫同一個檔，共用一個暫存檔名會互相搶走或寫壞。
    這只保證檔案完整；先讀再改再寫的地方要另外拿 FileLock，不然後寫的會蓋掉先寫的。"""
    fd, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content.encode("utf-8") if isinstance(content, str) else content)
        move(tmp, path, check=check)
    finally:
        tmp.unlink(missing_ok=True)


def read_text(path: Path, wait: float = 0.5) -> str:
    """讀會被別的程序用 write_atomic 換掉的檔案。Windows 上剛好在換的那一瞬間會 PermissionError，等一下再試，最多等 wait 秒。"""
    deadline = time.monotonic() + wait
    while True:
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.01)


def patiently(do, wait: float = 5) -> None:
    """做一件會換掉或刪掉檔案的事。Windows 上有程式正開著它、或防毒正在掃描時會 PermissionError，等一下再試，最多等 wait 秒。
    剛刪掉的檔案還有人開著時，刪資料夾說的是「不是空的」，一樣要等。do 會整個重做一次。"""
    deadline = time.monotonic() + wait
    while True:
        try:
            do()
            return
        except OSError as error:
            if not (isinstance(error, PermissionError) or error.errno == errno.ENOTEMPTY) or time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def move(source: Path, target: Path, wait: float = 1, check=None) -> None:
    """改名（目標是檔案就蓋掉）。檔案正被使用就等一下再試，見 patiently。check 每次要換之前都會呼叫，它拋例外就不換。"""
    def replace():
        if check:
            check()
        source.replace(target)

    patiently(replace, wait)


def clear_tree(path: Path) -> None:
    """整個資料夾刪掉，沒有就算了。檔案正被使用就等一下再試，還是刪不掉才拋例外。"""
    patiently(lambda: path.exists() and shutil.rmtree(path))


def remove_tree(path: Path) -> None:
    """整個資料夾刪掉；沒有、或刪不乾淨都不拋例外。給裡面有 .git 的資料夾用：git 的物件檔是唯讀的，
    Windows 上要先拿掉唯讀才刪得掉，shutil.rmtree(ignore_errors=True) 會默默留下一半。"""
    def make_writable(step, name, error):
        if step is not os.unlink:  # 只處理檔案：資料夾改了權限，在 Mac 上反而會變成讀不到、再也刪不掉
            return
        try:
            os.chmod(name, stat.S_IWRITE)
            os.unlink(name)
        except OSError:
            pass

    shutil.rmtree(path, onexc=make_writable)


def isolated() -> bool:
    """指定了別的狀態資料夾（測試、開發）：不能去動真正在用的那一份，例如桌面 App、登錄檔和 Windows 的排程。"""
    return bool(os.environ.get("XDG_STATE_HOME"))


def real_home() -> bool:
    """家目錄是不是這個帳號真正的那一個。"""
    if IS_WINDOWS:
        real = os.environ.get("HOMEDRIVE", "") + os.environ.get("HOMEPATH", "")
    else:
        import pwd

        real = pwd.getpwuid(os.getuid()).pw_dir
    return bool(real) and os.path.realpath(real) == os.path.realpath(Path.home())


def private_folder(path: Path) -> Path:
    """只有自己進得去的資料夾，沒有就建立。裡面有使用者說過的話、記憶的備份，而 Mac 預設讓同一台電腦的其他帳號也進得去。
    已經在的也改：以前的版本照系統的預設。Windows 的使用者資料夾本來就只有自己能進去。App 的 store.rs 也會建立同一個資料夾，規則一樣。"""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not IS_WINDOWS and stat.S_IMODE(path.stat().st_mode) != 0o700:
        with contextlib.suppress(OSError):  # 放在不支援權限的磁碟上，照樣要能用
            path.chmod(0o700)
    return path


def state_dir() -> Path:
    return private_folder(Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "assistant-speaker-for-c")


def _safe(session_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", session_id)[:100] or "unknown"


# ---- 朗讀開關：每個 session 一個檔，內容是 on、once、next-pending 或 silent（見 silence） ----

def speak_mode(session_id: str) -> str:
    path = state_dir() / "speak" / _safe(session_id)
    try:
        return path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return "off"


def set_speak_mode(session_id: str, mode: str) -> None:
    folder = state_dir() / "speak"
    folder.mkdir(exist_ok=True)
    path = folder / _safe(session_id)
    if mode == "off":
        path.unlink(missing_ok=True)
    else:
        path.write_text(mode, encoding="utf-8")


def silence(session_id: str) -> None:
    """使用者關掉朗讀：正在做的這一輪也不念，連在人物旁邊問的也是，只剩字幕。下次說話時由 prompt_hook 變回一般的關閉。"""
    set_speak_mode(session_id, "silent")


def speaking_sessions() -> list[str]:
    """開了朗讀的對話。"""
    folder = state_dir() / "speak"
    return sorted(path.name for path in folder.iterdir() if speak_mode(path.name) == "on") if folder.is_dir() else []


def keep_speak_mode(session_id: str) -> None:
    """還在用的開關更新一下時間，不然同一個 session 用久了會被 cleanup 當成過期清掉。"""
    try:
        os.utime(state_dir() / "speak" / _safe(session_id))
    except OSError:
        pass


# ---- 語速：所有 session 共用，微軟語音的百分比，例如 +10% ----

DEFAULT_RATE = "+10%"  # 神經語音原本的速度，念回覆這種條列的短句偏慢
_RATE = re.compile(r"^[+-]?\d{1,3}%$")


def normalize_rate(value: str) -> str | None:
    """接受 15、+15、+15%、-10% 這類寫法；範圍限制在 -50% 到 +100%。"""
    value = value.strip().replace("％", "%")
    if not value.endswith("%"):
        value += "%"
    if not value.startswith(("+", "-")):
        value = "+" + value
    if not _RATE.match(value) or not -50 <= int(value[:-1]) <= 100:
        return None
    return value


def speech_rate() -> str:
    try:
        return normalize_rate(read_text(state_dir() / "rate")) or DEFAULT_RATE
    except FileNotFoundError:
        return DEFAULT_RATE


def set_speech_rate(rate: str) -> None:
    (state_dir() / "rate").write_text(rate, encoding="utf-8")


# ---- 句子之間的停頓：毫秒，所有 session 共用 ----

DEFAULT_PAUSE_MS = 200  # 微軟語音預設約 500 毫秒，條列的短句念起來會一直斷開


def normalize_pause(value: str) -> int | None:
    """接受 150、150ms 這類寫法；範圍 0 到 2000 毫秒。"""
    value = value.strip().lower().removesuffix("ms").strip()
    if not value.isdigit() or not 0 <= int(value) <= 2000:
        return None
    return int(value)


def pause_ms() -> int:
    try:
        value = normalize_pause(read_text(state_dir() / "pause"))
    except FileNotFoundError:
        return DEFAULT_PAUSE_MS
    return DEFAULT_PAUSE_MS if value is None else value


def set_pause_ms(value: int) -> None:
    (state_dir() / "pause").write_text(str(value), encoding="utf-8")


# ---- 記住每個 session 的對話紀錄檔位置，給「念剛才那則」用 ----

def remember_transcript(session_id: str, transcript_path: str) -> None:
    folder = state_dir() / "transcripts"
    folder.mkdir(exist_ok=True)
    (folder / _safe(session_id)).write_text(transcript_path, encoding="utf-8")


def transcript_for(session_id: str) -> str | None:
    try:
        return (state_dir() / "transcripts" / _safe(session_id)).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None


def log_error(where: str, error: BaseException) -> None:
    """hook 不能讓錯誤外露，但要留紀錄，不然壞了也沒人知道。

    都在 except 裡呼叫，所以自己不能再拋例外：記不下來就算了，太大的檔剛好被占著就繼續往後寫。"""
    path = state_dir() / "error.log"
    # 編碼錯誤的 repr 會帶出整段原文，可能是金鑰
    what = f"{type(error).__name__}: {error}" if isinstance(error, UnicodeError) else repr(error)
    try:
        if path.exists() and path.stat().st_size > 200_000:
            path.unlink()
    except OSError:
        pass
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {where}: {what}\n")
    except OSError:
        pass


HANDOFF_DAYS = 90  # 交接紀錄留多久；清掉的日期，工作日誌就查不到了


def cleanup() -> None:
    """清掉過期的暫存檔與舊 session 的紀錄，並限制事件檔大小。儀表板每 6 小時跑一次，朗讀前也會跑。"""
    root = state_dir()
    if config_dir().is_dir():
        private_folder(config_dir())  # 使用者照說明自己建立的，權限可能沒有設
    hour, day = 3600, 86400
    for pattern, age in (
        ("speak-*", hour), ("*.tmp", hour), ("*/*.tmp", hour), ("handoffs/*/*.tmp", hour),
        ("transcripts/*", 14 * day), ("speak/*", 14 * day), ("steps/*", 14 * day),
        ("handoffs/*/*.md", HANDOFF_DAYS * day),
        ("open_dashboard.html", 0),  # 以前有網頁版時留下的，現在沒有人會用
    ):
        for path in root.glob(pattern):
            try:
                if path.name != "todo.md" and path.is_file() and path.stat().st_mtime < time.time() - age:
                    path.unlink()
            except OSError:
                pass
    for folder in root.glob("handoffs/*"):
        try:
            folder.rmdir()  # 只刪得掉空的
        except OSError:
            pass
    events = root / "events.jsonl"
    if events.exists() and events.stat().st_size > 1_000_000:
        events.unlink()


# ---- 給之後的角色視窗用的接點：朗讀開始／結束時記一筆事件 ----

def emit(event: str, **fields) -> None:
    record = {"event": event, "time": time.time(), **fields}
    with open(state_dir() / "events.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


# ---- launchd（只有 Mac）----

def load_agent(path: Path, plist: str) -> str:
    """換上新的設定並讓它開始跑。回傳錯誤訊息，成功是空字串。"""
    domain = f"gui/{os.getuid()}"
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["launchctl", "bootout", domain, str(path)], capture_output=True)
    path.write_text(plist, encoding="utf-8")
    for wait in (0, 0.5, 1, 2, 4):  # bootout 不等舊的真的結束就回來，馬上載入可能會失敗
        time.sleep(wait)
        loaded = subprocess.run(["launchctl", "bootstrap", domain, str(path)], capture_output=True, text=True)
        if loaded.returncode == 0:
            return ""
    return loaded.stderr.strip() or str(loaded.returncode)


# ---- 系統通知 ----

def notify(title: str, message: str) -> None:
    """跳一則系統通知。"""
    if IS_WINDOWS:
        # Windows 10/11 的通知：用 PowerShell 內建的 WinRT 介面，不用另外裝模組。訊息從環境變數傳，不拼進指令。
        script = (
            "[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]|Out-Null;"
            "$x=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
            "$t=$x.GetElementsByTagName('text');$t.Item(0).InnerText=$env:ARG_TITLE;$t.Item(1).InnerText=$env:ARG_MSG;"
            "$app='{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe';"
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))"
        )
        run_hidden(
            [system_tool("powershell"), "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, env={**os.environ, "ARG_TITLE": title, "ARG_MSG": message},
        )
        return
    # 文字用參數傳，不拼進腳本：不用跳脫，中文也不會變成 AppleScript 看不懂的 \uXXXX
    script = ["on run argv", "display notification (item 2 of argv) with title (item 1 of argv)", "end run"]
    shown = subprocess.run(
        ["osascript", *(part for line in script for part in ("-e", line)), title, message], capture_output=True, text=True,
    )
    if shown.returncode != 0:
        log_error("notify", RuntimeError(shown.stderr.strip()[:200]))
