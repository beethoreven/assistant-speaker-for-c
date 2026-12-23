"""使用者自己貼進來的金鑰：存在設定資料夾，只在這台電腦，權限只給自己。畫面上只看得到有沒有設定。"""

from __future__ import annotations

import os
import re
from pathlib import Path

from assistant_arthur import state


def file(name: str) -> Path:
    return state.config_dir() / f"{name}.env"


def read(name: str, key: str) -> str:
    try:
        found = re.search(rf"^{key}=(\S+)", file(name).read_text(encoding="utf-8"), re.M)
    except FileNotFoundError:
        return ""
    return found.group(1) if found else ""


def save(name: str, key: str, value: str) -> None:
    """空的就是刪掉。"""
    path = file(name)
    if not value:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = path.with_suffix(".new")
    with open(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:
        fh.write(f"{key}={value}\n")
    fresh.replace(path)
