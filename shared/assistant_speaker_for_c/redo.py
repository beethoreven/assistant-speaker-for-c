"""換電腦之後要自己重做的：備份裡沒有內容、或拿回來也不能直接用的。

電腦壞了就查不到原本有什麼，所以每次全域備份時就記下來（global_backup/<平台>/REDO.json），還原時拿來跟這台比，列出還缺的。
只記名稱、放在哪裡、要怎麼重做，不記內容：
- ~/.claude.json 存著登入資料，只讀出 MCP 連線的名稱，網址、參數、標頭都不記。
- 金鑰檔和環境變數檔只看檔名，不打開。
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from assistant_speaker_for_c import state

FILE = "REDO.json"
# 種類 → （標題, 怎麼重做）。順序就是畫面上的順序
KINDS = {
    "project": ("還沒下載的專案", "用 git clone 下載到放專案的資料夾，再回來這裡拿一次，專案自己的 CLAUDE.md、skill 和 hook 才放得回去。"),
    "local": ("只有原本那台電腦才有的專案", "這些專案沒有推到 GitHub，也沒有備份過，拿不回來。"),
    "secret": ("要重新填的金鑰和環境變數檔", "備份不放金鑰。到原本申請的地方重新拿一份，放回一樣的位置。"),
    "key": ("語音助教的金鑰和清單", "金鑰在 App 的畫面上重新貼；清單檔自己重新建立。"),
    "mcp": ("要重新連的 MCP", "在 Claude 裡重新加入並登入。"),
    "plugin": ("要重新安裝的外掛", "在 Claude Code 用 /plugin 安裝。"),
    "skill": ("要重新安裝的外部 skill", "從括號裡的來源重新安裝。"),
    "setting": ("專案裡沒有備份的 Claude 設定", "需要的話自己重做。settings.local.json 是按過「一律允許」的紀錄，再按一次就有。"),
    "schedule": ("要重新設定時間的排程任務", "內容拿回來了，但時間存在 Claude 桌面版裡，到排程的頁面重新設定。"),
    "skipped": ("看起來有金鑰或本機資訊、沒有備份的檔案", "內容要自己重寫。"),
}
OURS = {"azure.env": "微軟語音的金鑰", "anthropic.env": "Claude API 的金鑰", "huggingface.env": "Hugging Face 的 token",
        "off-limits.txt": "不碰的資料夾清單", "secret-folders.txt": "放金鑰的資料夾清單"}
# 裡面不會有使用者自己放的金鑰檔，而且很大
NOT_INSIDE = {".git", "node_modules", "__pycache__", ".venv", "venv", "build", "dist", "target", "Pods", ".dart_tool", ".gradle", ".next", "worktrees", ".pytest_cache"}
DEEP = 6  # 金鑰檔最多往下找幾層
LONGEST = 30  # 秒，所有專案加起來找金鑰檔最多花多久，超過就只記到目前找到的


def _json(path: Path) -> dict:
    try:
        data = json.loads(state.read_text(path))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _names(value: object) -> list[str]:
    return [str(name) for name in value] if isinstance(value, dict) else []


def _mcp(home: Path) -> list[str]:
    """MCP 連線的名稱；只在某個專案用的，後面寫專案。"""
    data = _json(home / ".claude.json")
    found = _names(data.get("mcpServers"))
    for folder, one in (data.get("projects") or {}).items() if isinstance(data.get("projects"), dict) else ():
        if isinstance(one, dict) and not state.is_off_limits(folder):
            found += [f"{name}（{re.split(r'[/\\\\]', folder.rstrip('/\\\\'))[-1]}）" for name in _names(one.get("mcpServers"))]
    return sorted(set(found))


def _projects() -> list[Path]:
    """放專案的資料夾底下的每一個。列為不碰的連看都不看。"""
    try:
        return [path for path in sorted(state.codebase_dir().iterdir()) if not path.name.startswith(".") and not state.is_off_limits(path) and path.is_dir()]
    except OSError:
        return []


def _remote(project: Path) -> str:
    """下載的網址，裡面夾帶的帳號密碼拿掉。"""
    done = state.run_hidden(["git", "-C", str(project), "config", "--get", "remote.origin.url"], capture_output=True, text=True)
    return re.sub(r"(?<=://)[^/@]+@", "", done.stdout.strip())


def _secrets(project: Path, until: float) -> list[str]:
    from assistant_speaker_for_c.backup import _SECRET_FILE

    found = []
    for root, dirs, names in os.walk(project):
        if time.monotonic() > until:
            break
        here = Path(root)
        deep = len(here.relative_to(project).parts)
        dirs[:] = [name for name in dirs if name not in NOT_INSIDE and deep < DEEP and not (here / name / "pyvenv.cfg").is_file() and not state.is_off_limits(here / name)]
        if here.name == "ephemeral" and here.parent.name.lower() == "flutter":  # Flutter 每次建置自己產生的
            dirs.clear()
            continue
        found += [(here / name).relative_to(project).as_posix() for name in names if _SECRET_FILE.match(name)]
    return sorted(found)


def collect(home: Path, skipped: list[str], saved_projects: Path | None = None) -> list[dict]:
    """這台有、備份裡沒有內容的。每一項：kind、name（給人看的）、path（拿來看另一台有沒有；相對於家目錄或專案資料夾）。

    skipped：全域備份這次沒有放的。saved_projects：這台的專案備份在哪裡，用來分辨沒有 git 的專案備份過沒有。"""
    from assistant_speaker_for_c import backup, project_files

    found = []

    def add(kind: str, name: str, path: str = "") -> None:
        found.append({"kind": kind, "name": name, "path": path})

    until = time.monotonic() + LONGEST
    for project in _projects():
        name = project.name
        if project_files.wanted(project):
            if not (saved_projects and project_files.listing(saved_projects / name)):
                if any(project.iterdir()):
                    add("local", f"{name}（沒有用 git，也沒有備份過）", name)
        elif url := _remote(project):
            add("project", f"{name}：{url}", name)
        else:
            add("local", f"{name}（有用 git，但沒有推到別的地方）", name)
        for rel in _secrets(project, until):
            add("secret", f"{name}/{rel}", f"{name}/{rel}")
        for rel in backup.left_out(project):
            add("setting", f"{name}/{rel}", f"{name}/{rel}")
        if not project_files.wanted(project):
            for skill, source in backup.external_skills(project).items():
                add("skill", f"{name} 的 {skill}（{source}）", f"{name}/{backup.PROJECT_SKILLS}/{skill}")
    for file, what in OURS.items():
        if (state.config_dir() / file).is_file():
            add("key", f"{what}（{file}）", file)
    for name in _mcp(home):
        add("mcp", name, name)
    for name in _names(_json(home / ".claude" / "plugins" / "installed_plugins.json").get("plugins")):
        add("plugin", name, name)
    tasks = home / ".claude" / "scheduled-tasks"
    for path in sorted(tasks.iterdir()) if tasks.is_dir() else ():
        if path.is_dir() and not path.name.startswith("."):
            add("schedule", path.name)
    for line in skipped:
        add("skipped", line, line.partition("：")[0].removeprefix("~/"))
    order = list(KINDS)
    return sorted(found, key=lambda one: order.index(one["kind"]))


def read(folder: Path) -> list[dict]:
    """備份裡記的。舊的備份沒有，就是空的。"""
    items = _json(folder / FILE).get("items")
    return [one for one in items if isinstance(one, dict) and one.get("kind") in KINDS and isinstance(one.get("name"), str) and isinstance(one.get("path"), str)] if isinstance(items, list) else []


def missing(items: list[dict], home: Path) -> list[dict]:
    """這台還缺的。已經有的不列；看不出來的（排程的時間）一律列出來。"""
    mcp, plugins = set(_mcp(home)), set(_names(_json(home / ".claude" / "plugins" / "installed_plugins.json").get("plugins")))
    places = {"key": state.config_dir(), "skipped": home}

    def have(one: dict) -> bool:
        kind, path = one["kind"], one["path"]
        if kind in ("mcp", "plugin"):
            return path in (mcp if kind == "mcp" else plugins)
        return bool(path) and ".." not in Path(path).parts and (places.get(kind, state.codebase_dir()) / path).exists()

    return [one for one in items if not have(one)]


def shown(items: list[dict]) -> list[dict]:
    """給畫面和指令用：照種類分好的標題、怎麼重做、有哪些。"""
    grouped = []
    for kind, (title, how) in KINDS.items():
        if names := [one["name"] for one in items if one["kind"] == kind]:
            grouped.append({"title": title, "how": how, "items": names})
    return grouped
