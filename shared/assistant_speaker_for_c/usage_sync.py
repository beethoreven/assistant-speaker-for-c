"""用量在使用者的幾台電腦之間同步：官方百分比是整個帳號的，少了別台的用量，就會全部算到這台的對話頭上。

- 每台整理自己的一份 token/usage.json：每個對話的標題、專案名稱、每 10 分鐘用了多少，加上收到的官方百分比。沒有對話內容。
  跟上一份合併，所以對話紀錄被 Claude Code 清掉之後，這裡還在。
- 放在備份的私人 repo 的 refs/usage/<這台的代號>：不是分支，一般的 fetch 不會抓到；只留最新一份，每台只寫自己的。
- 每小時的半點檢查一次，有新用量才上傳，不然不連網路。失敗就等下一個半點：每次都是整份，成功一次就全部補齊。
- 打開「用量」頁時下載別台的，拿不到就用上次的。全程不呼叫 Claude。
"""

from __future__ import annotations

import json
import shutil
import threading
import time
from pathlib import Path

from assistant_speaker_for_c import features, github, state, token_usage as tu

FORMAT = 1
KEEP_SECONDS = 31 * 86400
SLICE = 600  # 秒。5 小時和每週的窗口都從整 10 分鐘開始，一格不會跨到兩個窗口
REFS = "refs/usage"
FILE = "usage.json"
FRESH = 60  # 秒。剛下載過就不再下載
PAGE_WAIT = 8  # 秒。打開用量頁時最多等這麼久，還沒好就先用上次的
TOO_BIG = 20_000_000
LABELS = {"mac": "Mac", "windows": "Windows"}
_job = {"running": False, "tried": 0.0, "problem": ""}
_guard = threading.Lock()


def _folder() -> Path:
    return state.state_dir() / "token"


def _mine() -> Path:
    return _folder() / FILE


def _others() -> Path:
    return _folder() / "others"


def enabled() -> bool:
    return features.enabled("usage_sync") and github.place() is not None and shutil.which("git") is not None


# ---- 一台的用量：對話 ⇄ 檔案 ----

