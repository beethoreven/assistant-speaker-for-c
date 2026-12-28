"""做好的角色：清單、個性與配的聲音。檔案在狀態資料夾的 avatars/<代號>/，由桌面人物讀取。"""

from __future__ import annotations

import json
import math
import re
import shutil
from pathlib import Path

from assistant_speaker_for_c import avatar, state, voices

# 個性的四個數字：最小、最大、預設。意思寫在桌面人物的 face.rs
STYLE = {"smile": (0.0, 1.0, 1.0), "energy": (0.3, 1.5, 1.0), "eyes": (0.5, 1.2, 1.0), "mouth": (-0.8, 0.6, 0.0)}

NAME_LIMIT = 30


def folder(character: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", character):
        raise ValueError("沒有這個角色。")
    return state.state_dir() / "avatars" / character


def profile(path: Path) -> dict:
    try:
        data = json.loads((path / "profile.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def number(value) -> float | None:
    """個性檔裡的數字；寫成別的東西、或大得離譜就是 None。"""
    try:
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None
    except OverflowError:
        return None


def listing() -> list[dict]:
    root = state.state_dir() / "avatars"
    remembered = voices.by_character()
    result = []
    for path in sorted(root.iterdir()) if root.is_dir() else []:
        if path.name.startswith(".") or not (path / "character.p2lrt").is_file():
            continue
        about = profile(path)
        style, replace = (about.get(key) if isinstance(about.get(key), dict) else {} for key in ("style", "replace"))
        portrait = path / "portrait.jpg"
        result.append({
            "id": path.name,
            "name": str(about.get("name") or path.name),
            "description": str(about.get("description") or ""),
            "style": {key: default if (n := number(style.get(key))) is None else n for key, (_, _, default) in STYLE.items()},
            "replace": {str(k): str(v) for k, v in replace.items()},
            "voice": remembered.get(path.name, ""),
            "portrait": str(portrait) if portrait.exists() else "",
        })
    return result


def save(character: str, changes: dict) -> None:
    """只改有給的部分；自己的表情、參數上下限這些手動調的設定都留著。"""
    path = folder(character)
    if not (path / "character.p2lrt").is_file():
        raise ValueError("沒有這個角色。")
    about = profile(path)
    if name := str(changes.get("name") or "").strip():
        about["name"] = name[:NAME_LIMIT]
    if "description" in changes:
        about["description"] = str(changes["description"])[:1000]
    if isinstance(changes.get("style"), dict):
        about["style"] = {
            key: round(min(high, max(low, float(changes["style"].get(key, default)))), 3) for key, (low, high, default) in STYLE.items()
        }
    if isinstance(changes.get("replace"), dict):
        about["replace"] = {str(k): str(v) for k, v in changes["replace"].items() if k and v and k != v}
    state.write_atomic(path / "profile.json", json.dumps(about, ensure_ascii=False, indent=1))
    if voice := voices.find(str(changes.get("voice") or "")):
        voices.remember(character, voice)
    avatar.reload()


def add(character: str, name: str, model: Path, picture: Path | None) -> None:
    """放進角色清單。同一個角色重做時，之前調好的個性留著。"""
    path = folder(character)
    path.mkdir(parents=True, exist_ok=True)
    if not (path / "profile.json").exists():
        state.write_atomic(path / "profile.json", json.dumps({"name": name or "新角色", "front_only": True}, ensure_ascii=False, indent=1))
    if picture and picture.exists():
        shutil.copyfile(picture, path / "portrait.jpg")
    fresh = path / "character.p2lrt.new"
    shutil.copyfile(model, fresh)
    state.move(fresh, path / "character.p2lrt")  # 重做的可能是正在桌面上的角色
    avatar.reload()
