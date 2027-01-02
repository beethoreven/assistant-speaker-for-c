"""把專案備份放回專案資料夾：CLAUDE.md、專案層級 skill、hook 和設定，以及沒有用 git 的專案整個資料夾。

這台沒有的直接補上；已經有、內容不同的預設不動，使用者選了才換，原本的另外留一份。
專案還沒下載的先不放：資料夾裡有東西，git clone 就不能下載到那裡。沒有用 git 的專案沒有這個問題，資料夾會自己建立。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from assistant_speaker_for_c import backup, github, project_files, redo, state

RUNS = (".claude/settings.json", ".claude/settings.local.json")  # 裡面可以掛 hook、放行權限


@dataclass
class Saved:
    """備份裡的一個專案。"""

    name: str
    folder: Path  # 備份裡的
    project: Path  # 在這台的位置
    slot: str
    listing: dict | None  # 整個資料夾的清單；有用 git 的是 None

    @property
    def ready(self) -> bool:
        return self.project.is_dir() or self.listing is not None

    def plan(self) -> list[tuple[Path, Path]]:
        """備份裡的檔案 → 這台要放的位置。"""
        found = []
        for path in sorted(self.folder.rglob("*")):
            rel = path.relative_to(self.folder).as_posix()
            if rel in backup.OURS or not path.is_file() or path.is_symlink():
                continue
            target = project_files.place(self.project, backup._original_path(rel))
            if target and not backup._too_long(target):
                found.append((path, target))
        return found

    def later(self, source: Path, target: Path) -> bool:
        """這台沒有、整個資料夾的備份裡也有的，由那一份放：那是原檔，這裡的換行已經統一過。裡面有家目錄的不算，那要換成這台的。"""
        return bool(self.listing) and target.relative_to(self.project).as_posix() in self.listing["files"] and not target.exists() and (
            not any(token in source.read_text(encoding="utf-8") for token in (backup.HOME_TOKEN, backup.HOME_ENCODED_TOKEN)))

    def absent(self) -> list[str]:
        """整個資料夾的備份裡有、這台沒有的。"""
        return project_files.absent(self.project, self.listing["files"]) if self.listing else []

    def about(self, files: list[str]) -> str:
        return f"{len(files)} 個檔案，{project_files.amount(sum(self.listing['files'][rel][0] for rel in files))}"

    def unseen(self, files: list[str]) -> list[str]:
        """下載之前看不到內容、打開專案時可能會執行東西的。"""
        return [f"{rel}：裡面可能有 hook 或權限，放回來之後再看內容" for rel in files if rel.endswith(RUNS) and rel not in RUNS]


def saved(tree: Path, wanted: str = "") -> list[Saved]:
    """這台要用的那一份專案備份。tree 是放備份的資料夾，wanted 見 github.source()。"""
    slot = github.source(tree, backup.PROJECT_ROOT, wanted)
    root = backup._long(tree / backup.PROJECT_ROOT / slot)
    found = []
    for folder in sorted(root.iterdir()) if root.is_dir() else ():
        project = state.codebase_dir() / folder.name
        if folder.is_dir() and not folder.name.startswith(".") and not state.is_off_limits(project):
            found.append(Saved(folder.name, folder, project, slot, project_files.listing(folder)))
    return found


def main(argv: list[str]) -> int:
    """backupctl project-restore <專案…> [--apply] [--replace] [--from <平台>]"""
    wanted = ""
    if "--from" in argv:
        at = argv.index("--from")
        wanted = argv[at + 1] if at + 1 < len(argv) else ""
        argv = argv[:at] + argv[at + 2:]
        if github.system(wanted) != state.platform_name():
            print("--from 只能是同一種系統的另一台，例如 mac-2：不同系統的路徑和 hook 寫法不同。")
            return 1
    names = [one for one in argv if not one.startswith("--")]
    apply, replace = "--apply" in argv, "--replace" in argv
    try:
        with backup._backup_lock():
            tree = backup.workspace()
            if wanted:  # 位置的名稱換成那一台的代號
                wanted = github._owners(tree).get(wanted, wanted)
            found = {one.name: one for one in saved(tree, wanted)}
            if not names:
                print("要拿回哪個專案？備份裡有：" + "、".join(found))
                return 1
            todo = [one for name in names if (one := found.get(name)) or print(f"{name}：備份裡沒有這個專案。")]
            left = sum(_restore(one, apply, replace) for one in todo)
        for one in todo:
            left += _whole(one, apply)
    except TimeoutError:
        print("另一個備份正在執行，請稍後再試。")
        return 1
    except (backup.BackupError, github.GitHubError) as error:
        print(error)
        return 1
    if not apply:
        print("\n以上只是預覽，沒有寫入任何檔案。確認後加 --apply 執行；已經有、內容不同的要換成備份的，再加 --replace。")
    return 1 if left or len(todo) < len(names) else 0


def _restore(one: Saved, apply: bool, replace: bool) -> int:
    if not one.ready:
        print(f"{one.name}：這台還沒有這個專案，先用 git clone 下載到 {one.project}，再拿一次。")
        return 1
    home, left, old = backup._home(), 0, state.state_dir() / "before-restore" / time.strftime("%Y%m%d-%H%M%S") / one.name
    for source, target in one.plan():
        text, rel = source.read_text(encoding="utf-8"), target.relative_to(one.project).as_posix()
        here = backup._text(target) if target.exists() else None
        if here is not None and backup._hide_home(here, home).replace("\r\n", "\n") == text:
            continue
        if target.exists() and not replace:
            print(f"{one.name}：{rel} 這台的不一樣，沒有動")
            continue
        print(f"{one.name}：{'換掉（原本的另外留一份）' if target.exists() else '新增'} {rel}")
        if rel in RUNS or rel.startswith(f"{backup.PROJECT_HOOKS}/"):
            backup._show_diff(here or "", backup._show_home(text, home))
        if apply and not one.later(source, target):
            try:
                backup._put_back(target, backup._show_home(text, home), backup._executable(source), old / rel)
            except PermissionError:
                left += 1
                print(f"  沒有放回去：{backup.UNWRITABLE}")
    return left


def _whole(one: Saved, apply: bool) -> int:
    """整個資料夾的。要下載很久，所以不拿備份的鎖。"""
    if not one.listing or not (files := one.absent()):
        return 0
    print(f"{one.name}：補上這台沒有的 {one.about(files)}")
    for line in one.unseen(files):
        print(f"  {line}")
    if not apply:
        return 0
    count, refused = project_files.restore(one.project, one.slot)
    print(f"{one.name}：補好了 {count} 個檔案" + (f"，{len(refused)} 個沒辦法放：{'、'.join(refused[:5])}" if refused else ""))
    return len(refused)


def still_missing(folder: Path) -> list[dict]:
    """照全域備份裡記的（folder），這台還缺什麼要自己重做。"""
    return redo.shown(redo.missing(redo.read(folder), backup._home()))


def print_missing(folder: Path) -> None:
    groups = still_missing(folder)
    if not groups:
        print("\n要自己重做的：沒有，備份裡記的這台都有了。")
        return
    print("\n備份裡沒有內容、要自己重做的：")
    for group in groups:
        print(f"\n{group['title']}（{len(group['items'])}）：{group['how']}")
        for name in group["items"]:
            print(f"- {name}")
