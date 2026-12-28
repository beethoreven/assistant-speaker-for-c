"""桌面人物（assistant-arthur-desktop）的接點：把聲音、表情和 Claude 的工作狀態交給它。

那個 App 是另外一個程式，一行一個 JSON 溝通，只有同一個使用者連得到：Mac 走狀態資料夾裡的 desktop.sock，Windows 走具名管道。
App 沒開、當掉或沒安裝時，這裡的每個函式都會很快放棄，朗讀照舊用系統的播放方式，hook 不會被拖住。
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import time
from pathlib import Path

from assistant_arthur import state

NAME = "assistant-arthur-desktop"
LABEL = "com.assistant-arthur.desktop"
QUICK = 0.4  # 秒；hook 裡用，App 忙或卡住時不能讓使用者等
PLAY_LIMIT = 180  # 一段聲音最多一分鐘左右，超過這麼久一定是 App 卡住了


def app_path() -> Path:
    """Mac 是 .app，Windows 是 .exe。"""
    if chosen := os.environ.get("ASSISTANT_ARTHUR_APP"):  # 給測試用
        return Path(chosen)
    if not state.IS_WINDOWS:
        return Path("/Applications/語音助教.app")
    # 從安裝檔裝的，這份程式就在 App 的資料夾裡；從 repo 執行的，看安裝程式留下的紀錄
    return (state.REPO.parent if state.packaged() else _installed_in()) / f"{NAME}.exe"


def _installed_in() -> Path:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{NAME}_is1") as key:
            return Path(winreg.QueryValueEx(key, "InstallLocation")[0])
    except OSError:
        return Path.home() / ".local" / "share" / "assistant-arthur"


# ---- 連到 App ----

def _pipe() -> str:
    """Windows 的管道名稱。跟著狀態資料夾走，隔離的環境（例如測試）不會連到真正的 App。App 的 windows/app/win/Pipe.cs 用同一個算法。"""
    folder = os.path.normcase(os.path.abspath(state.state_dir()))
    return rf"\\.\pipe\{NAME}-" + hashlib.sha256(folder.encode("utf-8")).hexdigest()[:16]


def _pipe_ready() -> bool:
    """有 App 在等人連進去。沒開會立刻回答；只是問，不會真的連。"""
    import ctypes

    return bool(ctypes.windll.kernel32.WaitNamedPipeW(_pipe(), int(QUICK * 1000)))


def _own_pipe(handle: int) -> bool:
    """這個管道是不是自己這個使用者開的。名稱算得出來，App 沒開時，別的帳號可以先用同樣的名稱開一個來收話。
    跟 App 裡 C# 的 CurrentUserOnly 一樣看管道的擁有者。用系統管理員身分開的，擁有者是系統管理員群組，所以比的是「在不在自己的身分裡」。"""
    import ctypes
    from ctypes import byref, c_void_p, wintypes

    security, owner, about, own = ctypes.WinDLL("advapi32"), c_void_p(), c_void_p(), wintypes.BOOL()
    if security.GetSecurityInfo(c_void_p(handle), 6, 1, byref(owner), None, None, None, byref(about)):  # 6 是系統物件，1 是只問擁有者
        return False
    try:
        return bool(security.CheckTokenMembership(None, owner, byref(own)) and own.value)
    finally:
        ctypes.WinDLL("kernel32").LocalFree(about)


def _connect_pipe():
    """連上 App 的管道。沒開、或不是自己這個使用者開的，都當作沒開。"""
    if not _pipe_ready():
        raise FileNotFoundError(_pipe())
    from multiprocessing.connection import Client

    pipe = Client(_pipe(), family="AF_PIPE")
    if not _own_pipe(pipe.fileno()):
        pipe.close()
        raise PermissionError(f"{_pipe()} 是別的使用者開的")
    return pipe


def _connect() -> socket.socket:
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    connection.settimeout(QUICK)
    try:
        connection.connect(str(state.state_dir() / "desktop.sock"))
    except OSError:
        connection.close()
        raise
    return connection


def running() -> bool:
    """App 開著就算數，不管是從開關打開的，還是使用者自己點開的。"""
    try:
        (_connect_pipe() if state.IS_WINDOWS else _connect()).close()
        return True
    except OSError:
        return False


def _exchange(line: bytes, timeout: float) -> bytes:
    """送一行、收一行。這個程序被結束時，連線會跟著斷。"""
    if state.IS_WINDOWS:
        with _connect_pipe() as pipe:
            pipe.send_bytes(line)
            if not pipe.poll(timeout):
                raise TimeoutError
            return pipe.recv_bytes()
    with _connect() as connection:
        connection.settimeout(timeout)
        connection.sendall(line)
        with connection.makefile("rb") as reader:
            return reader.readline()


