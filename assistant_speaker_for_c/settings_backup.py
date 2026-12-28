"""語音助教自己的設定與紀錄：哪些要備份、怎麼放回來。推到 GitHub 和拿回來由 modeling/vault.py 做。

狀態資料夾裡的東西分成四種：
- 設定（SETTINGS）：開關、聲音、語速、人物視窗、風格等。備份在主分支的 settings/<平台>/，留著每次的變更。
- 紀錄：做到一半的角色一律備份；交接紀錄、待辦、用量紀錄含有對話內容，總開關的「備份交接與用量紀錄」打開才備份。
  放在自己的分支，永遠只有最新一份：交接紀錄 90 天、停著的角色 30 天會刪，備份裡也不能一直留著舊的。
- 可以重新產生或下載的（本機聲音、用量摘要快取、各種 clone）和暫存檔：不備份。
- 使用者填的金鑰在設定資料夾，不在狀態資料夾，永遠不備份。交接與用量紀錄備份前會掃描，看起來有金鑰的檔案會跳過。
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

from assistant_speaker_for_c import avatar, features, install, state, tokenctl, voices
from assistant_speaker_for_c.backup import _hide_home, _home, _is_link, _show_home, find_secret

CODEBASE = "codebase.txt"  # 專案放在哪個資料夾
SETTINGS = ("features.json", "voice.json", "voices.json", "rate", "pause", "desktop.json", "look.json", "project-backups.json",
            "token/week-reset.txt", "token/projects.txt", CODEBASE)
LOGIN = "login.txt"  # 「登入時自動打開」記在系統裡，不在狀態資料夾，這裡只記開或關
WITH_PATHS = ("token/projects.txt", CODEBASE)  # 一行一個完整路徑，換電腦時家目錄可能不同
TOKEN_LINES = ("token/observations.jsonl", "token/records.jsonl")
DATED = ("handoffs/*/*.md", "speak/*")  # 看檔案時間的紀錄：交接、待辦、朗讀開關。備份和拿回來都照這份
TOO_BIG = 90_000_000  # GitHub 單一檔案上限是 100 MB
UNFINISHED = "從備份拿回來的，備份時正做到一半。按「再試一次」接著做；如果是切圖，會用掉一次額度"

README = """# 語音助教的設定備份

由 assistant-speaker-for-c 的 `assistant_speaker_for_c/settings_backup.py` 產生，不要手改。每台電腦一個資料夾（mac、windows，同一種系統的第二台是 mac-2、windows-2），只放回同一種系統。哪個是哪一台的，記在 `machines/`。

