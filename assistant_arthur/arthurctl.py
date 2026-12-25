"""/arthur 控制台：列出外掛功能、開關單一功能、全部關掉或打開。

用法：arthurctl [list|on 功能|off 功能|all-off|all-on|dashboard [web]]
  dashboard  打開儀表板：裝了桌面人物的 App 就開 App 裡的視窗，沒有才開瀏覽器；加上 web 就一定用瀏覽器開
  功能可以寫 key（langcheck、handoff、speak、step_announce）或中文名稱（語言檢查、交接紀錄、朗讀、念步驟名稱）。
"""

from __future__ import annotations

import re
import sys
import time
from pathlib import Path

from assistant_arthur import credential_guard, features


def _when(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "還沒跑過"


def render() -> str:
    lines = []
    for f in features.FEATURES:
        mark = "開" if features.enabled(f.key) else "關"
        parent = features.locked_by(f.key)
        own = f"\n    skill：{'、'.join('/' + name for name in f.skills)}（跟著這個開關）" if f.skills else ""
        note = f"（「{parent.name}」關著，鎖定為關）" if parent else ""
        lines.append(
            f"- 【{mark}】{f.name}（{f.key}）：{f.what}{note}\n"
            f"    檔案：{f.where}{own}\n"
            f"    上次執行：{_when(features.last_run(f.key))}"
        )
    skills = _skills()
    if skills:
        lines.append("\n一直都在的 skill：")
        lines += [f"- /{name}：{desc}" for name, desc in skills]
    return "\n".join(lines)


def _skills() -> list[tuple[str, str]]:
    folder = Path(__file__).resolve().parent.parent / "skills"
    switched = {name for f in features.FEATURES for name in f.skills}
    found = []
    for path in sorted(folder.glob("*/SKILL.md")):
        text = path.read_text(encoding="utf-8")
        name = re.search(r"^name:\s*(.+)$", text, re.M)
        desc = re.search(r"^description:\s*(.+)$", text, re.M)
        if name and desc and name.group(1).strip() not in switched:
            found.append((name.group(1).strip(), desc.group(1).strip().split("。")[0]))
    return found


def main(argv: list[str]) -> int:
    command = argv[0] if argv else "list"
    if command == "list":
        print(render())
    elif command in ("on", "off"):
        if len(argv) < 2 or not (key := features.resolve(argv[1])):
            names = "、".join(f"{f.name}（{f.key}）" for f in features.FEATURES)
            print(f"找不到這個功能。可以用的有：{names}")
            return 1
        if command == "on" and (reason := features.blocked(key)):
            print(f"「{features.BY_KEY[key].name}」現在不能開：{reason}")
            return 1
        try:
            features.set_enabled(key, command == "on")
        except ValueError as error:  # 只有使用者能關的，或 Claude Code 的設定檔改不了
            print(error)
            return 1
        print(f"{features.BY_KEY[key].name}已{'開啟' if command == 'on' else '關閉'}。" + (credential_guard.TURNED_ON if key == features.GUARD else ""))
    elif command in ("all-off", "all-on"):
        skipped = features.set_all(command == "all-on")
        print("所有外掛功能都已" + ("關閉" if command == "all-off" else "開啟") + ("，除了這些：" if skipped else "。"))
        for key, reason in skipped.items():
            print(f"- {features.BY_KEY[key].name}：{reason}")
    elif command == "dashboard":
        from assistant_arthur import avatar, dashboard

        if "web" not in argv[1:] and avatar.open_dashboard():
            print("已在 App 裡打開儀表板。")
            return 0

        if problem := dashboard.open_browser(dashboard.PORT):
            print(problem)
            return 1
        print("已在瀏覽器打開儀表板。重新開機或更新之後，網址會換，要再用這個指令打開一次。")
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
