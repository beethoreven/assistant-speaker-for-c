"""一鍵安裝的 Python 部分（Mac 由 install.sh、Windows 由 install.ps1 呼叫）：建立全域 skill 連結、把 hook 合併進全域 settings.json。

可以重複執行：已經裝好的不會重複加（看指令裡有沒有 hook 檔名，不比對整條指令，
所以舊的指令寫法會原樣留著，不會變成兩條）。改 settings.json 前先備份成 settings.json.bak-時間。
repo 放在哪裡都可以：hook 指令寫的是 repo 這次實際的位置。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

from assistant_arthur import state

REPO = state.REPO

HOOKS = {
    "Stop": {"marker": "hooks/stop_hook.py", "timeout": 15, "matcher": None},
    "UserPromptSubmit": {"marker": "hooks/prompt_hook.py", "timeout": 10, "matcher": None},
    "PostToolUse": {"marker": "hooks/step_hook.py", "timeout": 10, "matcher": "mcp__ccd_turn__update_plan|TodoWrite"},
}


def _command(marker: str) -> str:
    # 正斜線：Windows 的 hook 由 Git Bash 執行，反斜線會被當成跳脫字元。結尾 || true：hook 絕不能以非 0 結束。
    python = state.venv_python().as_posix()
    return f'"{python}" "{(REPO / marker).as_posix()}" || true'


def merge_hooks(settings: dict) -> list[str]:
    """把缺的 hook 加進 settings（就地修改），回傳改了哪些事件。

    用 hook 檔名認出「這是我們的 hook」，所以不會重複加；檔名對但指令不是這次該有的
    （repo 搬了位置、換了電腦、舊版的 $HOME/Codebase 寫法），就把那一條換成新的，不另外加一條。"""
    added = []
    hooks = settings.setdefault("hooks", {})
    for event, spec in HOOKS.items():
        entries = hooks.setdefault(event, [])
        ours = [h for e in entries for h in e.get("hooks", []) if spec["marker"] in h.get("command", "")]
        if ours:
            wanted = _command(spec["marker"])
            stale = [h for h in ours if h.get("command") != wanted]
            for h in stale:
                h["command"] = wanted
            if stale:
                added.append(f"{event}（更新路徑）")
            continue
        entry: dict = {"hooks": [{"type": "command", "command": _command(spec["marker"]), "timeout": spec["timeout"]}]}
        if spec["matcher"]:
            entry = {"matcher": spec["matcher"], **entry}
        entries.append(entry)
        added.append(event)
    return added


def drop_hooks(settings: dict) -> bool:
    """把指向這份程式的 hook 從 settings 拿掉（就地修改），別人的、別份程式的不動。回傳有沒有變更。"""
    before = json.dumps(settings, sort_keys=True)
    hooks = settings.get("hooks", {})
    for event, spec in HOOKS.items():
        entries = []
        for entry in hooks.get(event, []):
            others = [h for h in entry.get("hooks", []) if (REPO / spec["marker"]).as_posix() not in h.get("command", "")]
            if others:
                entries.append({**entry, "hooks": others})
        if entries:
            hooks[event] = entries
        else:
            hooks.pop(event, None)
    return json.dumps(settings, sort_keys=True) != before


def change_settings(home: Path, change):
    """讀全域 settings.json、交給 change 就地修改；它回傳有變更才寫回，寫之前先備份原檔。"""
    path = home / ".claude" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    settings = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    changed = change(settings)
    if changed:
        if path.exists():
            shutil.copy2(path, path.with_name(f"settings.json.bak-{time.strftime('%Y%m%d%H%M%S')}"))
        path.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return changed


def install_settings(home: Path) -> str:
    added = change_settings(home, merge_hooks)
    if not added:
        return "hook 已經掛好，settings.json 沒有變更。"
    return f"已把 hook 加進 settings.json：{'、'.join(added)}（原檔已備份）。"


def in_use() -> bool:
    """這台現在用的就是這一份程式（app_setup.remember 記的）。另一份程式、測試都不能動使用者的 skill。"""
    try:
        return Path(json.loads((state.state_dir() / "installed.json").read_text(encoding="utf-8"))["program"]) == REPO
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        return False


def hooked(home: Path) -> bool:
    """settings.json 裡有沒有我們的 hook，不管指向哪一份程式。"""
    try:
        text = (home / ".claude" / "settings.json").read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    return any(spec["marker"] in text for spec in HOOKS.values())


def sync_skills() -> list[str]:
    """開關改了之後，把 skill 連結改成跟開關一致。"""
    return link_skills(Path.home()) if in_use() else []


def _is_ours(link: Path) -> bool:
    """連結指向助教阿蛇的 skills 資料夾，不管是哪一份。"""
    folder = Path(os.path.realpath(link)).parent
    return folder.name == "skills" and (folder.parent / "assistant_arthur").is_dir()


def link_skills(home: Path) -> list[str]:
    """把 skill 連結到 ~/.claude/skills。開關關著的不放，已經放著的拿掉。"""
    from assistant_arthur import features

    hidden = features.hidden_skills()
    target_dir = home / ".claude" / "skills"
    target_dir.mkdir(parents=True, exist_ok=True)
    messages = []
    # 改名或拿掉的 skill 會留下指向這個 repo、但已經失效的連結，先清掉
    for link in sorted(target_dir.iterdir()):
        if (link.is_symlink() or link.is_junction()) and not link.exists() and REPO / "skills" in Path(os.path.realpath(link)).parents:
            remove_link(link)
            messages.append(f"已移除失效的 skill 連結：{link.name}")
    for skill in sorted((REPO / "skills").iterdir()):
        if not (skill / "SKILL.md").exists():
            continue
        link = target_dir / skill.name
        if skill.name in hidden:
            if (link.is_symlink() or link.is_junction()) and _is_ours(link):
                remove_link(link)
                messages.append(f"已拿掉 skill：{skill.name}（開關關著）")
            continue
        if link.is_symlink() or link.is_junction():
            if link.resolve() == skill.resolve():
                continue
            remove_link(link)
        elif link.exists():
            messages.append(f"略過 {skill.name}：~/.claude/skills/{skill.name} 已經是一般資料夾，請確認後自行處理。")
            continue
        make_link(link, skill)
        messages.append(f"已連結 skill：{skill.name}")
    return messages


def unlink_skills(home: Path) -> list[str]:
    """拿掉指向這份程式的 skill 連結，回傳名稱。"""
    folder = home / ".claude" / "skills"
    ours = [link for link in sorted(folder.iterdir()) if (link.is_symlink() or link.is_junction())
            and (REPO / "skills").resolve() in Path(os.path.realpath(link)).parents] if folder.is_dir() else []
    for link in ours:
        remove_link(link)
    return [link.name for link in ours]


def make_link(link: Path, target: Path) -> None:
    """Mac 用符號連結；Windows 建符號連結要開發人員模式或系統管理員，所以用目錄連結（junction），一般權限就能建。"""
    if state.IS_WINDOWS:
        import _winapi

        _winapi.CreateJunction(str(target.resolve()), str(link))
    else:
        link.symlink_to(target)


def remove_link(link: Path) -> None:
    """只拿掉連結本身，不動它指向的內容。junction 在 Windows 要用 rmdir 拿掉。"""
    if link.is_junction():
        os.rmdir(link)
    else:
        link.unlink()


def main() -> int:
    home = Path(os.environ.get("ASSISTANT_ARTHUR_HOME") or Path.home())
    if not state.venv_python().exists():
        print(f"找不到 {state.venv_python()}：請先在 repo 資料夾執行 uv sync（安裝程式會做）。")
        return 1
    real = not os.environ.get("ASSISTANT_ARTHUR_HOME")
    from assistant_arthur import app_setup, features

    if real:
        if app_setup.first_time():
            features.start_fresh()
        app_setup.carry_over()
    for line in link_skills(home):
        print(line)
    print(install_settings(home))
    if real:
        app_setup.remember()
    return 0


if __name__ == "__main__":
    sys.exit(main())
