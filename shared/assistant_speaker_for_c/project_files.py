"""沒有用 git 的專案：整個資料夾的檔案備份到 GitHub，也能整個拿回來。

有用 git 的專案，檔案在它自己的 repo 裡；沒有用 git 的，檔案只有這台電腦有，電腦壞了就沒了。

- 放在備份的同一個 repo，但不在分支上，是自己的 ref（refs/files/<平台>/<專案>）：可能有好幾 GB，
  放在分支上的話，每一次下載那個 repo 都會跟著下載。
- 本機在狀態資料夾的 files-backup/ 有一份 git 的物件。改過的檔案先寫到另外的地方（new/）再推上去，
  然後從 GitHub 下載到這一份、逐檔比對檢查碼：下載回來的是真的，不是拿剛寫的跟自己比。
- 一次最多傳 BATCH，傳完一批就算數：中斷了，下次從還沒傳的接著做。
- 有沒有改過看檔案的大小和時間（清單在 <專案>.json），不用每次讀完整個專案。
- 疑似金鑰的檔案、太大的檔案、連結不備份，會列出來。
"""

from __future__ import annotations

import json
import os
import subprocess
import urllib.parse
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from assistant_speaker_for_c import confirm, github, state

FOLDER = "files-backup"
LISTING = "FILES.json"  # 專案備份資料夾裡的清單，還原前不用下載整份就知道有什麼
BATCH = 150_000_000
TOO_BIG = 90_000_000  # GitHub 單一檔案上限是 100 MB
TOTAL = 5_000_000_000  # GitHub 建議一個 repo 不超過 5 GB
SHOWN = 20  # 畫面上最多列幾個改過的
# 可以重新產生或重新安裝的
REGENERATED = {".git", "node_modules", "__pycache__", ".venv", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".dart_tool", ".gradle", "Pods"}
PLAIN, EXECUTABLE = "100644", "100755"

progress: dict = {"name": "", "done": 0, "total": 0}  # 正在傳哪個專案、傳了多少位元組，給畫面看


@dataclass(frozen=True)
class Found:
    path: Path
    size: int
    changed: int
    mode: str


def wanted(project: Path) -> bool:
    """沒有用 git 的專案才要。只看專案自己：家目錄剛好是 repo 的人，專案並不在那裡面。"""
    return not (project / ".git").exists()


# ---- 這台有的 ----

def scan(project: Path) -> tuple[dict[str, Found], dict[str, str]]:
    """要備份的檔案：相對路徑 → 檔案；以及看檔名、大小就知道不備份的和原因。不讀內容。"""
    from assistant_speaker_for_c.backup import _SECRET_FILE, _executable, _is_link, _long

    top = _long(project)
    found: dict[str, Found] = {}
    refused: dict[str, str] = {}
    for root, dirs, names in os.walk(top):
        here = Path(root)
        keep = []
        for name in sorted(dirs):
            path = here / name
            rel = path.relative_to(top)
            if name in REGENERATED or (path / "pyvenv.cfg").is_file() or state.is_off_limits(project / rel):
                continue
            if _is_link(path):
                refused[rel.as_posix()] = "是連結"
            else:
                keep.append(name)
        dirs[:] = keep
        for name in names:
            path = here / name
            rel = path.relative_to(top).as_posix()
            if name in (".DS_Store", ".git") or name.endswith(".pyc"):
                continue
            if _is_link(path):
                refused[rel] = "是連結"
            elif rel.endswith(".claude/settings.local.json"):
                refused[rel] = "只給那台電腦用的設定"
            elif _SECRET_FILE.match(name):
                refused[rel] = "檔名看起來是金鑰或環境變數檔"
            elif "\n" in rel or "\r" in rel or rel.startswith('"'):
                refused[rel.replace("\n", " ").replace("\r", " ")] = "檔名有特殊符號"
            else:
                try:
                    info = path.stat()
                except FileNotFoundError:  # 剛好被刪掉
                    continue
                if info.st_size > TOO_BIG:
                    refused[rel] = f"太大（{amount(info.st_size)}）"
                elif path.is_file():
                    found[rel] = Found(project / rel, info.st_size, info.st_mtime_ns, EXECUTABLE if _executable(path) else PLAIN)
    return found, refused


