"""從備份一次拿回全部：Claude Code 的全域設定、自己寫的 skill、記憶，加上人物和助教阿蛇的設定。

先用 preview() 列出會新增、會改到什麼給使用者看，再由 run() 做。
- 這台沒有的檔案直接補上。這台有、內容不同的預設不動，使用者勾了才換，原本的留在狀態資料夾的 before-restore/。
- settings.json 裡助教阿蛇自己的 hook 記著備份那時程式的位置，一律換成現在這一份的。
- 只還原同一種系統的備份：另一種系統的路徑和 hook 寫法不同，放回來會壞。
"""

from __future__ import annotations

import json
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from assistant_arthur import avatar, backup, features, install, settings_backup, state
from assistant_arthur.modeling import vault

LABELS = {"claude-md": "全域 CLAUDE.md", "settings": "Claude Code 的全域設定", "hooks": "全域 hook", "scheduled-tasks": "排程任務",
          "gitignore-global": "全域 gitignore", "gitconfig": "git 設定"}


@dataclass
class Unit:
    """使用者看得懂的一項，例如一個 skill 或一個專案的記憶。"""

    key: str
    name: str
    group: str
    missing: list[tuple[Path, Path]] = field(default_factory=list)
    different: list[tuple[Path, Path]] = field(default_factory=list)
    newer: bool = False  # 這台的在備份之後又改過


def _label(key: str) -> tuple[str, str]:
    kind, _, name = key.partition(":")
    if kind == "skill":
        return name, "skill"
    if kind == "memory":
        return name, "記憶"
    return LABELS.get(key, key), "設定"


def _without_ours(settings: dict) -> dict:
    """拿掉助教阿蛇自己的 hook，剩下的才是使用者的設定。"""
    settings = json.loads(json.dumps(settings))
    hooks = settings.get("hooks", {})
    for event in list(hooks):
        entries = []
        for entry in hooks[event]:
            others = [h for h in entry.get("hooks", []) if not _ours(event, str(h.get("command", "")))]
            if others:
                entries.append({**entry, "hooks": others})
        if entries:
            hooks[event] = entries
        else:
            del hooks[event]
    if not hooks:
        settings.pop("hooks", None)
    return settings


def _ours(event: str, command: str) -> bool:
    spec = install.HOOKS.get(event)
    return bool(spec and spec["marker"] in command) or (event == avatar.ASK_HOOK and "assistant-arthur-desktop" in command)


def _comparable(key: str, text: str) -> str:
    if key == "settings":
        try:
            return json.dumps(_without_ours(json.loads(text)), sort_keys=True)
        except (ValueError, AttributeError):
            return text
    if key == "gitconfig":  # 備份時拿掉了註解
        return "\n".join(line.rstrip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith(("#", ";")))
    return text.replace("\r\n", "\n")


def _source() -> tuple[Path | None, float]:
    """這種系統的全域備份在哪裡、什麼時候備份的。沒有備份過就是 None。"""
    root = backup.workspace()
    folder = root / backup.BACKUP_DIR
    if not (folder / "MANIFEST.json").is_file():
        return None, 0.0
    when = backup._git("log", "-1", "--format=%ct", "--", backup.BACKUP_DIR, cwd=root).stdout.strip()
    return folder, float(when or 0)


def units() -> list[Unit]:
    folder, when = _source()
    if folder is None:
        return []
    home = backup._home()
    found = []
    for entry in json.loads((folder / "MANIFEST.json").read_text(encoding="utf-8"))["items"]:
        unit = Unit(entry["key"], *_label(entry["key"]))
        for source, target in backup.entry_plan(entry, home, folder):
            if not source.is_file() or not _allowed(target, home):
                continue
            wanted = _comparable(unit.key, source.read_text(encoding="utf-8"))
            here = backup._text(target) if target.exists() else None
            if here is not None:  # 用備份裡的寫法比：Windows 的路徑有好幾種寫法，只差斜線不算改過
                here = backup._hide_home(here, home)
            if not target.exists() or (unit.key == "settings" and here is not None and _comparable("settings", here) == "{}"):
                if unit.key != "settings" or wanted != "{}":
                    unit.missing.append((source, target))  # 只有我們剛掛上的 hook，等於使用者還沒有設定
            elif here is None or _comparable(unit.key, here) != wanted:
                unit.different.append((source, target))
                unit.newer = unit.newer or target.stat().st_mtime > when
        if unit.missing or unit.different:
            found.append(unit)
    return found


