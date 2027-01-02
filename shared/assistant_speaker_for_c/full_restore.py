"""從備份一次拿回全部：Claude Code 的全域設定、自己寫的 skill、記憶、專案備份，加上人物和語音助教的設定。

先用 preview() 列出會新增、會改到什麼給使用者看，再由 run() 做。
- 這台沒有的檔案直接補上。這台有、內容不同的預設不動，使用者勾了才換，原本的留在狀態資料夾的 before-restore/。
- settings.json 裡語音助教自己的 hook 記著備份那時程式的位置，一律換成現在這一份的。
- 備份裡沒有內容、要使用者自己重做的（金鑰、MCP 連線、外掛等），列出這台還缺的，見 redo.py。
- 只還原同一種系統的備份：另一種系統的路徑和 hook 寫法不同，放回來會壞。這台自己的優先，這台還沒備份過就用最近更新的。
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from assistant_speaker_for_c import avatar, backup, credential_guard, features, github, install, project_files, project_restore, settings_backup, state
from assistant_speaker_for_c.modeling import vault

LABELS = {"claude-md": "全域 CLAUDE.md", "settings": "Claude Code 的全域設定", "hooks": "全域 hook", "scheduled-tasks": "排程任務",
          "gitignore-global": "全域 gitignore", "gitconfig": "git 設定"}
# 看不見的字元，跟桌面 App 權限詢問的規則一樣（chat.rs 的 reveal、Chat.cs 的 Reveal，要一起改）。
# 多了單獨的半個字（D800–DFFF）：那種字送不到畫面上，整份清單都會讀不到
_UNSEEN = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\xad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u2028-\u202e\u2060-\u206f\u3164"
                     r"\ud800-\udfff\ufe00-\ufe0d\ufeff\uffa0\ufff0-\ufffb\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff]"
                     r"|(?<![\u203c-\u303d\U0001f000-\U0001faff])[\ufe0e\ufe0f](?!\u20e3)")

# 這些能決定之後執行什麼、連到哪裡，還原前要列出完整的差異。跟 backupctl restore 列的一樣
DIFFED = ("settings", "gitconfig", "hooks")
DIFF_LINES = 2000
# 換掉了也不會執行東西、不影響連線和權限的設定。不在裡面的一律先給使用者看：Claude Code 和 git 以後多出來的欄位，才不會漏掉
HARMLESS = {"$schema", "alwaysThinkingEnabled", "attribution", "autoUpdatesChannel", "cleanupPeriodDays", "companyAnnouncements", "effortLevel", "includeCoAuthoredBy",
            "includeGitInstructions", "language", "model", "outputStyle", "plansDirectory", "prefersReducedMotion", "respectGitignore", "showTurnDuration",
            "spinnerTipsEnabled", "spinnerTipsOverride", "spinnerVerbs", "terminalProgressBarEnabled", "theme"}
GIT_HARMLESS = {"branch.autosetuprebase", "branch.sort", "color.ui", "commit.gpgsign", "core.autocrlf", "core.excludesfile", "core.ignorecase", "core.longpaths",
                "core.precomposeunicode", "core.quotepath", "core.safecrlf", "diff.algorithm", "diff.colormoved", "fetch.prune", "init.defaultbranch", "merge.conflictstyle",
                "pull.ff", "pull.rebase", "push.autosetupremote", "push.default", "push.followtags", "rebase.autostash", "rerere.enabled", "tag.gpgsign", "tag.sort",
                "user.email", "user.name", "user.signingkey"}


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
    later: set[Path] = field(default_factory=set)  # 列出來給使用者看，但由整個資料夾的備份放


def _label(key: str) -> tuple[str, str]:
    kind, _, name = key.partition(":")
    if kind == "skill":
        return name, "skill"
    if kind == "memory":
        return name, "記憶"
    if kind == "project":
        return name, "專案"
    return LABELS.get(key, key), "設定"


def _without_ours(settings: dict) -> dict:
    """拿掉語音助教自己的 hook，剩下的才是使用者的設定。"""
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
    return install.is_ours(command, credential_guard.MARKER) or bool(spec and install.is_ours(command, spec["marker"])) or (event == avatar.ASK_HOOK and "assistant-speaker-for-c-desktop" in command)


def _own(text: str) -> dict | None:
    """settings.json 裡使用者自己的設定；看不懂就是 None。開頭可以有 BOM，Windows 的編輯器存檔時常常會加。"""
    try:
        return _without_ours(json.loads(text.removeprefix("\ufeff")))
    except (ValueError, AttributeError):
        return None


def _guarded(wanted: str) -> bool:
    """備份的那一台，金鑰檔防護是不是開著。"""
    folder, _ = _source(wanted)
    path = folder / "claude" / "settings.json" if folder else None
    try:
        return bool(path) and install.guarded(install._parse(path.read_bytes()))
    except (OSError, ValueError):
        return False


def _comparable(key: str, text: str) -> str:
    if key == "settings":
        own = _own(text)
        return text if own is None else json.dumps(own, sort_keys=True)
    if key == "gitconfig":  # 備份時拿掉了註解
        return "\n".join(line.rstrip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith(("#", ";")))
    return text.replace("\r\n", "\n")


def _source(wanted: str) -> tuple[Path | None, float]:
    """要還原的全域備份在哪裡、什麼時候備份的。沒有備份過就是 None。"""
    root = backup.workspace()
    name = github.source(root, backup.BACKUP_ROOT, wanted)
    folder = backup._long(root / backup.BACKUP_ROOT / name)
    if not (folder / "MANIFEST.json").is_file():
        return None, 0.0
    return folder, github.saved_at(root, backup.BACKUP_ROOT, name)


def _computers() -> list[dict]:
    """可以從哪幾台的備份拿回來，這台的排第一，其他的先列設定都齊的，再照新舊。

    這台的一定要列在一起：新電腦還沒拿回來就先備份過的話，這台已經有自己的一份，使用者要的卻是另一台的。
    Claude Code 的和語音助教的設定少了一種，要說出來，不然拿回來會少東西卻看不出來。"""
    tree, found = vault.folder(), {}
    for area, what in ((backup.BACKUP_ROOT, " Claude Code 的"), ("settings", "語音助教的設定"), (backup.PROJECT_ROOT, "專案")):
        for key, slot in github.computers(tree, area).items():
            one = found.setdefault(key, {"key": key, "slot": slot, "time": 0, "has": []})
            one["has"].append(what)
            one["time"] = max(one["time"], github.saved_at(tree, area, slot))
    for one in found.values():
        one["only"] = "" if len(set(one["has"]) - {"專案"}) == 2 else f"，只有{'和'.join(one['has'])}"
    mine = github.machine()["id"]
    return [{"key": one["key"], "name": f"{'這台' if one['key'] == mine else '另一台'}（{one['slot']}，{time.strftime('%Y-%m-%d %H:%M', time.localtime(one['time']))} 備份{one['only']}）"}
            for one in sorted(found.values(), key=lambda one: (one["key"] != mine, one["only"] != "", -one["time"]))]


def units(wanted: str = "") -> tuple[list[Unit], list[str]]:
    """要放回來的，以及不能放的和原因。wanted：從哪一台的備份，見 github.source()。"""
    computer = wanted
    folder, when = _source(wanted)
    home = backup._home()
    found, refused = [], []
    for entry in json.loads((folder / "MANIFEST.json").read_text(encoding="utf-8"))["items"] if folder else ():  # 也可能只備份過專案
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
    return found + _project_units(computer, home, when), refused


def _projects(wanted: str) -> list[project_restore.Saved]:
    return [one for one in project_restore.saved(backup.output_root(), wanted) if one.ready]


def _project_units(wanted: str, home: Path, when: float) -> list[Unit]:
    """專案自己的 CLAUDE.md、skill 和 hook。還沒下載的專案不列在這裡，在要自己重做的清單裡。"""
    found = []
    for one in _projects(wanted):
        unit = Unit(f"project:{one.name}", *_label(f"project:{one.name}"), one.project)
        for source, target in one.plan():
            if not target.exists():
                unit.missing.append((source, target))
                if one.later(source, target):
                    unit.later.add(target)
            elif backup._hide_home(backup._text(target) or "", home).replace("\r\n", "\n") != source.read_text(encoding="utf-8"):
                unit.different.append((source, target))
                unit.newer = unit.newer or target.stat().st_mtime > when
        if unit.missing or unit.different:
            found.append(unit)
    return found


def _whole(wanted: str) -> list[dict]:
    """沒有用 git 的專案，這台沒有的檔案。"""
    return [{"key": f"files:{one.name}", "name": f"{one.name}（{one.about(files)}）", "group": "專案檔案", "newer": False, "files": [],
             "place": _short(one.project), "runs": [_seen(line) for line in one.unseen(files)], "diff": []}
            for one in _projects(wanted) if (files := one.absent())]


def preview(wanted: str = "") -> dict:
    """會新增和會改到什麼。會連網路。wanted：從哪一台的備份，見 github.source()。"""
    try:
        with backup._backup_lock():  # 正在備份時不能同時對齊同一個工作區
            items, _ = units(wanted)
            new, changed = [_shown(unit) for unit in items if unit.missing], [_shown(unit) for unit in items if unit.different]
            source, _ = _source(wanted)
            new += _whole(wanted)
            redo = [{**group, "items": [_seen(one) for one in group["items"]]} for group in project_restore.still_missing(source)] if source else []
    except TimeoutError as error:
        raise backup.BackupError("另一個備份正在執行，稍後再試。") from error
    found = {"new": new, "changed": changed, "place": _short(state.state_dir()), "settings_problem": _settings_problem(), "redo": redo, **vault.preview(wanted)}  # place：人物和語音助教的設定放在這裡
    computers = _computers()  # 上面兩個都對齊過 GitHub 了才看
    if not wanted and len(computers) > 1:  # 每一種備份各自挑的話，清單裡可能混著兩台的
        return preview(computers[0]["key"])
    return {**found, "computers": computers, "from": wanted or (computers[0]["key"] if computers else "")}


def _settings_problem() -> str:
    """這台的 settings.json 改不了的原因，寫給使用者看；沒問題就是空字串。規則跟 install.change_settings 一樣，只看不改。"""
    path = backup._home() / ".claude" / "settings.json"
    try:
        content = install._content(path)
        if content is None:
            return ""
        install.hook_events(install._parse(content))
        json.loads(content.decode("utf-8-sig"), object_pairs_hook=install._once)
    except PermissionError:
        why = "讀不到，或正被別的程式使用"
    except ValueError as error:
        why = _seen(str(error))
    else:
        if os.access(path.resolve(), os.W_OK):
            return ""
        why = "是唯讀的"
    return f"這台的 {_short(path)} {why}。拿回來之後，Claude Code 的設定和「跟人物對話」可能不會生效，最好先改好這個檔案。"


def _shown(unit: Unit) -> dict:
    files = unit.missing + unit.different
    return {"key": unit.key, "name": unit.name, "group": unit.group, "newer": unit.newer, "files": [path.name for _, path in unit.different],
            "place": _short(unit.place), "runs": _unit_runs(unit), "diff": _diff(unit) if unit.key in DIFFED or unit.group == "專案" else []}


def _unit_runs(unit: Unit) -> list[str]:
    files = unit.missing + unit.different
    if unit.key == "gitconfig":
        return _git_runs(*files[0])
    if unit.group == "專案":
        files = [(source, target) for source, target in files if target.relative_to(unit.place).as_posix() in project_restore.RUNS]
    elif unit.key != "settings":
        return []
    return [line for source, target in files for line in _runs(source, target)]


def _decides(unit: Unit, target: Path) -> bool:
    """專案裡能決定之後執行什麼的：設定檔和 hook。"""
    rel = target.relative_to(unit.place).as_posix()
    return rel in project_restore.RUNS or rel.startswith(f"{backup.PROJECT_HOOKS}/")


def _seen(text: str) -> str:
    """看不見的字元換成看得見的記號：不然畫面上看起來一樣，實際的卻不同。"""
    return _UNSEEN.sub(lambda found: f"〔U+{ord(found[0]):04X}〕", text)


def _short(path: Path) -> str:
    home = backup._home()
    return _seen(f"~/{path.relative_to(home).as_posix()}" if path.is_relative_to(home) else str(path))


def _hooks(text: str) -> list[tuple[str, str, dict]]:
    """settings.json 裡會自動執行的東西：（什麼時候, 哪些工具, 內容）。語音助教自己的不算。"""
    events = (_own(text) or {}).get("hooks", {})
    return [(event, entry.get("matcher") or "", hook) for event, entries in events.items() for entry in entries for hook in install._hooks_in(entry)]


def _runs(source: Path, target: Path) -> list[str]:
    """放回來之後會自動執行、改變連線或放行權限，而這台沒有一模一樣的。不只是一行指令的 hook（網址、另外寫的參數），整份列出來。"""
    before, after = backup._hide_home(backup._text(target) or "", backup._home()), source.read_text(encoding="utf-8")
    here = _hooks(before)
    new = [one[2] for one in _hooks(after) if one not in here]
    lines = [hook["command"] if isinstance(hook.get("command"), str) and hook.keys() <= {"type", "command", "timeout"} else json.dumps(hook, ensure_ascii=False) for hook in new]
    known = _others(before)
    return _told(lines + [f"{name}：{value}" for name, value in _others(after) if (name, value) not in known])


def _others(text: str) -> list[tuple[str, str]]:
    """settings.json 裡 hook 以外、不能算無害的設定：（名稱, 內容）。一層裡面還有好幾項的分開列。"""
    found = []
    for name, value in (_own(text) or {}).items():
        if name != "hooks" and name not in HARMLESS:
            parts = [(f"{name}.{key}", one) for key, one in value.items()] if isinstance(value, dict) and value else [(name, value)]
            found += [(called, one if isinstance(one, str) else json.dumps(one, ensure_ascii=False)) for called, one in parts]
    return found


def _git_runs(source: Path, target: Path) -> list[str]:
    known = _git_others(backup._hide_home(backup._text(target) or "", backup._home()))
    return _told([one for one in _git_others(source.read_text(encoding="utf-8")) if one not in known])


def _git_others(text: str) -> list[str]:
    """git 設定裡不能算無害的。交給 git 讀，寫法才不會看漏；只是讀，不會執行裡面的東西。"""
    listed = state.run_hidden(["git", "config", "--file", "-", "--list", "--null"], input=text, capture_output=True, text=True).stdout
    pairs = [one.partition("\n") for one in listed.split("\0") if one]
    return [f"{name} = {value}" for name, _, value in pairs if name not in GIT_HARMLESS]


def _told(lines: list[str]) -> list[str]:
    hidden = "（這一項疑似含金鑰，不顯示）"
    return list(dict.fromkeys(hidden if backup.find_secret(line) else _seen(backup._show_home(line, backup._home())) for line in lines))


def _diff(unit: Unit) -> list[str]:
    """完整的差異，每個檔案前面一行是檔名。settings.json 排成同一種樣子再比，也不含語音助教自己的 hook。"""
    home, found = backup._home(), []
    for source, target in unit.missing + unit.different:
        if unit.group == "專案" and not _decides(unit, target):
            continue
        old, new = backup._hide_home(backup._text(target) or "", home), source.read_text(encoding="utf-8")
        if unit.key == "settings":
            old, new = (text if (own := _own(text)) is None else json.dumps(own, ensure_ascii=False, indent=2, sort_keys=True) if own else "" for text in (old, new))
        found += [f"【{target.name}】", *backup.diff_lines(old, new)[2:]]  # 最前面兩行是「這台現在的」「備份裡的」，每個檔案都一樣
    lines = [_seen(backup._show_home(line, home)) for line in found]
    return lines if len(lines) <= DIFF_LINES else [*lines[:DIFF_LINES], f"…還有 {len(lines) - DIFF_LINES} 行沒有列出來"]


def run(settings_too: bool, replace: list[str], wanted: str = "") -> str:
    """真的拿回來。replace 是使用者勾選要換成備份的項目；做的時候重新比對一次，不靠先前列出的清單。
    wanted：從哪一台的備份，見 github.source()。"""
    home, notes, counts = backup._home(), [], {}
    old = state.state_dir() / "before-restore" / time.strftime("%Y%m%d-%H%M%S") / "home"
    try:
        with backup._backup_lock():
            if settings_too:
                settings_backup.restore_codebase(vault.settings_source(wanted))
            found, refused = units(wanted)
            guarded = settings_too and _guarded(wanted)
            for unit in found:
                chosen = [pair for pair in unit.missing if pair[1] not in unit.later] + (unit.different if unit.key in replace else [])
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
    notes += [f"{len(counts[group])} {word}" for group, word in (("skill", "個 skill"), ("記憶", "個專案的記憶"), ("專案", "個專案的設定")) if group in counts]
    result = vault.restore(settings_too=settings_too, wanted=wanted)
    if "設定" in counts and not settings_too:  # 換過 settings.json，跟人物對話的 hook 要照目前的開關補回去
        avatar.apply_chat(features.switched_on("avatar_chat"))
    if guarded and not features.switched_on(credential_guard.KEY):  # 這個開關不在語音助教的設定檔裡，要自己拿回來
        try:
            features.set_enabled(credential_guard.KEY, True)
        except ValueError as error:
            result += f" 金鑰檔防護沒有打開：{error}"
    if notes:
        result += f" Claude Code 的也拿回來了：{'，'.join(notes)}。"
    source, _ = _source(wanted)
    files = _bring_files(wanted)
    if notes or files:  # 前面那一句只說人物和設定
        result = result.removeprefix("備份裡的這台都有了。")
    result = (result + files).lstrip()
    left = sum(len(group["items"]) for group in project_restore.still_missing(source)) if source else 0
    return result + (f" 備份裡有 {len(refused)} 個沒有放回來：{'、'.join(refused[:3])}。" if refused else "") + (
        f" 還有 {left} 項備份裡沒有內容、要自己重做，到「設定」頁按「看看有什麼可以拿回來…」看清單。" if left else "")


def _bring_files(wanted: str) -> str:
    """沒有用 git 的專案，整個資料夾。要下載很久，放在最後，也不拿備份的鎖。一個專案失敗，其他的照樣拿。"""
    said = ""
    for one in _projects(wanted):
        if not one.absent():
            continue
        try:
            count, refused = project_files.restore(one.project, one.slot)
            said += f" {one.name} 的檔案拿回來了（{count} 個）{f'，{len(refused)} 個沒辦法放' if refused else ''}。"
        except (github.GitHubError, OSError) as error:
            state.log_error("full_restore.files", error)
            said += f" {one.name} 的檔案沒有拿回來，再按一次「拿回來」會接著補：{error}"
    return said


def _put(key: str, source: Path, target: Path, home: Path, old: Path) -> None:
    text = backup._show_home(source.read_text(encoding="utf-8"), home)
    if key == "settings":
        settings = _own(text)
        if state.packaged() or install.hooked(home):  # 沒掛我們的 hook 的電腦，不要因為還原就掛上
            install.merge_hooks(settings)
        install.keep_guard(settings, home)
        text = json.dumps(settings, ensure_ascii=False, indent=2) + "\n"
    kept = target.relative_to(home) if target.is_relative_to(home) else Path(*target.parts[1:])  # 專案可能放在家目錄以外
    backup._put_back(target, text, backup._executable(source), old / kept)