def amount(size: float) -> str:
    return f"{size / 1e9:.1f} GB" if size >= 1e9 else f"{max(size / 1e6, 0.1):.1f} MB"


def _slug(name: str) -> str:
    """專案名稱換成 ref 和檔名都能用的。"""
    return urllib.parse.quote(name, safe="").replace(".", "%2E").replace("~", "%7E")


def ref(slot: str, name: str) -> str:
    return f"refs/files/{slot}/{_slug(name)}"


def _root() -> Path:
    folder = state.state_dir() / FOLDER
    folder.mkdir(exist_ok=True)
    return folder


def _known(name: str) -> dict:
    """上次備份完的樣子：url、files（相對路徑 → 大小、時間、檢查碼、模式）、refused（讀了內容才知道不備份的 → 大小、時間、原因）。"""
    try:
        data = json.loads(state.read_text(_root() / f"{_slug(name)}.json"))
        if data["url"] == _address() and isinstance(data["files"], dict) and isinstance(data["refused"], dict):
            return data
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        pass
    return {"files": {}, "refused": {}}


def _address() -> str:
    return (github.place() or {}).get("url", "")


def changes(project: Path) -> list[str]:
    """跟上次備份比，改過的檔案。只看大小和時間，不讀內容。太多時只列前面幾個。"""
    found, _ = scan(project)
    known = _known(project.name)
    before = {**known["files"], **known["refused"]}
    changed = sorted([rel for rel, one in found.items() if rel not in before or before[rel][:2] != [one.size, one.changed]] + [rel for rel in before if rel not in found])
    return changed if len(changed) <= SHOWN else [*changed[:SHOWN], f"…等 {len(changed)} 個"]


# ---- 備份 ----

def _start() -> Path:
    store = _root() / "objects.git"
    if not (store / "HEAD").is_file():
        state.remove_tree(store)
        store.mkdir()
        github.git("init", "-q", "--bare", cwd=store, check=True)
        for key, value in (("gc.auto", "0"), ("maintenance.auto", "false"), ("pack.window", "0"), ("core.compression", "1")):  # 大多是圖和影片，壓不小，只會慢
            github.git("config", key, value, cwd=store, check=True)
    return store


def _download(store: Path, url: str, name: str) -> bool:
    """GitHub 上的拿到本機這一份。GitHub 上沒有就是 False。"""
    there = github.git("ls-remote", url, name, cwd=store, check=True).stdout.strip()
    if not there:
        github.git("update-ref", "-d", name, cwd=store)
        return False
    github.git("fetch", "-q", "--no-tags", "--depth", "1", url, f"+{name}:{name}", cwd=store, check=True)
    return True


def _tree(store: Path, name: str) -> dict[str, tuple[str, str]]:
    """相對路徑 → （模式, 檢查碼）。"""
    listed = github.git("ls-tree", "-r", "-z", name, cwd=store, check=True).stdout
    rows = (line.split("\t", 1) for line in listed.split("\0") if line)
    return {path: (head.split()[0], head.split()[2]) for head, path in rows}


def _read(one: Found) -> tuple[str, str]:
    """（檢查碼, 不能備份的原因）。"""
    from assistant_speaker_for_c.backup import _long, find_secret

    content = _long(one.path).read_bytes()
    try:
        secret = b"\0" not in content[:8000] and find_secret(content.decode("utf-8"))
    except UnicodeDecodeError:
        secret = False
    return confirm.blob(content), "看起來含有金鑰或權杖" if secret else ""


def backup(project: Path, slot: str) -> dict:
    """回傳 count、bytes、changed（這次有沒有傳東西）、files（給 LISTING）、refused（沒有備份的 → 原因）。失敗就拋 GitHubError。

    呼叫之前要確認過那個 repo 是私人的。"""
    url, name = _address(), ref(slot, project.name)
    with state.FileLock("files-backup.lock", wait=5):
        try:
            return _backup(project, url, name)
        finally:
            progress.update(name="", done=0, total=0)


