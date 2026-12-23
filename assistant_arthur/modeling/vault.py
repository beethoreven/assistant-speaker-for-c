"""人物與設定的備份：推到使用者自己 GitHub 上的私人 repo，也能從那裡拿回來。放在哪個 repo 見 github.py。

人物圖和個人設定不進程式的 repo，程式公開時才不會一起出去。
- 主分支：做好的角色、畫風規格（使用者按了才備份）、助教阿蛇的設定（按了會備份，每天中午也會）。
- records-<平台> 分支：做到一半的角色和紀錄，永遠只有最新一份（內容見 settings_backup.py）。
本機有一份 clone（狀態資料夾的 character-backup/），內容永遠等於 GitHub 上的，拿它比對就知道哪些還沒備份，不用連線。
"""

from __future__ import annotations

import functools
import hashlib
import json
import shutil
import time
from pathlib import Path

from assistant_arthur import avatar, github, settings_backup, state, voices
from assistant_arthur.backup import NO_PLACE, BackupError, _git, _ignored, _require_private, same_remote
from assistant_arthur.modeling import characters, style

CHARACTERS, STYLE, VOICE = "characters", "style-dna", "voice.txt"
STYLE_NAME, SETTINGS_NAME = "畫風 DNA", "設定"


def folder() -> Path:
    return state.state_dir() / "character-backup"


def address() -> str:
    """使用者選的位置。"""
    chosen = github.place()
    if not chosen:
        raise BackupError(NO_PLACE)
    return chosen["characters"]


# ---- 目前的狀況：畫面每幾秒看一次，不開子程序 ----

@functools.lru_cache(maxsize=512)
def _digest(path: str, size: int, changed: int) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _files(root: Path) -> list[Path]:
    return [path for path in sorted(root.rglob("*")) if path.is_file() and not path.is_symlink() and not path.name.startswith(".") and path.suffix != ".new"]


def _content(root: Path) -> dict[str, str]:
    result = {}
    for path in _files(root):
        info = path.stat()
        result[path.relative_to(root).as_posix()] = _digest(str(path), info.st_size, info.st_mtime_ns)
    return result


def _settings() -> Path:
    return folder() / "settings" / state.platform_name()


def started() -> bool:
    """這台用過這個備份了沒。"""
    return (folder() / ".git").exists() or github.place() is not None


def _saved() -> dict[str, Path]:
    root = folder() / CHARACTERS
    return {path.name: path for path in sorted(root.iterdir()) if (path / "character.p2lrt").is_file()} if root.is_dir() else {}


def _saved_voice(path: Path) -> str:
    try:
        return (path / VOICE).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def _same(character: dict, saved: Path | None) -> bool:
    if not saved:
        return False
    there = _content(saved)
    there.pop(VOICE, None)
    return there == _content(characters.folder(character["id"])) and _saved_voice(saved) == character["voice"]


def status() -> dict:
    """pending：還沒備份的；missing：備份裡有、這台沒有的；time：上次備份成功的時間。"""
    here, saved = characters.listing(), _saved()
    pending = [item["name"] for item in here if not _same(item, saved.get(item["id"]))]
    if style.document() and _content(style.folder()) != _content(folder() / STYLE):
        pending.append(STYLE_NAME)
    if not settings_backup.same(_settings()):
        pending.append(SETTINGS_NAME)
    missing = [_name(path) for key, path in saved.items() if key not in {item["id"] for item in here}]
    if not style.document() and _content(folder() / STYLE):
        missing.append(STYLE_NAME)
    try:
        last = json.loads((state.state_dir() / "character-backup.json").read_text(encoding="utf-8"))["time"]
    except (FileNotFoundError, ValueError, KeyError):
        last = None
    return {"pending": pending, "missing": missing, "time": last}


def _name(path: Path) -> str:
    try:
        return str(json.loads((path / "profile.json").read_text(encoding="utf-8")).get("name") or path.name)
    except (FileNotFoundError, ValueError, AttributeError):
        return path.name


# ---- 備份與拿回來 ----

