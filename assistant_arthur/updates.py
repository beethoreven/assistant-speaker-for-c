"""檢查有沒有新版：每天看一次 GitHub 上最新的 Release，有就在設定頁顯示下載連結。不會自己下載或安裝。

只有從安裝檔裝的才檢查。查不到（沒有網路、還沒有 Release）就當作沒有新版，不打擾使用者。
"""

from __future__ import annotations

import json
import re
import time
import urllib.request

from assistant_arthur import state

REPO = "beethoreven/assistant-speaker-for-c"
FILE = "update.json"
EVERY = 86400
TIMEOUT = 15


def _numbers(version: str) -> tuple[int, ...] | None:
    found = re.fullmatch(r"v?(\d+(?:\.\d+)*)", version.strip())
    return tuple(int(part) for part in found[1].split(".")) if found else None


def _read() -> dict:
    try:
        data = json.loads((state.state_dir() / FILE).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def check() -> None:
    """一天最多問一次；沒問到就留著上次的結果。"""
    if not state.packaged() or time.time() - _read().get("checked", 0) < EVERY:
        return
    found = {key: value for key, value in _read().items() if key != "checked"}
    request = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/latest",
                                     headers={"Accept": "application/vnd.github+json", "User-Agent": "assistant-arthur"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            data = json.loads(response.read())
        found = {"version": str(data["tag_name"]).removeprefix("v"), "url": str(data["html_url"])}
    except (OSError, ValueError, KeyError, TypeError):  # HTTPError 也是 OSError
        pass
    state.write_atomic(state.state_dir() / FILE, json.dumps({**found, "checked": time.time()}))


def newer() -> dict | None:
    """比這一份新的版本和下載頁；沒有就是 None。"""
    built, found = state.packaged(), _read()
    here, there = _numbers(built["version"]) if built else None, _numbers(str(found.get("version", "")))
    url = str(found.get("url", ""))
    if not here or not there or there <= here or not url.startswith(f"https://github.com/{REPO}/"):
        return None
    return {"version": found["version"], "url": url}
