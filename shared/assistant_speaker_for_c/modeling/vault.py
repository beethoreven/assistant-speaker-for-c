"""人物與設定的備份：推到使用者自己 GitHub 上的私人 repo，也能從那裡拿回來。放在哪個 repo 見 github.py。

人物圖和個人設定不進程式的 repo，程式公開時才不會一起出去。
- 主分支：做好的角色、畫風規格（使用者按了才備份）、語音助教的設定（按了會備份，每天中午也會）、
  每台電腦共用的 skill 分類（shared/，有變更就在背景同步，見 category_sync.py）。
- records-<平台> 分支：做到一半的角色和紀錄，永遠只有最新一份（內容見 settings_backup.py）。
平台是 mac 或 windows；同一種系統的第二台是 mac-2、windows-2，由 github.slot() 決定。
本機有一份 clone（位置見 github.clone()），內容永遠等於 GitHub 上的，拿它比對就知道哪些還沒備份，不用連線。
只有正在推送、或推到一半被中斷時不是，這時靠 UNSENT 記下的名字，見 _sending()。
好幾台電腦可以共用一份備份：是哪一邊改過的由 merge.py 判斷，備份比較新時不蓋掉它，兩邊都改過就請使用者選。
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from assistant_speaker_for_c import avatar, category_sync, confirm, github, settings_backup, state, voices
from assistant_speaker_for_c.backup import NO_PLACE, SCHEDULE_WAIT, BackupError, _ignored, _require_private, same_remote
from assistant_speaker_for_c.modeling import characters, merge, style

CHARACTERS, STYLE, VOICE = "characters", "style-dna", "voice.txt"
STYLE_NAME, SETTINGS_NAME = "畫風 DNA", "設定"
UNSENT = "unsent.json"  # 在 clone 的 .git 裡


def folder() -> Path:
    """那份 clone 裡放備份的資料夾。"""
    return github.clone() / github.INSIDE


def address() -> str:
    """使用者選的位置。"""
    chosen = github.place()
    if not chosen:
        raise BackupError(NO_PLACE)
    return chosen["url"]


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
    """這台的設定在備份裡的位置。"""
    return folder() / "settings" / github.slot(folder())


def settings_source(wanted: str = "") -> Path:
    """還原設定和紀錄用的，見 github.source()。"""
    return folder() / "settings" / github.source(folder(), "settings", wanted)


def started() -> bool:
    """這台用過這個備份了沒。"""
    return (github.clone() / ".git").exists() or github.place() is not None


def _saved() -> dict[str, Path]:
    root = folder() / CHARACTERS
    return {path.name: path for path in sorted(root.iterdir()) if (path / "character.p2lrt").is_file()} if root.is_dir() else {}


def _saved_voice(path: Path) -> str:
    try:
        return (path / VOICE).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


@dataclass
class Unit:
    """一個角色，或畫風規格。"""

    key: str
    name: str
    here: Path
    saved: Path
    voice: str = ""

    @property
    def fresh(self) -> bool:
        """備份裡沒有這個。以前備份過也一樣算：備份裡整個不見，不能當成要刪掉這台的。"""
        saved = self.contents()[1]
        return "character.p2lrt" not in saved if self.key != STYLE else not saved

    def contents(self) -> tuple[merge.Files, merge.Files]:
        """這台的、備份裡的。配的聲音記在 voice.json，不是角色資料夾裡的檔案，在這裡當成一個檔案一起比，才知道是哪一邊換的。
        這台沒有配，或備份裡的這一版程式認不得，就不比：不算改過，也不蓋掉備份裡的。"""
        here, saved = _content(self.here), _content(self.saved) if self.saved.is_dir() else {}
        here.pop(VOICE, None)
        saved.pop(VOICE, None)
        voice = _saved_voice(self.saved)
        if self.voice and (not voice or voices.known(voice)):
            here[VOICE] = self.voice
            if voice:
                saved[VOICE] = voice
        return here, saved

    def read(self, name: str) -> bytes:
        """這台的檔案，放進備份時的內容。"""
        return f"{self.voice}\n".encode() if name == VOICE else (self.here / name).read_bytes()

    def compared(self, base: dict[str, merge.Files]) -> merge.Compared:
        return merge.compare(*self.contents(), {} if self.fresh else base.get(self.key, {}))


def _units() -> list[Unit]:
    """這台有的。"""
    found = [Unit(item["id"], item["name"], characters.folder(item["id"]), folder() / CHARACTERS / item["id"], item["voice"]) for item in characters.listing()]
    return [*found, Unit(STYLE, STYLE_NAME, style.folder(), folder() / STYLE)] if style.document() else found


def _unsent() -> list[str]:
    """放進 clone、還沒推上 GitHub 的那些：正在備份，或備份到一半程式被關掉。"""
    try:
        return json.loads(state.read_text(github.clone() / ".git" / UNSENT))
    except (FileNotFoundError, ValueError):
        return []


def _mark(tree: Path, names: list[str]) -> None:
    """用換掉的，不用刪的：畫面每秒在讀它，Windows 上剛好開著就刪不掉，已經上傳成功也會變成失敗。"""
    if _unsent() != names:
        state.write_atomic(github.clone_of(tree) / ".git" / UNSENT, json.dumps(names, ensure_ascii=False))


def status() -> dict:
    """pending：還沒備份的；missing：備份裡有、這台沒有的；newer：備份裡比較新的；apart：兩邊都改過、要使用者選的；time：上次備份成功的時間。"""
    base, units, saved, unsent = merge.read(), _units(), _saved(), _unsent()
    pending, newer, apart = [], [], []
    for unit in units:
        if unit.name in unsent:  # clone 裡的還不是 GitHub 上的，不能拿來比
            pending.append(unit.name)
            continue
        found = unit.compared(base)
        if found.both:
            apart.append({"id": unit.key, "name": unit.name})
            continue
        if found.mine:
            pending.append(unit.name)
        if found.theirs:
            newer.append(unit.name)
    if SETTINGS_NAME in unsent or not settings_backup.same(_settings()):
        pending.append(SETTINGS_NAME)
    missing = [_name(path) for key, path in saved.items() if key not in {unit.key for unit in units}]
    if not style.document() and _content(folder() / STYLE):
        missing.append(STYLE_NAME)
    try:
        last = json.loads(state.read_text(state.state_dir() / "character-backup.json"))["time"]
    except (FileNotFoundError, ValueError, KeyError):
        last = None
    return {"pending": pending, "missing": missing, "newer": newer, "apart": apart, "time": last}


def _name(path: Path) -> str:
    try:
        return str(json.loads((path / "profile.json").read_text(encoding="utf-8")).get("name") or path.name)
    except (FileNotFoundError, ValueError, AttributeError):
        return path.name


# ---- 備份與拿回來 ----

def _sync() -> Path:
    """讓本機的 clone 跟 GitHub 上一模一樣。這個資料夾只放程式寫的備份，對齊不會丟掉任何人的東西。"""
    try:
        return _aligned()
    except (BackupError, github.GitHubError):
        if not github.discard_broken(github.clone()):
            raise
        return _aligned()


def _aligned() -> Path:
    tree, clone, url = folder(), github.clone(), address()
    if merge.address() != url:  # 跟別的備份比出來的不算。要在拿之前換掉，拿到一半停掉的話下次才不會用到
        merge.write({}, url)
    known = same_remote(clone, url)
    if known:
        # 上次可能做到一半：沒推上去的要先退掉，不然會被記成兩邊一致，變成「備份比較新」
        if _align(tree):  # 上次抓到的讀不到就不能信：空的 clone 會把比對的紀錄整份清掉
            _agree()  # 拿新的之前，這份 clone 是這台上次看到的樣子
    else:
        github.empty(clone)
        github.start_clone(clone, url)
    # prune：GitHub 上的 repo 重新建過、還是空的，就不能再拿以前抓的當成已經備份
    done = github.git("fetch", "-q", "--prune", "origin", github.MAIN, cwd=clone)
    if done.returncode != 0:
        reason = done.stderr.strip()[-160:]
        if known:
            raise BackupError(f"連不上 GitHub：{reason}")
        github.empty(clone)
        raise BackupError(f"拿不到 GitHub 上的備份，請到「設定」頁的「備份位置」確認登入的帳號。（{reason}）")
    _align(tree)
    _agree(learn=True)
    return tree


def catch_up() -> None:
    """全域和專案備份在別的工作區做，推上去之後讓這一份也跟上。沒做成不算備份失敗，下次對齊時就會有。"""
    try:
        with _lock():
            _sync()
    except (BackupError, TimeoutError, OSError) as error:
        state.log_error("vault.catch_up", error)


def _agree(learn: bool = False) -> None:
    """記下這台跟備份一致的檔案；learn 時，沒有記到的從備份的歷史查。這台已經沒有的角色不留紀錄。"""
    before, tree, base = merge.read(), folder(), {}
    for unit in _units():
        if unit.fresh:
            continue
        here, saved = unit.contents()
        known = before.get(unit.key, {})
        voice = {VOICE: known[VOICE]} if VOICE in known else {}  # 這次沒有比聲音的話，上次記的要留著
        base[unit.key] = voice | merge.agreed(here, saved, known)
        if learn:
            where = unit.saved.relative_to(tree).as_posix()
            base[unit.key] = merge.learn(
                here, saved, base[unit.key],
                lambda name: confirm.blob(unit.read(name)),
                lambda name: merge.blobs(github.git("log", "--raw", "--no-abbrev", "--format=", "--", f"{where}/{name}", cwd=tree, check=True).stdout))
    if base != before:
        merge.write(base, address())


def _align(tree: Path) -> bool:
    """讓 clone 的內容跟最近一次從 GitHub 抓到的一模一樣。不連網路。回傳抓到過東西沒有。"""
    clone = github.clone_of(tree)
    fetched = github.git("rev-parse", "-q", "--verify", "origin/main", cwd=clone).returncode == 0
    if fetched:
        github.git("reset", "-q", "--hard", "origin/main", cwd=clone, check=True)
    else:  # GitHub 上還是空的
        github.git("update-ref", "-d", "HEAD", cwd=clone, check=True)
        github.git("read-tree", "--empty", cwd=clone, check=True)
    github.git("clean", "-fdxq", "-e", github.KEEP, cwd=clone, check=True)  # x：被忽略規則擋掉的也要清，不然會被當成備份過了
    tree.mkdir(exist_ok=True)
    _mark(tree, [])
    return fetched


@contextlib.contextmanager
def _sending(tree: Path, names: list[str]):
    """把 names 放進 clone 到推上去的這一段。中途出錯就退回跟 GitHub 一樣，畫面才會繼續說還沒備份；
    連退回都沒辦法時（程式被關掉、檔案被占用），status() 看記下的名字，下一次 _sync() 再退。"""
    _mark(tree, names)
    try:
        yield
    except Exception:
        with contextlib.suppress(github.GitHubError, OSError):  # 要說的是原本的錯誤
            _align(tree)
        raise
    _mark(tree, [])


LOCK_WAIT = 20  # 秒。分類在背景同步要幾秒，使用者剛好按了備份就等一下，不要說「另一個備份正在執行」


@contextlib.contextmanager
def _lock(wait: float = 0):
    """動這份 clone 都要拿。git 的錯誤在這裡換成 BackupError。wait：最多等幾秒，至少會等 LOCK_WAIT。"""
    with state.FileLock("character-backup.lock", wait=max(wait, LOCK_WAIT)), github.transfer_budget():
        try:
            github.clear_stale_locks(github.clone())
            yield
        except github.GitHubError as error:
            raise BackupError(str(error)) from error


def daily() -> str:
    """每天中午跟著全域備份跑：只備份設定和紀錄，人物由使用者按了才備份。"""
    try:
        result = backup(characters_too=False, wait=SCHEDULE_WAIT)
    except Exception as error:  # 排程裡跑的：什麼錯都要留紀錄、跳通知，不然沒有人知道
        state.log_error("settings-backup", error)
        busy = isinstance(error, PermissionError)  # Windows：檔案正被別的程式開著
        result = f"備份失敗：{'有檔案正被別的程式使用，沒有全部做完，明天會再試。' if busy else error}"
        state.notify("語音助教：設定備份", result)
    else:
        if NOT_SAVED in result:  # 紀錄只留最新一份，沒放進去的在 GitHub 上就沒有了
            state.notify("語音助教：設定備份", result)
    return f"設定：{result}"


def backup(characters_too: bool = True, wait: float = 0) -> str:
    try:
        with _lock(wait):
            return _backup(characters_too)
    except TimeoutError as error:
        raise BackupError("另一個備份正在執行，稍後再試。") from error
    except BackupError as error:
        if characters_too:  # 每天中午只備份設定的那一次，由 daily() 通知
            state.notify("語音助教：人物備份", f"備份失敗：{error}")
        raise


def _backup(characters_too: bool) -> str:
    _require_private(address())
    for _ in range(4):  # 另一台，或放在同一個 repo 的全域備份剛好先推，就會被拒絕：對齊之後再做一次
        result, problem, sent = _backup_once(characters_too)
        if not problem:
            _agree()
            result += confirm.confirm(address(), sent)
            result += _backup_records()
            state.write_atomic(state.state_dir() / "character-backup.json", json.dumps({"time": time.time()}))
            return result
    if github.discard_broken(github.clone()):
        return _backup(characters_too)
    raise BackupError(f"推不上 GitHub：{problem[-160:]}")


def choose(key: str, use: str) -> str:
    """兩邊都改過的，照使用者選的：here 是用這台的蓋掉備份，backup 是用備份的換掉這台的。"""
    try:
        with _lock():
            _sync()
            unit = next((unit for unit in _units() if unit.key == key and not unit.fresh), None)
            if not unit or use not in ("here", "backup"):
                raise BackupError("沒有這個角色。")
            if use == "here":
                merge.write(merge.read() | {key: unit.contents()[1]}, address())  # 備份的樣子看過了，不一樣的都算這台改的
                return _backup(characters_too=True)
            _take(unit, sorted(set().union(*unit.contents())))
            _agree()
    except TimeoutError as error:
        raise BackupError("另一個備份正在執行，稍後再試。") from error
    avatar.reload()
    return f"「{unit.name}」換成備份裡的了，原本的另外留了一份。"


def _take(unit: Unit, names: list[str]) -> None:
    """用備份裡的換掉這台的這幾個檔案。原本的整份留在 before-restore/。"""
    kept = merge.folder(time.strftime("%Y%m%d-%H%M%S"), "characters", unit.key)
    shutil.copytree(unit.here, kept, dirs_exist_ok=True)
    if VOICE in names:
        (kept / VOICE).write_bytes(unit.read(VOICE))
    for name in names:
        if name == VOICE:
            if voice := voices.known(_saved_voice(unit.saved)):
                voices.remember(unit.key, voice)
            continue
        source, target = unit.saved / name, unit.here / name
        if source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            fresh = target.with_name(target.name + ".new")
            shutil.copyfile(source, fresh)
            state.move(fresh, target)
        else:
            target.unlink(missing_ok=True)
    _pair(unit)


def _pair(unit: Unit) -> None:
    """這台還沒配聲音就用備份裡的。選單上沒有也先記著，加進來就會用它。"""
    if not unit.voice and unit.key != STYLE and (voice := voices.known(_saved_voice(unit.saved)) if _saved_voice(unit.saved) else None):
        voices.remember(unit.key, voice)


def _give(unit: Unit, names: list[str]) -> None:
    """把這台的這幾個檔案放進備份。"""
    for name in names:
        source, target = unit.here / name, unit.saved / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if name == VOICE:
            state.patiently(lambda: target.write_bytes(unit.read(name)))
        elif source.is_file():
            state.patiently(lambda: shutil.copyfile(source, target))
        else:
            state.patiently(lambda: target.unlink(missing_ok=True))


NOT_SAVED = "個檔案沒有備份"


def _backup_records() -> str:
    """每次重新做一份只有一個提交的紀錄，蓋掉遠端原本的：過期刪掉的東西不會留在提交紀錄裡。"""
    tree, branch = state.state_dir() / "records-backup", f"records-{_settings().name}"
    state.remove_tree(tree)
    tree.mkdir()
    try:
        skipped = settings_backup.save_records(tree)
        github.git("init", "-q", cwd=tree, check=True)
        github.git("add", "-A", cwd=tree, check=True)
        skipped += [f"{name}：被 git 的忽略規則擋掉" for name in _ignored(tree, ".")]
        note = f"有 {len(skipped)} {NOT_SAVED}：{'、'.join(skipped[:3])}。" if skipped else ""
        done = github.git("commit", "-q", "-m", f"紀錄（{_settings().name}）：只留最新一份", cwd=tree)
        if done.returncode != 0:
            raise BackupError(f"紀錄提交失敗：{done.stderr.strip()[-160:]}")
        trees = lambda name: github.git("rev-parse", "-q", "--verify", f"{name}^{{tree}}", cwd=tree).stdout.strip()
        if github.git("fetch", "-q", "--depth", "1", address(), branch, cwd=tree).returncode == 0 and trees("FETCH_HEAD") == trees("HEAD"):
            return note
        done = github.git("push", "-q", "--force", address(), f"HEAD:refs/heads/{branch}", cwd=tree)
        if done.returncode != 0:
            raise BackupError(f"人物和設定備份好了，但紀錄推不上 GitHub：{done.stderr.strip()[-160:]}")
        if github.git("fetch", "-q", "--depth", "1", address(), branch, cwd=tree).returncode != 0 or trees("FETCH_HEAD") != trees("HEAD"):
            raise BackupError("人物和設定備份好了，但紀錄從 GitHub 下載回來核對時不一樣，請再備份一次。")
        return note
    finally:
        state.remove_tree(tree)


def _restore_records(wanted: str) -> list[str]:
    tree = state.state_dir() / "records-backup"
    state.remove_tree(tree)
    try:
        # 沒有這個分支就是還沒備份過紀錄；連不連得上，前面對齊主分支時已經確認過
        if github.git("clone", "-q", "--depth", "1", "--branch", f"records-{settings_source(wanted).name}", address(), str(tree), cwd=tree.parent).returncode != 0:
            return []
        return settings_backup.restore_records(tree)
    finally:
        state.remove_tree(tree)


def _backup_once(characters_too: bool) -> tuple[str, str, dict[str, str]]:
    """回傳結果、沒推上去的原因，和這台有的每個檔案：備份裡的路徑 → 原檔的檢查碼。"""
    tree = _sync()
    now, base = status(), merge.read()
    names = [name for name in now["pending"] if characters_too or name == SETTINGS_NAME]
    shared = category_sync.take(tree, address())
    note = _left(now) if characters_too else ""
    sent: dict[str, str] = {}
    with _sending(tree, names):
        written = github.claim(tree)[1]
        texts = {f"settings/{_settings().name}/{name}": text for name, text in settings_backup.save(_settings()).items()}
        texts |= category_sync.put(tree, shared)
        sent |= {name: confirm.blob(text.encode("utf-8")) for name, text in texts.items()}
        written += ["settings/README.md", f"settings/{_settings().name}", *(name for name in texts if name == category_sync.SHARED)]
        for unit in _units() if characters_too else ():
            found = unit.compared(base)
            if not found.both:
                # 備份比較新的沒有蓋掉，本來就不一樣，不用核對
                ours = [name for name in unit.contents()[0] if name not in found.theirs]
                # 聲音沒換也重寫一次：Windows 寫的可能是 CRLF，代號一樣但檢查碼不同，核對會說不一樣
                _give(unit, sorted({*found.mine, *(name for name in ours if name == VOICE)}))
                place = unit.saved.relative_to(tree).as_posix()
                written.append(place)
                sent |= {f"{place}/{name}": confirm.blob(unit.read(name)) for name in ours}
        changed = _stage(tree, written)
        if lost := _ignored(tree, "."):
            raise BackupError(f"這些檔案被 git 的忽略規則擋掉，沒有備份：{'、'.join(lost[:3])}")
        result = note or "都已經備份過了，沒有新的變更。"
        if changed:
            if problem := _push(tree, f"備份：{'、'.join(names) or SETTINGS_NAME}"):
                return "", problem, {}
            result = f"已經備份到 GitHub：{'、'.join(names) or SETTINGS_NAME}。{note}"
    category_sync.agreed(shared)
    return result, "", sent


def _stage(tree: Path, written: list[str]) -> bool:
    """把這次寫的加進去，回傳有沒有要提交的。只加這幾個：同一個 repo 裡還有別台電腦的備份，也可能有程式，
    全部加的話，那些檔案在這份 clone 裡剛好不見了，就會跟著從 GitHub 上刪掉。"""
    if written:  # 一個都沒給的話，git 會全部加
        github.git("add", "-A", "--", *written, cwd=tree, check=True)
    return github.staged(tree)


def _push(tree: Path, message: str) -> str:
    """提交已經加進去的修改並推送，回傳沒推上去的原因。"""
    done = github.git("commit", "-q", "-m", message, cwd=tree)
    if done.returncode == 0:
        done = github.git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=tree)  # 推成功時 git 會自己更新 origin/main，不用再抓一次
    if done.returncode != 0:  # 沒推上去就不算備份：退回跟 GitHub 一樣，畫面才會繼續說還沒備份
        _align(tree)
        return done.stderr.strip() or "沒有說明原因"
    return ""


def sync_categories() -> None:
    """只同步 skill 的分類，其他的都不動。"""
    problem = ""
    try:
        with _lock():
            for _ in range(4):  # 另一台剛好先推就會被拒絕，對齊之後重新合併
                tree = _sync()
                shared = category_sync.take(tree, address())
                with _sending(tree, []):
                    problem = ""
                    if _stage(tree, [*category_sync.put(tree, shared)]):
                        _require_private(address())
                        problem = _push(tree, "同步 skill 分類")
                if not problem:
                    return category_sync.agreed(shared)
    except TimeoutError as error:
        raise BackupError("正在備份或還原角色，做完會再同步。") from error
    raise BackupError(f"推不上 GitHub：{problem[-160:]}")


def _left(now: dict) -> str:
    """沒有備份上去的，和原因。"""
    said = ""
    if now["newer"]:
        said += f"備份裡的「{'、'.join(now['newer'])}」比這台新，沒有蓋掉，按「從備份拿回來」換成新的。"
    if now["apart"]:
        said += f"「{'、'.join(item['name'] for item in now['apart'])}」兩台都改過，請選要用哪一個。"
    return said


def preview(wanted: str = "") -> dict:
    """拿回來的話會多出哪些角色、有沒有設定可以換。會連網路。wanted：從哪一台的備份，見 github.source()。"""
    try:
        with _lock():
            tree = _sync()
            saved = settings_source(wanted)
            differs = saved.is_dir() and not settings_backup.same(saved)
            now = status()
            return {"characters": now["missing"] + now["newer"], "settings": differs, "empty": not _saved() and not (tree / "settings").is_dir()}
    except TimeoutError as error:
        raise BackupError("另一個備份正在執行，稍後再試。") from error


def restore(settings_too: bool = False, wanted: str = "") -> str:
    """拿回這台沒有的角色、畫風規格和紀錄。已經有的，備份比較新才換（原本的另外留一份）；這台改過的不動，免得蓋掉剛調好的個性。

    settings_too：設定也換成備份裡的（原本的另外留一份）。剛裝好，或使用者說要拿回設定時才這樣做。
    wanted：設定和紀錄從哪一台的備份拿，見 github.source()。角色每台共用，不分。"""
    try:
        with _lock():
            tree = _sync()
            here, base, back, newer = _units(), merge.read(), [], []
            for key, path in _saved().items():
                if key in {unit.key for unit in here}:
                    continue
                _replace(path, characters.folder(key))
                (characters.folder(key) / VOICE).unlink(missing_ok=True)
                _pair(Unit(key, _name(path), characters.folder(key), path))
                back.append(_name(path))
            for unit in here:
                found = unit.compared(base)
                if found.theirs and not found.both:
                    _take(unit, found.theirs)
                    newer.append(unit.name)
            if not style.document() and _content(tree / STYLE):
                _replace(tree / STYLE, style.folder())
                back.append(STYLE_NAME)
            back += _restore_records(wanted)
            category_sync.take(tree, address())
            notes = []
            if settings_too:  # 放在角色後面：設定裡記著目前是哪個角色、每個角色配的聲音
                saved = settings_source(wanted)
                notes = settings_backup.restore(saved)
                if saved.is_dir():
                    back.append(SETTINGS_NAME)
            _agree()
            apart = "、".join(item["name"] for item in status()["apart"])
            _remember_time(tree)
    except TimeoutError as error:
        raise BackupError("另一個備份正在執行，稍後再試。") from error
    avatar.reload()
    said = [f"拿回來了：{'、'.join(back)}"] if back else []
    if newer:
        said.append(f"換成備份裡比較新的：{'、'.join(newer)}（原本的另外留了一份）")
    if apart:
        said.append(f"「{apart}」兩台都改過，沒有動，請選要用哪一個")
    return "。".join([*(said or ["備份裡的這台都有了"]), *notes]).rstrip("。") + "。"


def _remember_time(tree: Path) -> None:
    """剛裝好的電腦沒有「上次備份」的紀錄，用備份裡最近一次的時間。"""
    path = state.state_dir() / "character-backup.json"
    when = github.git("log", "-1", "--format=%ct", "--", ".", cwd=tree).stdout.strip()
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
