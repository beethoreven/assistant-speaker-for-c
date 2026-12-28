"""一鍵安裝的 Python 部分（Mac 由 install.sh、Windows 由 install.ps1 呼叫）：建立全域 skill 連結、把 hook 合併進全域 settings.json。

可以重複執行：已經裝好的不會重複加，位置或寫法變了就換成新的。改 settings.json 之前，原本的先另存一份在旁邊（KEPT）。
repo 放在哪裡都可以：hook 指令寫的是 repo 這次實際的位置。
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

from assistant_speaker_for_c import credential_guard, state

REPO = state.REPO

HOOKS = {
    "Stop": {"marker": "hook-scripts/stop_hook.py", "timeout": 15, "matcher": None},
    "UserPromptSubmit": {"marker": "hook-scripts/prompt_hook.py", "timeout": 10, "matcher": None},
    "PostToolUse": {"marker": "hook-scripts/step_hook.py", "timeout": 10, "matcher": "mcp__ccd_turn__update_plan|TodoWrite|TaskCreate|TaskUpdate"},
}
OLD_MATCHER = "mcp__ccd_turn__update_plan|TodoWrite"  # 以前裝的，更新時換成現在的
KEPT = "bak-assistant-speaker-for-c"  # settings.json 改之前的樣子，檔名在後面加上這個和時間
BACKUPS = 5  # 最多留幾份
PATIENCE = 1  # 秒；settings.json 看不懂時，可能是別的程式剛好寫到一半，等一下再看


# ---- hook 的指令：平常給 bash 執行，Windows 沒有 Git Bash 時 Claude Code 改用 PowerShell，寫法不同 ----

_UTF8 = "[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false; "


def _git_bash() -> bool:
    """有沒有 Git Bash：Claude Code 的環境變數指定的、預設位置的，或 PATH 上的 git 附的。"""
    chosen, git = Path(os.environ.get("CLAUDE_CODE_GIT_BASH_PATH") or "."), shutil.which("git")
    folders = [Path(os.environ.get("ProgramFiles") or "C:/Program Files") / "Git", *(Path(git).parents[:3] if git else [])]
    # 指到別的程式（例如 git-bash.exe）的話，Claude Code 不會用它
    return (chosen.name.lower() in ("bash.exe", "sh.exe", "bash", "sh") and chosen.is_file()) or any((folder / "bin" / "bash.exe").is_file() for folder in folders)


def hook_shell() -> dict:
    """hook 設定裡跟指令一起寫的 shell。用 PowerShell 時一定要寫明，不然之後裝了 Git Bash 就會拿給 bash 執行。"""
    return {"shell": "powershell"} if state.IS_WINDOWS and not _git_bash() else {}


def hook_command(program: Path, *arguments: Path | str) -> str:
    """hook 設定裡的指令，跟 hook_shell() 一起寫進去。路徑會加引號，選項照寫。

    結束代碼一定要是 0：找不到程式或腳本時也不能變成 2，那會讓 Claude 停不下來、使用者的話送不出去。"""
    parts = [program, *arguments]
    if not hook_shell():
        # 正斜線：Windows 的 hook 由 Git Bash 執行，反斜線會被當成跳脫字元
        return " ".join(f'"{part.as_posix()}"' if isinstance(part, Path) else part for part in parts) + " || true"
    words = " ".join("'" + part.as_posix().replace("'", "''") + "'" if isinstance(part, Path) else part for part in parts)
    # 用「.」執行，不用「&」：萬一還是拿給 bash 執行，& 是語法錯誤，結束代碼就是 2。
    # 接到 Out-Default：PowerShell 不等沒有主控台的程式（例如 App），接了才會等它做完；接了會轉碼，所以先設成 UTF-8
    return f"{_UTF8}. {words} | Out-Default; exit 0"


def _command(marker: str) -> str:
    return hook_command(state.venv_python(), REPO / marker)


def is_ours(command, marker: str) -> bool:
    """這條指令是不是我們裝的，不管指向哪一份程式：整條要跟 hook_command 寫的一樣（舊版寫 $HOME 的也是），而且 Python 和 hook 在同一個資料夾。
    不能只看檔名，使用者自己的 hook 也可能叫 hook-scripts/stop_hook.py。"""
    pattern = (rf"""(?:{re.escape(_UTF8)}\. )?(["'])(.+)/\.venv/(?:bin/python|Scripts/python\.exe)\1 \1\2/{re.escape(marker)}\1"""
               r" (?:\|\| true|\| Out-Default; exit 0)")
    return isinstance(command, str) and re.fullmatch(pattern, command) is not None


def _points_here(command, marker: str) -> bool:
    return (REPO / marker).as_posix() in str(command).replace("''", "'")


# ---- 使用者的 settings.json：看不懂的不能改 ----

def hook_events(settings: dict) -> dict:
    """settings 裡每個事件的 hook，可以就地修改。沒寫、是 null 的當成空的；不是該有的樣子就拋 ValueError。"""
    if settings.get("hooks") is None:
        settings["hooks"] = {}
    hooks = settings["hooks"]
    if not isinstance(hooks, dict):
        raise ValueError("裡面的「hooks」不是 { }")
    for event, entries in hooks.items():
        if entries is None:
            hooks[event] = []
        elif not isinstance(entries, list):
            raise ValueError(f"「hooks」裡的「{event}」不是 [ ]")
    return hooks


# ---- 金鑰檔防護的 hook：不在 HOOKS 裡，打開那個功能才掛上，掛著就是開著 ----

DISABLED = "Claude Code 的設定檔寫了 disableAllHooks，所有 hook 都不會執行，防護也不會。拿掉那一行，再打開一次。"


def _is_guard(command) -> bool:
    return is_ours(command, credential_guard.MARKER) or _points_here(command, credential_guard.MARKER)


def guard_hook(settings: dict, on: bool) -> bool:
    """在 settings（就地修改）掛上或拿掉，回傳有沒有變更。已經掛著的換成這一份程式的位置。"""
    hooks = hook_events(settings)
    before = json.dumps(settings, sort_keys=True)
    entries = strip_hooks(hooks.get("PreToolUse", []), _is_guard)
    if on:
        entries.append({"matcher": ".*", "hooks": [{"type": "command", "command": _command(credential_guard.MARKER), **hook_shell(), "timeout": 15}]})
    if entries:
        hooks["PreToolUse"] = entries
    else:
        hooks.pop("PreToolUse", None)
    return json.dumps(settings, sort_keys=True) != before


def guarded(settings: dict) -> bool:
    """掛著，而且沒有把所有 hook 都停用。"""
    return not settings.get("disableAllHooks") and any(
        _is_guard(hook.get("command")) for entry in hook_events(settings).get("PreToolUse", []) for hook in _hooks_in(entry))


def guard_state(home: Path) -> tuple[bool, str]:
    """（防護有沒有開著, 現在不能打開的原因）。設定檔看不懂時 Claude Code 也讀不了，等於沒有開著。"""
    try:
        settings = _parse(state.read_text(home / ".claude" / "settings.json").encode("utf-8"))
        return guarded(settings), DISABLED if settings.get("disableAllHooks") else ""
    except (OSError, ValueError):
        return False, ""


def keep_guard(settings: dict, home: Path) -> dict:
    """要拿去換掉這台設定檔的內容（就地修改）：這台的防護開著，換完也要開著。"""
    if guard_state(home)[0]:
        guard_hook(settings, True)
        settings.pop("disableAllHooks", None)
    return settings


def _hooks_in(entry) -> list[dict]:
    hooks = entry.get("hooks") if isinstance(entry, dict) else None
    return [hook for hook in hooks if isinstance(hook, dict)] if isinstance(hooks, list) else []


def strip_hooks(entries: list, ours) -> list:
    """一個事件的 hook，拿掉 ours(指令) 說是的，其他的原封不動（包括看不懂的）。"""
    left = []
    for entry in entries:
        gone = [hook for hook in _hooks_in(entry) if ours(str(hook.get("command", "")))]
        if not gone:
            left.append(entry)
        elif others := [hook for hook in entry["hooks"] if hook not in gone]:
            left.append({**entry, "hooks": others})
    return left


def merge_hooks(settings: dict) -> list[str]:
    """把缺的 hook 加進 settings（就地修改），回傳改了哪些事件。

    已經有我們的 hook 就不重複加；不是這次該有的樣子（repo 搬了位置、換了電腦、舊版的寫法）就換成新的。
    使用者自己改寫過、但還是執行這一份程式的（例如前面加了環境變數），照他的留著。"""
    added = []
    hooks = hook_events(settings)
    for event, spec in HOOKS.items():
        entries = hooks.setdefault(event, [])
        wanted = {"command": _command(spec["marker"]), **hook_shell()}
        found = [(entry, hook) for entry in entries for hook in _hooks_in(entry)]
        ours = [(entry, hook) for entry, hook in found if is_ours(hook.get("command"), spec["marker"])]
        if not ours and not any(_points_here(hook.get("command"), spec["marker"]) for _, hook in found):
            matcher = {"matcher": spec["matcher"]} if spec["matcher"] else {}
            entries.append({**matcher, "hooks": [{"type": "command", **wanted, "timeout": spec["timeout"]}]})
            added.append(event)
        stale = [hook for _, hook in ours if {key: hook[key] for key in ("command", "shell") if key in hook} != wanted]
        for hook in stale:
            hook.pop("shell", None)
            hook.update(wanted)
        if stale:
            added.append(f"{event}（更新路徑）")
        outdated = [(entry, hook) for entry, hook in ours if spec["matcher"] and entry.get("matcher") == OLD_MATCHER]
        for entry, hook in outdated:
            if len(entry["hooks"]) == 1:
                entry["matcher"] = spec["matcher"]
            else:  # 使用者把自己的 hook 加在同一筆：他的比對條件不能跟著變
                entry["hooks"].remove(hook)
                entries.append({"matcher": spec["matcher"], "hooks": [hook]})
        if outdated:
            added.append(f"{event}（更新比對條件）")
    guards = [hook for entry in hooks.get("PreToolUse", []) for hook in _hooks_in(entry) if is_ours(hook.get("command"), credential_guard.MARKER)]
    if any(hook["command"] != _command(credential_guard.MARKER) or hook.get("shell") != hook_shell().get("shell") for hook in guards):
        guard_hook(settings, True)
        added.append("PreToolUse（更新路徑）")
    return added


def drop_hooks(settings: dict) -> bool:
    """把指向這份程式的 hook 從 settings 拿掉（就地修改），別人的、別份程式的不動。回傳有沒有變更。"""
    hooks = hook_events(settings)
    before = json.dumps(settings, sort_keys=True)
    for event, spec in HOOKS.items():
        if hooks.get(event):
            hooks[event] = strip_hooks(hooks[event], lambda command: _points_here(command, spec["marker"]))
            if not hooks[event]:
                del hooks[event]
    if any(_points_here(hook.get("command"), credential_guard.MARKER) for entry in hooks.get("PreToolUse", []) for hook in _hooks_in(entry)):
        guard_hook(settings, False)
    return json.dumps(settings, sort_keys=True) != before


def _once(pairs: list[tuple]) -> dict:
    """同一個名稱寫了兩次時，讀進來只剩後面那個，寫回去前面的就不見了。"""
    names = [name for name, _ in pairs]
    if again := next((name for name in names if names.count(name) > 1), None):
        raise ValueError(f"裡面有兩個「{again}」")
    return dict(pairs)


def _parse(content: bytes) -> dict:
    """看不懂就拋 ValueError，說明哪裡不對。開頭可以有 BOM，Windows 的編輯器存檔時常常會加。"""
    try:
        settings = json.loads(content.decode("utf-8-sig"))
    except json.JSONDecodeError as error:
        raise ValueError(f"第 {error.lineno} 行附近不是正確的 JSON") from None
    except UnicodeDecodeError:
        raise ValueError("不是 UTF-8 編碼") from None
    if not isinstance(settings, dict):
        raise ValueError("最外層不是 { }")
    return settings


def _content(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _replace(path: Path, before: bytes | None, settings: dict) -> None:
    """換成新的內容，原本的先另存一份。讀了之後又被別的程式改過就不換，拋 ValueError。"""
    real = path.resolve()  # 有人把設定檔做成連結，指到自己管理的資料夾：換掉內容，不要換掉連結
    if before is not None:
        if not os.access(real, os.W_OK):
            raise PermissionError  # 使用者設成唯讀的。Mac 上換檔案不管這個，要自己看
        json.loads(before.decode("utf-8-sig"), object_pairs_hook=_once)  # 要寫回去才檢查：不用改的時候，有兩個也沒關係
    try:
        content = (json.dumps(settings, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")
    except ValueError:  # 只有半個的字、太大的數字
        raise ValueError("裡面有沒辦法照原樣寫回去的內容") from None

    def unchanged() -> None:  # 檔案正被占用時要等一下才換得掉，那時候別的程式可能寫了新的，所以每次要換之前都看
        if _content(path) != before:
            raise ValueError("一直有別的程式在改")

    kept, written = path.with_name(f"{path.name}.{KEPT}-{datetime.now():%Y%m%d%H%M%S-%f}"), False
    try:
        if before is not None:
            shutil.copy2(path, kept)
        state.write_atomic(real, content, check=unchanged)
        written = True
    finally:
        if not written:
            kept.unlink(missing_ok=True)
    if before is not None:
        shutil.copymode(kept, real)  # 換上去的是新的檔案，權限要照原本的
    # 只清這裡留的：使用者自己留的、從備份還原時留的，檔名都不是這個樣子
    for old in sorted(item for item in path.parent.iterdir() if re.fullmatch(rf"{re.escape(path.name)}\.{KEPT}-\d{{14}}-\d{{6}}", item.name))[:-BACKUPS]:
        with contextlib.suppress(OSError):
            old.unlink()


def change_settings(home: Path, change):
    """讀全域 settings.json、交給 change 就地修改；它回傳有變更才寫回，寫之前先備份原檔。

    Claude Code 和使用者也會改這個檔案：看不懂、換不掉就拋 ValueError、完全不動它；改到一半有別的程式寫過，就讀新的重做一次。"""
    path = home / ".claude" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + PATIENCE
    while True:
        try:
            before = _content(path)
            settings = {} if before is None else _parse(before)
            hook_events(settings)
            changed = change(settings)
            if changed:
                _replace(path, before, settings)
            return changed
        except (PermissionError, ValueError) as error:
            if time.monotonic() < deadline:
                time.sleep(0.1)
                continue
            why = "不能讀寫，或正被別的程式使用" if isinstance(error, PermissionError) else error
            raise ValueError(f"Claude Code 的設定檔{why}，所以沒有改它。請檢查 {path}，沒問題之後再試一次。") from None


def install_settings(home: Path) -> str:
    added = change_settings(home, merge_hooks)
    if not added:
        return "hook 已經掛好，settings.json 沒有變更。"
    return f"已把 hook 加進 settings.json：{'、'.join(added)}（原檔已備份）。"


def in_use() -> bool:
    """這台現在用的就是這一份程式（app_setup.remember 記的）。另一份程式、測試都不能動使用者的 skill。"""
    try:
        return Path(json.loads(state.read_text(state.state_dir() / "installed.json"))["program"]) == REPO
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        return False


def hooked(home: Path) -> bool:
    """settings.json 裡有沒有我們的 hook，不管指向哪一份程式。看不懂就當作沒有。"""
    try:
        hooks = hook_events(_parse(state.read_text(home / ".claude" / "settings.json").encode("utf-8")))
    except (FileNotFoundError, ValueError):
        return False
    return any(is_ours(hook.get("command"), spec["marker"]) for event, spec in HOOKS.items()
               for entry in hooks.get(event, []) for hook in _hooks_in(entry))


def sync_skills() -> list[str]:
    """開關改了之後，把 skill 連結改成跟開關一致。"""
    return link_skills(Path.home()) if in_use() else []


def _is_ours(link: Path) -> bool:
    """連結指向語音助教的 skills 資料夾，不管是哪一份。"""
    folder = Path(os.path.realpath(link)).parent
    return folder.name == "skills" and (folder.parent / "assistant_speaker_for_c").is_dir()


def link_skills(home: Path) -> list[str]:
    """把 skill 連結到 ~/.claude/skills。開關關著的不放，已經放著的拿掉。"""
    from assistant_speaker_for_c import features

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
            if link.exists() and not _is_ours(link):
                messages.append(f"略過 {skill.name}：~/.claude/skills/{skill.name} 是別的程式放的（{os.path.realpath(link)}），沒有換掉。")
                continue
            remove_link(link)
        elif link.exists() and skill.name == credential_guard.SKILL:  # 以前自己裝的那一份管的是另一支 hook，留著會按了沒有作用
            kept = home / ".claude" / "skills-backup" / f"{skill.name}-{datetime.now():%Y%m%d%H%M%S}"
            kept.parent.mkdir(parents=True, exist_ok=True)
            link.rename(kept)
            messages.append(f"原本的 {skill.name} 移到 {kept}。")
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
    home = Path(os.environ.get("ASSISTANT_SPEAKER_FOR_C_HOME") or Path.home())
    if not state.venv_python().exists():
        print(f"找不到 {state.venv_python()}：請先在 repo 資料夾執行 uv sync（安裝程式會做）。")
        return 1
    real = not os.environ.get("ASSISTANT_SPEAKER_FOR_C_HOME")
    from assistant_speaker_for_c import app_setup

    if real:
        app_setup.begin()
        app_setup.carry_over()
    for line in link_skills(home):
        print(line)
    try:
        print(install_settings(home))
    except ValueError as error:  # settings.json 看不懂：說明寫在裡面了
        print(error)
        return 1
    if real:
        app_setup.remember()
    return 0


if __name__ == "__main__":
    sys.exit(main())