def _ask(request: dict, timeout: float) -> dict | None:
    """送一個指令並等回覆；連不上或逾時就是 None。"""
    try:
        reply = json.loads(_exchange(json.dumps(request, ensure_ascii=False).encode("utf-8") + b"\n", timeout) or b"null")
        return reply if isinstance(reply, dict) else None
    except (OSError, EOFError, ValueError):
        return None


def play(path: str, face: str | None = None, text: str = "") -> bool:
    """請人物播這段聲音並對嘴，下面同步顯示 text，播完才回傳。回傳 False 代表沒播成，由呼叫端自己播。

    這個程序被結束時連線會跟著斷，App 就會停止播放。"""
    reply = _ask({"cmd": "play", "path": str(path), "text": text or None, **({"face": face} if face else {})}, PLAY_LIMIT)
    if reply and not reply.get("ok"):
        state.log_error("avatar.play", RuntimeError(str(reply.get("error"))))
    return bool(reply and reply.get("ok"))


def reload() -> None:
    """角色資料夾有變動，請人物重新讀。"""
    _ask({"cmd": "reload"}, QUICK)


def restored(login: bool) -> bool:
    """設定從備份拿回來了：請 App 重新讀，並照備份設定「登入時自動打開」。App 沒開就是 False。"""
    return bool(_ask({"cmd": "restored", "login": login}, 5))


def quiet() -> None:
    """整則回覆念完了：回到平常的表情。"""
    _ask({"cmd": "stop"}, QUICK)


def caption(text: str) -> None:
    """不出聲，只用字幕顯示。"""
    _ask({"cmd": "caption", "text": text}, QUICK)


def work(session_id: str, what: str, prompt: str | None = None) -> bool:
    """告訴人物 Claude 現在的狀態：thinking、done 或 asking（需要使用者處理）。

    回傳這一輪是不是使用者在 App 裡問的；prompt 是剛送出的話，App 靠它認出來。"""
    if not session_id:
        return False
    reply = _ask({"cmd": "work", "session": session_id, "state": what, "prompt": prompt}, QUICK)
    return bool(reply and reply.get("from_app"))


def faces() -> list[str]:
    """目前這個人物會做的表情；App 沒開就是空的。"""
    status = (_ask({"cmd": "status"}, QUICK) or {}).get("status") or {}
    return next((item["faces"] for item in status.get("avatars", []) if item.get("id") == status.get("avatar")), [])


def current() -> str:
    """目前選的人物代號；沒有開人物就是空字串。"""
    if not running():
        return ""
    try:
        data = json.loads(state.read_text(state.state_dir() / "desktop.json"))
        return str(data.get("avatar") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def sync_voice() -> None:
    """人物可能剛在選單列換過：切到這個人物上次用的聲音。"""
    from assistant_arthur import voices

    character = current()
    if character and character != voices.character():
        voices.select_character(character)


# ---- 開關 ----

RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _login_item() -> Path:
    """Mac 上，App 選單的「登入時自動打開」放的設定檔。"""
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def opens_at_login() -> bool:
    """「登入時自動打開」開著嗎。Mac 是一個設定檔，Windows 是登錄檔裡的一個值，都由 App 寫入。"""
    if not state.IS_WINDOWS:
        return _login_item().exists()
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as key:
            return not state.isolated() and bool(winreg.QueryValueEx(key, NAME)[0])
    except FileNotFoundError:
        return False


def follow_login() -> None:
    """登入時要打開的是現在這一個 App。Mac 的 App 換過名稱或位置時，設定檔還寫著舊的，登入時會打開舊版，舊版刪掉的話就什麼都沒有。
    Windows 每一版都裝在同一個位置，不用改。"""
    import plistlib
    from xml.parsers.expat import ExpatError

    program = app_path() / "Contents" / "MacOS" / NAME
    if state.IS_WINDOWS or not program.is_file():
        return
    try:
        settings = plistlib.loads(_login_item().read_bytes())
    except (OSError, ValueError, ExpatError):
        return  # 沒有打開，或看不懂
    if settings.get("ProgramArguments") != [str(program)]:
        state.write_atomic(_login_item(), plistlib.dumps(settings | {"ProgramArguments": [str(program)]}).decode())


def forget_login() -> None:
    """取消「登入時自動打開」。只刪設定：從登入項目啟動的 App 正在執行，在 Mac 停掉服務會連它一起結束。"""
    if not state.IS_WINDOWS:
        _login_item().unlink(missing_ok=True)
    elif not state.isolated():
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN, access=winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, NAME)
        except FileNotFoundError:
            pass


