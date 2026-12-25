"""從備份一次拿回全部：Claude Code 的全域設定、自己寫的 skill、記憶，加上人物和助教阿蛇的設定。

先用 preview() 列出會新增、會改到什麼給使用者看，再由 run() 做。
- 這台沒有的檔案直接補上。這台有、內容不同的預設不動，使用者勾了才換，原本的留在狀態資料夾的 before-restore/。
- settings.json 裡助教阿蛇自己的 hook 記著備份那時程式的位置，一律換成現在這一份的。
- 只還原同一種系統的備份：另一種系統的路徑和 hook 寫法不同，放回來會壞。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from assistant_arthur import avatar, backup, features, install, settings_backup, state
from assistant_arthur.modeling import vault

LABELS = {"claude-md": "全域 CLAUDE.md", "settings": "Claude Code 的全域設定", "hooks": "全域 hook", "scheduled-tasks": "排程任務",
          "gitignore-global": "全域 gitignore", "gitconfig": "git 設定"}
# 看不見的字元，跟桌面 App 權限詢問的規則一樣（chat.rs 的 reveal、Chat.cs 的 Reveal，要一起改）。
# 多了單獨的半個字（D800–DFFF）：那種字送不到畫面上，整份清單都會讀不到
_UNSEEN = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\xad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u2028-\u202e\u2060-\u206f\u3164"
                     r"\ud800-\udfff\ufe00-\ufe0d\ufeff\uffa0\ufff0-\ufffb\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff]"
                     r"|(?<![\u203c-\u303d\U0001f000-\U0001faff])[\ufe0e\ufe0f](?!\u20e3)")


@dataclass
class Unit:
    """使用者看得懂的一項，例如一個 skill 或一個專案的記憶。"""

    key: str
    name: str
    group: str
    place: Path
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
    hooks = install.hook_events(settings)
    for event in list(hooks):
        hooks[event] = install.strip_hooks(hooks[event], lambda command: _ours(event, command))
        if not hooks[event]:
            del hooks[event]
    if not hooks:
        settings.pop("hooks", None)
    return settings


def _ours(event: str, command: str) -> bool:
    spec = install.HOOKS.get(event)
    return bool(spec and install.is_ours(command, spec["marker"])) or (event == avatar.ASK_HOOK and "assistant-arthur-desktop" in command)


def _own(text: str) -> dict | None:
    """settings.json 裡使用者自己的設定；看不懂就是 None。開頭可以有 BOM，Windows 的編輯器存檔時常常會加。"""
    try:
        return _without_ours(json.loads(text.removeprefix("\ufeff")))
    except (ValueError, AttributeError):
        return None


def _comparable(key: str, text: str) -> str:
    if key == "settings":
        own = _own(text)
        return text if own is None else json.dumps(own, sort_keys=True)
    if key == "gitconfig":  # 備份時拿掉了註解
        return "\n".join(line.rstrip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith(("#", ";")))
    return text.replace("\r\n", "\n")


def _source() -> tuple[Path | None, float]:
    """這種系統的全域備份在哪裡、什麼時候備份的。沒有備份過就是 None。"""
    root = backup.workspace()
    folder = backup._long(root / backup.BACKUP_DIR)
    if not (folder / "MANIFEST.json").is_file():
        return None, 0.0
    when = backup._git("log", "-1", "--format=%ct", "--", backup.BACKUP_DIR, cwd=root).stdout.strip()
    return folder, float(when or 0)


def units() -> tuple[list[Unit], list[str]]:
    """要放回來的，以及不能放的和原因。"""
    folder, when = _source()
    if folder is None:
        return [], []
    home = backup._home()
    found, refused = [], []
    for entry in json.loads((folder / "MANIFEST.json").read_text(encoding="utf-8"))["items"]:
        plan, wrong = backup.entry_plan(entry, home, folder)
        refused += wrong
        if not plan:
            continue
        unit = Unit(entry["key"], *_label(entry["key"]), backup._place_for(entry, home))
        for source, target in plan:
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
        if not (unit.missing or unit.different):
            continue
        if unit.key == "settings" and _own(plan[0][0].read_text(encoding="utf-8")) is None:
            refused.append(f"{unit.name}（內容看不懂）")  # 照放會做到一半出錯，後面的都拿不回來
            continue
        found.append(unit)
    return found, refused


def preview() -> dict:
    """會新增和會改到什麼。會連網路。"""
    try:
        with backup._backup_lock():  # 正在備份時不能同時對齊同一個工作區
            items, _ = units()
            new, changed = [_shown(unit) for unit in items if unit.missing], [_shown(unit) for unit in items if unit.different]
    except TimeoutError as error:
        raise backup.BackupError("另一個備份正在執行，稍後再試。") from error
    return {"new": new, "changed": changed, "place": _short(state.state_dir()), **vault.preview()}  # place：人物和助教阿蛇的設定放在這裡


def _shown(unit: Unit) -> dict:
    return {"key": unit.key, "name": unit.name, "group": unit.group, "newer": unit.newer, "files": [path.name for _, path in unit.different],
            "place": _short(unit.place), "runs": _runs(*(unit.missing + unit.different)[0]) if unit.key == "settings" else []}


def _seen(text: str) -> str:
    """看不見的字元換成看得見的記號：不然畫面上看起來一樣，實際的卻不同。"""
    return _UNSEEN.sub(lambda found: f"〔U+{ord(found[0]):04X}〕", text)


def _short(path: Path) -> str:
    home = backup._home()
    return _seen(f"~/{path.relative_to(home).as_posix()}" if path.is_relative_to(home) else str(path))


def _hooks(text: str) -> list[tuple[str, str, dict]]:
    """settings.json 裡會自動執行的東西：（什麼時候, 哪些工具, 內容）。助教阿蛇自己的不算。"""
    events = (_own(text) or {}).get("hooks", {})
    return [(event, entry.get("matcher") or "", hook) for event, entries in events.items() for entry in entries for hook in install._hooks_in(entry)]


def _runs(source: Path, target: Path) -> list[str]:
    """放回來之後會自動執行、這台沒有一模一樣的指令。不只是一行指令的（網址、另外寫的參數），整份列出來。"""
    home = backup._home()
    here = _hooks(backup._hide_home(backup._text(target) or "", home))
    new = [one[2] for one in _hooks(source.read_text(encoding="utf-8")) if one not in here]
    lines = [hook["command"] if isinstance(hook.get("command"), str) and hook.keys() <= {"type", "command", "timeout"} else json.dumps(hook, ensure_ascii=False) for hook in new]
    return list(dict.fromkeys(_seen(backup._show_home(line, home)) for line in lines))


def run(settings_too: bool, replace: list[str]) -> str:
    """真的拿回來。replace 是使用者勾選要換成備份的項目；做的時候重新比對一次，不靠先前列出的清單。"""
    home, notes, counts = backup._home(), [], {}
    old = state.state_dir() / "before-restore" / time.strftime("%Y%m%d-%H%M%S") / "home"
    try:
        with backup._backup_lock():
            if settings_too:
                settings_backup.restore_codebase(vault._settings())
            found, refused = units()
            for unit in found:
                chosen = unit.missing + (unit.different if unit.key in replace else [])
                done = 0
                for source, target in chosen:
                    try:
                        _put(unit.key, source, target, home, old)
                        done += 1
                    except PermissionError as error:  # 只少這一個，後面的照樣放
                        state.log_error("full_restore", error)
                        refused.append(f"{unit.name} 的 {_seen(target.name)}（{backup.UNWRITABLE}）")
                if done:
                    counts.setdefault(unit.group, []).append(unit.name)
    except TimeoutError as error:
        raise backup.BackupError("另一個備份正在執行，稍後再試。") from error
    if "設定" in counts:
        notes.append("、".join(counts["設定"]))
    notes += [f"{len(counts[group])} {word}" for group, word in (("skill", "個 skill"), ("記憶", "個專案的記憶")) if group in counts]
    result = vault.restore(settings_too=settings_too)
    if "設定" in counts and not settings_too:  # 換過 settings.json，跟人物對話的 hook 要照目前的開關補回去
        avatar.apply_chat(features.switched_on("avatar_chat"))
    if notes:
        result += f" Claude Code 的也拿回來了：{'，'.join(notes)}。"
    return result + (f" 備份裡有 {len(refused)} 個沒有放回來：{'、'.join(refused[:3])}。" if refused else "")


def _put(key: str, source: Path, target: Path, home: Path, old: Path) -> None:
    text = backup._show_home(source.read_text(encoding="utf-8"), home)
    if key == "settings":
        settings = _own(text)
        if state.packaged() or install.hooked(home):  # 沒掛我們的 hook 的電腦，不要因為還原就掛上
            install.merge_hooks(settings)
        text = json.dumps(settings, ensure_ascii=False, indent=2) + "\n"
    backup._put_back(target, text, backup._executable(source), old / target.relative_to(home))