def _allowed(target: Path, home: Path) -> bool:
    """只寫進家目錄裡，也不跟著連結寫到別的地方（例如助教阿蛇自己的 skill 是連結）。"""
    if ".." in target.parts or not target.is_relative_to(home):
        return False
    inside = [home.joinpath(*target.relative_to(home).parts[:count]) for count in range(1, len(target.relative_to(home).parts) + 1)]
    skills = home / ".claude" / "skills"
    return not any(backup._is_link(path) for path in inside if path.is_relative_to(skills) and path != skills)


def preview() -> dict:
    """會新增和會改到什麼。會連網路。"""
    try:
        with backup._backup_lock():  # 正在備份時不能同時對齊同一個工作區
            items = units()
    except TimeoutError as error:
        raise backup.BackupError("另一個備份正在執行，稍後再試。") from error
    return {
        "new": [_shown(unit) for unit in items if unit.missing],
        "changed": [_shown(unit) for unit in items if unit.different],
        **vault.preview(),
    }


def _shown(unit: Unit) -> dict:
    return {"key": unit.key, "name": unit.name, "group": unit.group, "newer": unit.newer, "files": [path.name for _, path in unit.different]}


def run(settings_too: bool, replace: list[str]) -> str:
    """真的拿回來。replace 是使用者勾選要換成備份的項目；做的時候重新比對一次，不靠先前列出的清單。"""
    home, notes, counts = backup._home(), [], {}
    old = state.state_dir() / "before-restore" / time.strftime("%Y%m%d-%H%M%S") / "home"
    try:
        with backup._backup_lock():
            if settings_too:
                settings_backup.restore_codebase(vault._settings())
            for unit in units():
                chosen = unit.missing + (unit.different if unit.key in replace else [])
                for source, target in chosen:
                    _put(unit.key, source, target, home, old)
                if chosen:
                    counts.setdefault(unit.group, []).append(unit.name)
    except TimeoutError as error:
        raise backup.BackupError("另一個備份正在執行，稍後再試。") from error
    if "設定" in counts:
        notes.append("、".join(counts["設定"]))
    notes += [f"{len(counts[group])} {word}" for group, word in (("skill", "個 skill"), ("記憶", "個專案的記憶")) if group in counts]
    result = vault.restore(settings_too=settings_too)
    if "設定" in counts and not settings_too:  # 換過 settings.json，跟人物對話的 hook 要照目前的開關補回去
        avatar.apply_chat(features.switched_on("avatar_chat"))
    return result + (f" Claude Code 的也拿回來了：{'，'.join(notes)}。" if notes else "")


def _put(key: str, source: Path, target: Path, home: Path, old: Path) -> None:
    text = backup._show_home(source.read_text(encoding="utf-8"), home)
    if key == "settings":
        settings = _without_ours(json.loads(text))
        if state.packaged() or _installed(target):
            install.merge_hooks(settings)
        text = json.dumps(settings, ensure_ascii=False, indent=2) + "\n"
    if target.exists():
        keep = old / target.relative_to(home)
        keep.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, keep)
    real = target.resolve()  # 有人把設定檔做成連結，指到自己管理的資料夾：換掉內容，不要換掉連結
    real.parent.mkdir(parents=True, exist_ok=True)
    state.write_atomic(real, text)
    real.chmod(0o755 if backup._executable(source) else 0o644)


def _installed(target: Path) -> bool:
    """這台現在有沒有掛我們的 hook：沒掛的不要因為還原就掛上。"""
    here = backup._text(target) if target.exists() else ""
    return any(spec["marker"] in (here or "") for spec in install.HOOKS.values())