def _wait(on: bool) -> bool:
    """等 App 真的開好或結束，儀表板重畫時才會是對的。剛開機時打開 App 可能要好幾秒。"""
    for _ in range(150):
        if running() is on:
            return True
        time.sleep(0.1)
    return False


def _open() -> bool:
    """在背景打開 App，不搶走正在打字的視窗。沒辦法打開就是 False。"""
    if not state.IS_WINDOWS:
        subprocess.run(["open", "-g", str(app_path())], capture_output=True)
    elif os.environ.get("CLAUDECODE"):
        return _ask_service_to_open()
    else:
        state.spawn_detached([str(app_path()), "--no-dashboard"])
    return True


def _ask_service_to_open() -> bool:
    """在 Claude 的對話裡不能直接打開：Claude 桌面版更新時會一起被關掉；它看到的 AppData 也跟平常不同，防毒檢查裡面的新程式時會讓電腦藍屏。
    所以請背景服務打開，服務沒在執行就是 False。"""
    from assistant_arthur import dashboard

    try:
        dashboard.ask("/api/feature", {"key": "avatar", "on": True}, dashboard.PORT)
        return True
    except RuntimeError:
        return False


def apply(on: bool) -> str:
    """跟著開關打開或結束 App；關掉時連登入自動打開一起取消。回傳給人看的結果。"""
    if state.isolated():
        return ""
    if not on:
        forget_login()
        _ask({"cmd": "quit"}, QUICK)
        return "桌面人物已關閉。" if _wait(False) else "桌面人物關閉失敗：App 沒有回應。"
    if not app_path().exists():
        return f"還沒安裝桌面人物：找不到 {app_path()}"
    if not _open():
        return "桌面人物打開失敗：背景服務沒有回應。請從開始功能表打開「語音助教」。"
    return "桌面人物已打開。" if _wait(True) else "桌面人物打開失敗：App 沒有回應。"


def open_dashboard() -> str:
    """打開 App 的控制台，App 沒開就先打開。回傳沒有打開的原因。"""
    if not running():
        if not app_path().exists():
            from assistant_arthur import updates

            return f"控制台在語音助教的 App 裡，這台還沒裝。到 https://github.com/{updates.REPO}/releases/latest 下載。"
        said = apply(True)
        if not running():
            return said or "這是開發或測試用的狀態資料夾，不會打開 App。"
    if (_ask({"cmd": "open", "window": "dashboard"}, QUICK) or {}).get("ok"):
        return ""
    return "控制台沒有打開：App 沒有回應。請結束語音助教，再打開一次。"


# ---- 跟人物對話：把 App 裡附的外掛和 hook 掛到 Claude Code ----

ASK_HOOK = "PermissionRequest"
ASK_TIMEOUT = 3600  # 秒；使用者可能離開一下才回來。同時 Claude 自己的視窗也一直可以回答


def plugin_link() -> Path:
    """放在這裡的外掛，每個新對話都會自動載入。"""
    return Path.home() / ".claude" / "skills" / NAME


def _plugin() -> Path:
    """App 裡附的外掛。"""
    return app_path().parent / "mod" if state.IS_WINDOWS else app_path() / "Contents" / "Resources" / "mod"


def _ask_command() -> str:
    from assistant_arthur import install

    return install.hook_command(app_path() if state.IS_WINDOWS else app_path() / "Contents" / "MacOS" / NAME, "--ask")


def hook_settings(settings: dict, on: bool) -> bool:
    """在 settings（就地修改）加上或拿掉「在 App 裡回答」的 hook，回傳有沒有變更。別人的 hook 不動。"""
    from assistant_arthur import install

    hooks = install.hook_events(settings)
    before = json.dumps(settings, sort_keys=True)
    entries = install.strip_hooks(hooks.get(ASK_HOOK, []), lambda command: NAME in command)
    if on:
        entries.append({"hooks": [{"type": "command", "command": _ask_command(), **install.hook_shell(), "timeout": ASK_TIMEOUT}]})
    if entries:
        hooks[ASK_HOOK] = entries
    else:
        hooks.pop(ASK_HOOK, None)
    return json.dumps(settings, sort_keys=True) != before


def apply_chat(on: bool) -> str:
    """跟著開關掛上或拿掉。只影響之後新開的對話。"""
    if state.isolated():
        return ""
    from assistant_arthur import install

    if on and not _plugin().is_dir():
        return f"還沒安裝桌面人物：找不到 {_plugin()}"
    install.change_settings(Path.home(), lambda settings: hook_settings(settings, on))
    link = plugin_link()
    if link.is_symlink() or link.is_junction():
        install.remove_link(link)
    if on:
        link.parent.mkdir(parents=True, exist_ok=True)
        install.make_link(link, _plugin())
    return "新開的對話可以跟人物說話了。" if on else "已關閉跟人物對話。"