def _backup(project: Path, url: str, name: str) -> dict:
    found, refused = scan(project)
    if (total := sum(one.size for one in found.values())) > TOTAL:
        raise github.GitHubError(f"這個專案沒有用 git，檔案一共 {amount(total)}，超過可以放的 {amount(TOTAL)}，檔案沒有備份")
    store = _start()
    github.clear_stale_locks(store)
    try:
        saved = _tree(store, name) if _download(store, url, name) else {}
    except github.GitHubError:
        if not github.broken(store):
            raise
        state.remove_tree(store)
        store = _start()
        saved = _tree(store, name) if _download(store, url, name) else {}
    known = _known(project.name)
    files, unread, sending = {}, {}, {}
    for rel, one in found.items():
        stamp = [one.size, one.changed]
        if (before := known["refused"].get(rel)) and before[:2] == stamp:
            unread[rel] = before
            continue
        before = known["files"].get(rel)
        if before and before[:2] == stamp and saved.get(rel, ("", ""))[1] == before[2]:
            files[rel] = [*stamp, before[2], one.mode]
            continue
        try:
            content, why = _read(one)
        except FileNotFoundError:
            continue
        except PermissionError:
            refused[rel] = "讀不到，或正被別的程式使用"
            continue
        if why:
            unread[rel] = [*stamp, why]
            continue
        files[rel] = [*stamp, content, one.mode]
        if saved.get(rel, ("", ""))[1] != content:
            sending[rel] = one
    goal = {rel: (one[3], one[2]) for rel, one in files.items()}
    changed = goal != saved
    if changed:
        progress.update(name=project.name, done=0, total=sum(one.size for one in sending.values()))
        for batch in _batches(sending):
            last = batch[-1] == next(reversed(sending), None) if batch else True
            now = goal if last else saved | {rel: goal[rel] for rel in batch}
            saved = _send(store, url, name, now, {rel: (sending[rel].path, goal[rel][1]) for rel in batch})
            progress["done"] += sum(sending[rel].size for rel in batch)
    _write_known(project.name, files, unread)
    return {"count": len(files), "bytes": sum(one[0] for one in files.values()), "changed": changed, "sent": sum(one.size for one in sending.values()),
            "files": {rel: [one[0], one[2]] for rel, one in sorted(files.items())},
            "refused": dict(sorted((refused | {rel: one[2] for rel, one in unread.items()}).items()))}


def _batches(sending: dict[str, Found]) -> list[list[str]]:
    """至少有一批：只刪掉檔案時，沒有要傳的也要推一次。"""
    batches, size = [[]], 0
    for rel, one in sending.items():
        if batches[-1] and size + one.size > BATCH:
            batches.append([])
            size = 0
        batches[-1].append(rel)
        size += one.size
    return batches


