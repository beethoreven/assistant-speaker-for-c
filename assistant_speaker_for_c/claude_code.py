"""這台有沒有能用的 Claude Code。沒有的話，語音助教什麼都做不了，App 會整個鎖住並說明怎麼裝、怎麼登入。

- 只看有沒有登入，不看是哪一種方案：用 API key 登入的也能用。
- 只裝桌面版的人沒有終端機指令，桌面版的登入也查不到，所以用過桌面版的 Code 就算數。
- 確定沒裝或沒登入才鎖。查不出來（逾時、舊版沒有這個指令、輸出看不懂）就放行：誤鎖比誤放嚴重。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from assistant_speaker_for_c import state

TIMEOUT = 20
NOT_FOUND = 127
READY, SIGNED_OUT, MISSING, UNKNOWN = "ready", "signed_out", "missing", "unknown"


def _places() -> list[Path]:
    home = Path.home()
    if state.IS_WINDOWS:
        return [home / ".local" / "bin" / "claude.exe"]
    return [home / ".local/bin/claude", home / ".claude/local/claude", Path("/opt/homebrew/bin/claude"), Path("/usr/local/bin/claude")]


def _ask() -> str | None:
    """`claude auth status` 說了什麼；沒有這個指令就是 None。

    從 App 啟動時沒有使用者終端機的 PATH，所以先用登入環境執行，再找常見的位置。登入環境可能要好幾秒，只開一次。"""
    if state.IS_WINDOWS:
        found = shutil.which("claude")
    else:
        found = None
        done = state.run_limited(["/bin/zsh", "-lic", f"command -v claude >/dev/null || exit {NOT_FOUND}; exec claude auth status"], timeout=TIMEOUT)
        if done.returncode != NOT_FOUND:
            return done.stdout
    found = found or next((str(path) for path in _places() if path.is_file()), None)
    return state.run_limited([found, "auth", "status"], timeout=TIMEOUT).stdout if found else None


def _desktop_places() -> list[Path]:
    """桌面版放對話清單的資料夾。Windows 從商店格式安裝的在 Claude-Data 底下，每種安裝一個資料夾；早期的在 Roaming
    （App 的 core/Library.cs 用同一個規則）。"""
    if not state.IS_WINDOWS:
        return [Path.home() / "Library/Application Support/Claude"]
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    return [*(local / "Claude-Data").glob("*"), Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming") / "Claude"]


def _used_in_desktop() -> bool:
    return any(next((place / "claude-code-sessions").rglob("*.json"), None) for place in _desktop_places())


def _signed_in(text: str) -> bool | None:
    try:  # 登入環境的設定檔可能先印出別的東西，只取 JSON 那一段
        answer = json.loads(text[text.index("{"):text.rindex("}") + 1]).get("loggedIn")
    except (ValueError, AttributeError):
        return None
    return answer if isinstance(answer, bool) else None


def status() -> str:
    try:
        text = _ask()
        signed_in = _signed_in(text) if text is not None else False
        if signed_in or _used_in_desktop():
            return READY
        if signed_in is None:
            return UNKNOWN
        return MISSING if text is None else SIGNED_OUT
    except (OSError, subprocess.TimeoutExpired) as error:
        state.log_error("claude-code", error)
        return UNKNOWN