def _sync() -> Path:
    """讓本機的 clone 跟 GitHub 上一模一樣。這個資料夾只放程式寫的備份，對齊不會丟掉任何人的東西。"""
    tree = folder()
    url = address()
    if not same_remote(tree, url):
        state.remove_tree(tree)
        tree.parent.mkdir(parents=True, exist_ok=True)
        done = _git("clone", "-q", url, str(tree), cwd=tree.parent)
        if done.returncode != 0:
            raise BackupError(f"拿不到 GitHub 上的備份，請到「設定」頁的「備份位置」確認登入的帳號。（{done.stderr.strip()[-160:]}）")
        return tree
    done = _git("fetch", "-q", "origin", cwd=tree)
    if done.returncode != 0:
        raise BackupError(f"連不上 GitHub：{done.stderr.strip()[-160:]}")
    _align(tree)
    return tree


def _align(tree: Path) -> None:
    if _git("rev-parse", "-q", "--verify", "origin/main", cwd=tree).returncode == 0:
        _git("reset", "-q", "--hard", "origin/main", cwd=tree)
    _git("clean", "-fdq", cwd=tree)


def _lock():
    return state.FileLock("character-backup.lock", wait=0)


def daily() -> str:
    """每天中午跟著全域備份跑：只備份設定和紀錄，人物由使用者按了才備份。"""
    try:
        return f"設定：{backup(characters_too=False)}"
    except BackupError as error:
        state.log_error("settings-backup", error)
        state.notify("助教阿蛇：設定備份", f"備份失敗：{error}")
        return f"設定：備份失敗：{error}"


def backup(characters_too: bool = True) -> str:
    try:
        with _lock():
            _require_private(address())
            for _ in range(4):  # 另一台，或放在同一個 repo 的全域備份剛好先推，就會被拒絕：對齊之後再做一次
                result, problem = _backup_once(characters_too)
                if not problem:
                    result += _backup_records()
                    state.write_atomic(state.state_dir() / "character-backup.json", json.dumps({"time": time.time()}))
                    return result
            raise BackupError(f"推不上 GitHub：{problem[-160:]}")
    except TimeoutError as error:
        raise BackupError("另一個備份正在執行，稍後再試。") from error


def _backup_records() -> str:
    """每次重新做一份只有一個提交的紀錄，蓋掉遠端原本的：過期刪掉的東西不會留在提交紀錄裡。"""
    tree, branch = state.state_dir() / "records-backup", f"records-{state.platform_name()}"
    state.remove_tree(tree)
    tree.mkdir()
    try:
        skipped = settings_backup.save_records(tree)
        _git("init", "-q", cwd=tree)
        _git("add", "-A", cwd=tree)
        skipped += [f"{name}：被 git 的忽略規則擋掉" for name in _ignored(tree, ".")]
        note = f"有 {len(skipped)} 個檔案沒有備份：{'、'.join(skipped[:3])}。" if skipped else ""
        done = _git("commit", "-q", "-m", f"紀錄（{state.platform_name()}）：只留最新一份", cwd=tree)
        if done.returncode != 0:
            raise BackupError(f"紀錄提交失敗：{done.stderr.strip()[-160:]}")
        trees = lambda name: _git("rev-parse", "-q", "--verify", f"{name}^{{tree}}", cwd=tree).stdout.strip()
        if _git("fetch", "-q", "--depth", "1", address(), branch, cwd=tree).returncode == 0 and trees("FETCH_HEAD") == trees("HEAD"):
            return note
        done = _git("push", "-q", "--force", address(), f"HEAD:refs/heads/{branch}", cwd=tree)
        if done.returncode != 0:
            raise BackupError(f"人物和設定備份好了，但紀錄推不上 GitHub：{done.stderr.strip()[-160:]}")
        return note
    finally:
        state.remove_tree(tree)


def _restore_records() -> list[str]:
    tree = state.state_dir() / "records-backup"
    state.remove_tree(tree)
    try:
        # 沒有這個分支就是還沒備份過紀錄；連不連得上，前面對齊主分支時已經確認過
        if _git("clone", "-q", "--depth", "1", "--branch", f"records-{state.platform_name()}", address(), str(tree), cwd=tree.parent).returncode != 0:
            return []
        return settings_backup.restore_records(tree)
    finally:
        state.remove_tree(tree)