def _send(store: Path, url: str, name: str, goal: dict[str, tuple[str, str]], fresh: dict[str, tuple[Path, str]]) -> dict[str, tuple[str, str]]:
    """把 fresh 的內容和 goal 這份清單推上去，再下載回來比對。回傳 GitHub 上的樣子。"""
    new = store / "new"
    state.remove_tree(new)
    new.mkdir()
    apart = {"GIT_OBJECT_DIRECTORY": str(new), "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(store / "objects"), "GIT_INDEX_FILE": str(new / "index")}

    def git(*args: str, text: str | None = None) -> str:
        return github.git(*args, cwd=store, check=True, text=text, env=apart, timeout=github.TRANSFER_TIMEOUT).stdout

    try:
        if fresh:
            written = git("hash-object", "-w", "--no-filters", "--stdin-paths", text="".join(f"{path}\n" for path, _ in fresh.values())).split()
            if written != [content for _, content in fresh.values()]:
                raise github.GitHubError("備份到一半，有檔案又改了。請再備份一次。")
        git("update-index", "-z", "--add", "--index-info", text="".join(f"{mode} {content}\t{path}\0" for path, (mode, content) in goal.items()))
        before = github.git("rev-parse", "-q", "--verify", name, cwd=store).stdout.strip()
        commit = git("commit-tree", "-m", "專案檔案備份", *(["-p", before] if before else []), git("write-tree").strip()).strip()
        git("push", "-q", url, f"{commit}:{name}")
    finally:
        state.remove_tree(new)
    github.git("fetch", "-q", "--no-tags", url, f"+{name}:{name}", cwd=store, check=True)
    there = _tree(store, name)
    if there != goal:
        wrong = [path for path in sorted(goal.keys() | there.keys()) if goal.get(path) != there.get(path)]
        raise github.GitHubError(f"從 GitHub 下載回來核對，有 {len(wrong)} 個檔案跟這台不一樣：{'、'.join(wrong[:5])}。請再備份一次。")
    return there


# ---- 拿回來 ----

def listing(folder: Path) -> dict | None:
    """專案備份資料夾裡的清單；那個專案沒有整個備份就是 None。"""
    try:
        data = json.loads((folder / LISTING).read_text(encoding="utf-8"))
        return data if isinstance(data["files"], dict) else None
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        return None


def place(project: Path, rel: str) -> Path | None:
    """這個檔案要放在哪裡；會跑到專案外面的是 None。"""
    parts = PurePosixPath(rel).parts
    if not parts or rel.startswith("/") or ".." in parts or ".git" in (part.lower() for part in parts) or (state.IS_WINDOWS and any(set(part) & set('\\:*?"<>|') for part in parts)):
        return None
    target = project.joinpath(*parts)
    return target if target.parent.resolve().is_relative_to(project.resolve()) else None


def absent(project: Path, files: dict[str, list]) -> list[str]:
    """清單上有、這台沒有的。"""
    return [rel for rel in files if (target := place(project, rel)) and not _here(target)]


def _here(target: Path) -> bool:
    from assistant_speaker_for_c.backup import _long

    return _long(target).exists() or target.is_symlink()


def restore(project: Path, slot: str) -> tuple[int, list[str]]:
    """補上這台沒有的檔案，已經有的一律不動。回傳補了幾個，和沒辦法放的。"""
    from assistant_speaker_for_c import backup
    from assistant_speaker_for_c.backup import _long

    name = ref(slot, project.name)
    with state.FileLock("files-backup.lock", wait=5):
        store = _start()
        if not _download(store, _address(), name):
            raise github.GitHubError(f"備份裡沒有 {project.name} 的檔案")
        tree, refused, todo = _tree(store, name), [], []
        for rel, (mode, content) in tree.items():
            target = place(project, rel)
            if target is None or mode not in (PLAIN, EXECUTABLE):
                refused.append(rel)
            elif not _here(target):
                todo.append((rel, target, mode, content))
        hidden = {"creationflags": subprocess.CREATE_NO_WINDOW} if state.IS_WINDOWS else {}
        with subprocess.Popen(["git", "-C", str(store), "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, **hidden) as reader:
            for rel, target, mode, content in todo:
                reader.stdin.write(f"{content}\n".encode())
                reader.stdin.flush()
                head = reader.stdout.readline().split()
                if len(head) != 3:
                    raise github.GitHubError(f"{rel} 讀不出來，請再試一次")
                data = reader.stdout.read(int(head[2]) + 1)[:-1]
                try:
                    _long(target.parent).mkdir(parents=True, exist_ok=True)
                    with open(_long(target), "xb") as fh:
                        fh.write(data)
                except OSError as error:  # 只少這一個，後面的照樣放
                    state.log_error("project_files.restore", error)
                    refused.append(rel)
                    continue
                if mode == EXECUTABLE and not state.IS_WINDOWS:
                    target.chmod(0o755)
            reader.stdin.close()
        if slot == github.slot(backup.output_root()):  # 別台電腦的備份，不算這台備份過
            _remember(project, tree, {one[0] for one in todo} - set(refused))
    return len(todo) - len([rel for rel in refused if rel in {one[0] for one in todo}]), refused


def _remember(project: Path, tree: dict[str, tuple[str, str]], written: set[str]) -> None:
    """拿回來的跟備份一樣，記成備份過了：檔案時間變了，不記的話會一直說有改動。本來就在的，讀了內容一樣才算。"""
    from assistant_speaker_for_c.backup import _long

    known, files = _known(project.name), {}
    for rel, (mode, content) in tree.items():
        try:
            path = _long(place(project, rel) or project / rel)
            info = path.stat()
            stamp = [info.st_size, info.st_mtime_ns]
            if rel in written or known["files"].get(rel, [])[:3] == [*stamp, content] or confirm.blob(path.read_bytes()) == content:
                files[rel] = [*stamp, content, mode]
        except OSError:  # 沒有放回來的
            continue
    _write_known(project.name, files, known["refused"])


def _write_known(name: str, files: dict, refused: dict) -> None:
    state.write_atomic(_root() / f"{_slug(name)}.json", json.dumps({"url": _address(), "files": files, "refused": refused}, ensure_ascii=False))