- 這裡是開關、聲音、語速、人物視窗、風格等設定。你填的金鑰不在備份範圍，換電腦要重新填。
- skill 的分類是每台電腦共用的，在 `shared/`，會自動同步。
- 做到一半的角色，以及（打開開關才有的）交接紀錄與用量紀錄，在 `records-<平台>` 分支，永遠只有最新一份。交接紀錄與用量紀錄備份前會掃描，看起來有金鑰的檔案會跳過。
- 還原：在桌面人物 App 的「設定」頁按「看看有什麼可以拿回來…」，或第一次設定時按「從備份拿回來」。
"""


# ---- 設定 ----

def settings() -> dict[str, str]:
    """要備份的設定：備份裡的路徑 → 內容。"""
    found = {}
    for name in SETTINGS:
        try:
            text = state.read_text(state.state_dir() / name)
        except FileNotFoundError:
            continue
        found[name] = _hide_home(text, _home()) if name in WITH_PATHS else text
    found[LOGIN] = "on\n" if avatar.opens_at_login() else "off\n"
    return found


def _saved(folder: Path) -> dict[str, str]:
    return {name: (folder / name).read_text(encoding="utf-8") for name in (*SETTINGS, LOGIN) if (folder / name).is_file()}


def _meaning(files: dict[str, str]) -> dict[str, str]:
    """比對用：人物拖到別的位置、又備份了某個專案，不算改了設定。"""
    result = {name: text for name, text in files.items() if name != "project-backups.json"}
    try:
        result["desktop.json"] = json.dumps({**json.loads(files["desktop.json"]), "position": None}, sort_keys=True)
    except (KeyError, ValueError, TypeError):
        pass
    return result


def same(folder: Path) -> bool:
    return _meaning(settings()) == _meaning(_saved(folder))


def save(folder: Path) -> None:
    files, readme = settings(), folder.parent / "README.md"
    changed = files != _saved(folder)
    shutil.rmtree(folder, ignore_errors=True)
    for name, text in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    if changed or not readme.exists():  # 兩台的版本不同時說明也不同，只為了換說明就提交的話，會每天互相換來換去
        readme.write_text(README, encoding="utf-8", newline="\n")


def _for_here(name: str, text: str) -> str:
    """路徑換回這台的寫法：Windows 是反斜線，不然同一個專案會被當成兩個。"""
    if name not in WITH_PATHS:
        return text
    return "".join(f"{Path(line)}\n" for line in _show_home(text, _home()).splitlines() if line.strip())


def restore_codebase(folder: Path) -> None:
    """先把專案資料夾定下來：放回記憶時要用它算位置，不能等其他設定一起還原。"""
    if (folder / CODEBASE).is_file():
        text = _for_here(CODEBASE, (folder / CODEBASE).read_text(encoding="utf-8"))
        if Path(text.strip()).is_dir():
            state.write_atomic(state.codebase_file(), text)


def restore(folder: Path) -> list[str]:
    """用備份的設定換掉這台的，原本的留在 before-restore/<時間>/。回傳要告訴使用者的話。"""
    saved = _saved(folder)
    if not saved:
        return [f"備份裡還沒有 {'Windows' if state.IS_WINDOWS else 'Mac'} 的設定，這台的設定沒有變。"]
    old = state.state_dir() / "before-restore" / time.strftime("%Y%m%d-%H%M%S")
    for name in SETTINGS:
        if name not in saved:
            continue
        path = state.state_dir() / name
        text = _for_here(name, saved[name])
        if name == CODEBASE and not Path(text.strip()).is_dir():
            continue  # 這台的專案放在別的地方，用這台自己的
        if path.exists():
            if state.read_text(path) == text:
                continue
            (old / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, old / name)
        path.parent.mkdir(parents=True, exist_ok=True)
        state.write_atomic(path, text)
    switches = state.state_dir() / "features.json"
    if "features.json" not in saved and switches.exists():  # 備份那台沒動過開關，用的是預設值；這台全新安裝寫的「只開小助手」要拿掉
        old.mkdir(parents=True, exist_ok=True)
        switches.replace(old / "features.json")
    return _apply(saved.get(LOGIN, "").strip() == "on")


def _apply(login: bool) -> list[str]:
    """檔案放回去還不夠：有些設定要真的去做才會生效。"""
    notes = []
    install.sync_skills()  # 開關換過了，skill 要跟著
    try:
        result = avatar.apply_chat(features.switched_on("avatar_chat"))
        if "還沒安裝" in result:
            notes.append(result)
    except (OSError, ValueError) as error:  # settings.json 讀不懂或寫不進去；其他設定照樣要生效
        state.log_error("restore.chat", error)
        notes.append(f"「跟人物對話」掛不上，到「互動」頁關掉再打開一次。（{error}）")
    if not avatar.restored(login):
        notes.append("桌面人物沒有開著，視窗的位置和「登入時自動打開」要打開 App 之後再拿回一次。")
    for source in {voice.source: voice for voice in voices.menu() if voices.download_size(voice)}.values():
        try:
            voices.SOURCES[source.source].install()
        except Exception as error:  # 其他設定都已經放好了，不能因為下載失敗就全部算失敗
            state.log_error("restore.voice", error)
            notes.append(f"本機的聲音下載失敗，到「互動」頁刪掉再加一次就好。（{error}）")
    return notes


# ---- 紀錄 ----

def _record_files() -> list[tuple[Path, str]]:
    """要備份的紀錄：這台的檔案、備份裡的路徑。"""
    from assistant_speaker_for_c.modeling import projects

    root = state.state_dir()
    found = []
    for item in projects.listing():
        if item["step"] != "done":  # 做好的已經在角色備份裡
            folder = projects.root() / item["id"]
            found += [(path, path.relative_to(root).as_posix()) for path in sorted(folder.rglob("*")) if path.is_file() and path.name != ".DS_Store"]
    if features.enabled("records_backup"):
        for pattern in DATED:
            found += [(path, path.relative_to(root).as_posix()) for path in sorted(root.glob(pattern)) if path.is_file()]
        for name in (*TOKEN_LINES, "token/weekly.json", "desktop-chats.json", "runs.json"):
            if (root / name).is_file():
                found.append((root / name, name))
        if tokenctl.record_file().is_file():
            found.append((tokenctl.record_file(), "token_record.md"))
    return found


def save_records(target: Path) -> list[str]:
    """回傳沒有備份的檔案和原因。"""
    skipped, times = [], {}
    for path, name in _record_files():
        try:
            info = path.stat()
            if info.st_size > TOO_BIG:
                skipped.append(f"{name}：太大")
                continue
            content = path.read_bytes()
        except FileNotFoundError:  # 剛好被清掉
            continue
        except PermissionError:  # Windows：被別的程式開著。只少這一個，其他的照樣備份
            skipped.append(f"{name}：正被別的程式使用")
            continue
        if not name.startswith("modeling/") and find_secret(content.decode("utf-8", "replace")):
            skipped.append(f"{name}：看起來含有金鑰")
            continue
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        (target / name).write_bytes(content)
        if name.startswith(("handoffs/", "speak/")):
            times[name] = int(info.st_mtime)
    # 「上一次的工作」看檔案時間，過期也看檔案時間，但 git 不記，要另外存
    (target / "times.json").write_text(json.dumps(times, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    return skipped


def restore_records(source: Path) -> list[str]:
    """把這台沒有的補回來，已經有的不蓋掉。回傳拿回來的東西。source 是剛拿到的備份，用完就刪。"""
    root = state.state_dir()
    _drop_links(source)
    back = _restore_projects(source / "modeling")
    try:
        times = json.loads((source / "times.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        times = {}
    copied = 0
    for path in [path for pattern in DATED for path in source.glob(pattern)]:  # 不照 times.json 上的名稱放：那裡可以寫成別的位置
        name = path.relative_to(source).as_posix()
        target = root / name
        if name not in times or not path.is_file() or target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        os.utime(target, (times[name], times[name]))
        copied += name.startswith("handoffs/")
    if copied:
        back.append(f"{copied} 份交接紀錄")
    if (source / "token").is_dir():
        for name in TOKEN_LINES:
            _merge_lines(source / name, root / name)
        _merge_lines(source / "token_record.md", tokenctl.record_file())
        _merge_weeks(source / "token/weekly.json", root / "token/weekly.json")
        back.append("用量紀錄")
    if (source / "desktop-chats.json").is_file() and not (root / "desktop-chats.json").exists():
        shutil.copyfile(source / "desktop-chats.json", root / "desktop-chats.json")
    if (source / "runs.json").is_file():
        features.merge_runs(json.loads((source / "runs.json").read_text(encoding="utf-8")))
    return back


def _drop_links(folder: Path) -> None:
    """備份裡不會有連結。有的話先拿掉，不然會跟著它把這台別的檔案複製進來，之後又推上 GitHub。"""
    for root, dirs, names in os.walk(folder):
        for name in (*dirs, *names):
            path = Path(root) / name
            if _is_link(path):
                (os.rmdir if state.IS_WINDOWS and name in dirs else os.unlink)(path)  # 都只拿掉連結本身


def _restore_projects(source: Path) -> list[str]:
    from assistant_speaker_for_c.modeling import projects

    back = []
    for path in sorted(source.glob("*/project.json")):
        try:
            target = projects._path(path.parent.name)
        except ValueError:  # 不是角色的代號
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if target.exists() or data["updated"] + projects.KEEP_SECONDS < time.time():
            continue
        fresh = target.with_name(f".{target.name}.new")
        shutil.rmtree(fresh, ignore_errors=True)
        try:
            shutil.copytree(path.parent, fresh)
            if data["step"] in projects.WORKING:  # 不能一拿回來就自己接著做：切圖會用掉額度，看圖會扣錢
                data.update(step="failed", failed_at=data["step"], message=UNFINISHED)
                state.write_atomic(fresh / "project.json", json.dumps(data, ensure_ascii=False, indent=1))
            fresh.replace(target)
        finally:
            shutil.rmtree(fresh, ignore_errors=True)  # 做完的已經換過去了，這裡只會清到沒做完的
        back.append(data["name"] or "還沒取名的角色")
    return back


def _merge_lines(source: Path, target: Path) -> None:
    """備份裡的在前，這台多出來的接在後面。"""
    if not source.is_file():
        return
    lines = source.read_text(encoding="utf-8").splitlines()
    if target.exists():
        known = set(lines)
        lines += [line for line in state.read_text(target).splitlines() if line not in known]
    target.parent.mkdir(parents=True, exist_ok=True)
    state.write_atomic(target, "\n".join(lines) + "\n")


def _merge_weeks(source: Path, target: Path) -> None:
    """同一週留用量多的：對話紀錄會被清掉，重算只會變少。"""
    if not source.is_file():
        return
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        return
    weeks: dict[str, dict] = {}
    for path in (source, target):
        for week in json.loads(state.read_text(path)):
            if week["start"] not in weeks or week["cost"] > weeks[week["start"]]["cost"]:
                weeks[week["start"]] = week
    state.write_atomic(target, json.dumps(sorted(weeks.values(), key=lambda week: week["start"]), ensure_ascii=False, indent=1))