def _backup_once(characters_too: bool) -> tuple[str, str]:
    tree = _sync()
    names = [name for name in status()["pending"] if characters_too or name == SETTINGS_NAME]
    settings_backup.save(_settings())
    for item in characters.listing() if characters_too else ():
        _replace(characters.folder(item["id"]), tree / CHARACTERS / item["id"])
        if item["voice"]:
            (tree / CHARACTERS / item["id"] / VOICE).write_text(item["voice"] + "\n", encoding="utf-8")
    if characters_too and style.document():
        _replace(style.folder(), tree / STYLE)
    _git("add", "-A", cwd=tree)
    if lost := _ignored(tree, "."):
        _align(tree)
        raise BackupError(f"這些檔案被 git 的忽略規則擋掉，沒有備份：{'、'.join(lost[:3])}")
    if _git("diff", "--cached", "--quiet", cwd=tree).returncode == 0:
        return "都已經備份過了，沒有新的變更。", ""
    done = _git("commit", "-q", "-m", f"備份：{'、'.join(names) or SETTINGS_NAME}", cwd=tree)
    if done.returncode == 0:
        done = _git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=tree)
    if done.returncode != 0:  # 沒推上去就不算備份：退回跟 GitHub 一樣，畫面才會繼續說還沒備份
        _align(tree)
        return "", done.stderr.strip() or "沒有說明原因"
    _git("fetch", "-q", "origin", cwd=tree)
    return f"已經備份到 GitHub：{'、'.join(names) or SETTINGS_NAME}。", ""


def preview() -> dict:
    """拿回來的話會多出哪些角色、有沒有設定可以換。會連網路。"""
    try:
        with _lock():
            tree = _sync()
            differs = _settings().is_dir() and not settings_backup.same(_settings())
            return {"characters": status()["missing"], "settings": differs, "empty": not _saved() and not (tree / "settings").is_dir()}
    except TimeoutError as error:
        raise BackupError("另一個備份正在執行，稍後再試。") from error


def restore(settings_too: bool = False) -> str:
    """拿回這台沒有的角色、畫風規格和紀錄；已經有的不動，免得蓋掉剛調好的個性。

    settings_too：設定也換成備份裡的（原本的另外留一份）。剛裝好，或使用者說要拿回設定時才這樣做。"""
    try:
        with _lock():
            tree = _sync()
            here = {item["id"] for item in characters.listing()}
            back = []
            for key, path in _saved().items():
                if key in here:
                    continue
                _replace(path, characters.folder(key))
                (characters.folder(key) / VOICE).unlink(missing_ok=True)
                if voice := voices.find(_saved_voice(path)):
                    voices.remember(key, voice)
                back.append(_name(path))
            if not style.document() and _content(tree / STYLE):
                _replace(tree / STYLE, style.folder())
                back.append(STYLE_NAME)
            back += _restore_records()
            notes = []
            if settings_too:  # 放在角色後面：設定裡記著目前是哪個角色、每個角色配的聲音
                notes = settings_backup.restore(_settings())
                if _settings().is_dir():
                    back.append(SETTINGS_NAME)
            _remember_time(tree)
    except TimeoutError as error:
        raise BackupError("另一個備份正在執行，稍後再試。") from error
    avatar.reload()
    return "。".join([f"拿回來了：{'、'.join(back)}" if back else "備份裡的這台都有了", *notes]).rstrip("。") + "。"


def _remember_time(tree: Path) -> None:
    """剛裝好的電腦沒有「上次備份」的紀錄，用備份裡最近一次的時間。"""
    path = state.state_dir() / "character-backup.json"
    when = _git("log", "-1", "--format=%ct", cwd=tree).stdout.strip()
    if when and not path.exists():
        state.write_atomic(path, json.dumps({"time": int(when)}))


def _replace(source: Path, target: Path) -> None:
    """先在旁邊放好再換過去，中途失敗時原本的還在。"""
    fresh = target.with_name(f".{target.name}.new")
    shutil.rmtree(fresh, ignore_errors=True)
    fresh.mkdir(parents=True)
    for path in _files(source):
        copy = fresh / path.relative_to(source)
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, copy)
    shutil.rmtree(target, ignore_errors=True)
    fresh.replace(target)