def _pack(session: dict, oldest: float) -> dict:
    slices: dict[tuple, tuple[float, tu.Usage]] = {}
    for call, sub in session["calls"]:
        if call.time < oldest:
            continue
        key = (int(call.time // SLICE), bool(sub), call.recording)
        moment, usage = slices.get(key, (0.0, tu.Usage()))
        usage.add(call.usage)
        slices[key] = (max(moment, call.time), usage)
    return {
        "id": session["id"], "project": Path(session["folder"]).name, "title": session["title"],
        "calls": [[round(moment, 3), sub, recording, [round(getattr(usage, n), 6) for n in tu.NUMBERS],
                   {k: round(v, 6) for k, v in usage.models.items()}, usage.unknown]
                  for (_, sub, recording), (moment, usage) in sorted(slices.items())],
    }


def _unpack(data: dict, machine: str, label: str) -> list[dict]:
    """檔案 → Ledger 的 sessions。machine 空的就是這台自己的。格式不對就拋 ValueError。"""
    try:
        sessions = []
        for one in data["sessions"]:
            calls = []
            for moment, sub, recording, numbers, models, unknown in one["calls"]:
                usage = tu.Usage(**dict(zip(tu.NUMBERS, map(float, numbers), strict=True)),
                                 models={str(k): float(v) for k, v in models.items()}, unknown={str(k): int(v) for k, v in unknown.items()})
                for name in tu.NUMBERS:
                    if name in tu.COUNTS:
                        setattr(usage, name, int(getattr(usage, name)))
                calls.append((tu.Call(f"{machine}/{one['id']}/{len(calls)}", float(moment), usage, bool(recording)), bool(sub)))
            sessions.append({"id": str(one["id"]), "folder": str(one["project"]), "title": str(one["title"]), "calls": calls, "machine": label})
        return sessions
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"看不懂的用量檔：{error}") from None


def _read(path: Path) -> dict:
    """讀不懂的當成沒有：別台可能是比較新的版本。"""
    try:
        data = json.loads(state.read_text(path))
    except (FileNotFoundError, ValueError):
        return {}
    return data if isinstance(data, dict) and data.get("format") == FORMAT else {}


def _all() -> list[tuple[dict, str, str]]:
    """每一份：（內容, 代號, 名稱）。這台自己的代號和名稱是空的。"""
    found = [(_read(_mine()), "", "")]
    if enabled():
        me = github.machine()["id"]
        for path in sorted(_others().glob("*.json")):
            if path.stem != me and (data := _read(path)):
                found.append((data, path.stem, str(data.get("name") or "另一台")))
    return found


def sessions() -> list[dict]:
    """對話紀錄以外的對話：別台的，和這台已經被清掉的。"""
    oldest, result = time.time() - KEEP_SECONDS, []
    for data, machine, label in _all():
        try:
            result += [s for s in _unpack(data, machine, label) if any(c.time >= oldest for c, _ in s["calls"])] if data else []
        except ValueError as error:
            state.log_error("usage-sync", error)
    return result


def observations() -> list[dict]:
    """別台收到的官方百分比。"""
    return [one for data, machine, _ in _all() if machine for one in data.get("observations", []) if isinstance(one, dict) and _valid(one)]


def _valid(one: dict) -> bool:
    try:
        tu.parse_time(one["time"])
        for kind in tu.KINDS:
            if one.get(kind):
                tu.window_key(one[kind]["resets_at"])
                float(one[kind]["percent"])
        return True
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def machines() -> list[dict]:
    """有資料的別台電腦：名稱，和最後一次用量的時間。"""
    found = []
    for data, machine, label in _all():
        times = [call[0] for one in data.get("sessions", []) for call in one["calls"]] if machine else []
        if times:
            found.append({"name": label, "last": max(times)})
    return found


def save(book, observed: list[dict]) -> bool:
    """整理這台的那一份。回傳跟上次比有沒有變。要拿著 token.lock 叫。book 裡已經含有上一份的舊對話，所以寫出來就是合併過的。"""
    from assistant_speaker_for_c.backup import find_secret

    oldest = time.time() - KEEP_SECONDS
    packed = [one for s in book.sessions if not s["machine"] and (one := _pack(s, oldest))["calls"]]
    for one in packed:
        if find_secret(one["title"]):
            one["title"] = ""
    data = {"format": FORMAT, "name": LABELS[state.platform_name()], "sessions": sorted(packed, key=lambda s: s["id"]),
            "observations": [o for o in observed if tu.parse_time(o["time"]).timestamp() >= oldest]}
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    try:
        if state.read_text(_mine()) == text:
            return False
    except FileNotFoundError:
        pass
    state.write_atomic(_mine(), text)
    return True


# ---- 上傳與下載 ----

def _store() -> Path:
    store = state.state_dir() / "usage-sync"
    if not (store / "HEAD").is_file():
        if store.exists():
            state.remove_tree(store)
        store.mkdir()
        github.git("init", "-q", "--bare", cwd=store, check=True)
        github.git("config", "gc.pruneExpire", "now", cwd=store, check=True)  # 每次都是整份換掉，舊的沒有用
        github.git("config", "gc.auto", "200", cwd=store, check=True)
    github.clear_stale_locks(store)
    return store


def push() -> None:
    """要拿著 usage-sync.lock 叫。"""
    url, store = github.place()["url"], _store()
    github.require_private(url)
    content = github.git("hash-object", "-w", "--no-filters", str(_mine()), cwd=store, check=True).stdout.strip()
    tree = github.git("mktree", "-z", cwd=store, check=True, text=f"100644 blob {content}\t{FILE}\0").stdout.strip()
    commit = github.git("commit-tree", "-m", "用量", tree, cwd=store, check=True).stdout.strip()
    github.git("push", "-q", url, f"+{commit}:{REFS}/{github.machine()['id']}", cwd=store, check=True)
    state.write_atomic(_folder() / "usage-pushed.txt", f"{content} {url}\n")


def _pushed() -> bool:
    """現在這一份是不是已經上傳過了。不連網路。"""
    import hashlib

    try:
        body = _mine().read_bytes()
        said = state.read_text(_folder() / "usage-pushed.txt").split()
    except FileNotFoundError:
        return not _mine().exists()
    return said == [hashlib.sha1(b"blob %d\0" % len(body) + body).hexdigest(), github.place()["url"]]


def pull() -> None:
    """下載別台的。要拿著 usage-sync.lock 叫。"""
    url, store, folder = github.place()["url"], _store(), _others()
    github.git("fetch", "-q", "--no-tags", "--prune", "--depth", "1", url, f"+{REFS}/*:{REFS}/*", cwd=store, check=True)
    folder.mkdir(parents=True, exist_ok=True)
    found = set()
    for name in github.git("for-each-ref", "--format=%(refname)", REFS, cwd=store, check=True).stdout.split():
        machine = name.rsplit("/", 1)[-1]
        if machine == github.machine()["id"] or not machine.isalnum():
            continue
        found.add(machine)
        size = github.git("cat-file", "-s", f"{name}:{FILE}", cwd=store)
        if size.returncode == 0 and int(size.stdout) < TOO_BIG:
            text = github.git("cat-file", "blob", f"{name}:{FILE}", cwd=store, check=True).stdout
            state.write_atomic(folder / f"{machine}.json", text)
    for path in folder.glob("*.json"):  # 換了備份的位置，或那一台的已經刪掉
        if path.stem not in found:
            path.unlink(missing_ok=True)


def hourly() -> None:
    """每小時的半點叫一次：整理這台的用量，有新的才上傳。"""
    from assistant_speaker_for_c import tokenctl

    if not features.enabled("usage"):
        return
    with state.FileLock("token.lock", wait=60):
        tokenctl.save_usage()
    if not enabled() or _pushed():
        return
    _try(push)
    if not _job["problem"]:
        features.mark_run("usage_sync")


def _try(work) -> None:
    problem = ""
    try:
        with state.FileLock("usage-sync.lock", wait=30), github.transfer_budget():
            try:
                work()
            except github.GitHubError:
                store = state.state_dir() / "usage-sync"
                if (store / "HEAD").is_file() and github.broken(store):
                    state.remove_tree(store)  # 斷電時寫壞的，下次重新建一個
                raise
    except (github.GitHubError, TimeoutError) as error:  # 沒有網路很平常，下次再試
        problem = str(error)
    except Exception as error:
        state.log_error("usage-sync", error)
        problem = str(error) or "同步失敗"
    _job["problem"] = problem


def refresh() -> None:
    """打開用量頁時叫：下載別台的，最多等 PAGE_WAIT 秒。"""
    if not enabled():
        return
    with _guard:
        if not _job["running"] and time.time() - _job["tried"] >= FRESH:
            _job.update(running=True, tried=time.time())
            threading.Thread(target=_pull, daemon=True, name="usage-sync").start()
    until = time.monotonic() + PAGE_WAIT
    while _job["running"] and time.monotonic() < until:
        time.sleep(0.05)


def _pull() -> None:
    try:
        _try(pull)
    finally:
        _job["running"] = False


def status() -> dict:
    """給用量頁：on 有沒有在同步；problem 這次沒拿到的原因；machines 有哪幾台。"""
    return {"on": enabled(), "problem": _job["problem"] if enabled() else "", "machines": machines()}
