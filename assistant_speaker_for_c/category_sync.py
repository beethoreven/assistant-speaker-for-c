"""skill 的分類在使用者的幾台電腦之間自動同步，放在放人物的私人 repo 的 shared/ 裡。

- 逐個 skill 比：記住上次跟備份一致時的樣子（狀態資料夾的 category-sync.json），哪一邊跟它不一樣就是哪一邊改的。
  兩台各改不同的 skill 會合在一起；同一個 skill 兩邊放得不一樣就兩邊都不動，請使用者選。
- 這台沒有分類檔，畫面上是預設的分類，不算使用者改的，不會送出去。備份裡沒有共用的那份，也不當成全部刪掉。
- 這台沒裝的 skill 照樣留在分類裡：每台裝的本來就不一樣。
- 改完分類、打開 Skill 頁時在背景做，畫面不等網路；背景工作（每 6 小時）只補上次沒做成、或還沒送出去的，見 check()。
  跟著總開關的「備份」，也要選好備份的位置。
"""

from __future__ import annotations

import json
import shutil
import threading
import time
from pathlib import Path

from assistant_speaker_for_c import features, github, skills, state

FILE = "category-sync.json"
SHARED = f"shared/{skills.CATEGORIES_FILE}"
NEWS_MAX = 8
Tree = dict[str, dict[str, list[str]]]
Place = tuple[str, str] | None  # （大分類, 細分），None 是未分類
DOUBT = ("", "")  # 不確定原本放在哪。跟哪一邊都不一樣，兩邊不同就會請使用者選


# ---- 合併 ----

def places(tree: Tree) -> dict[str, tuple[str, str]]:
    found: dict[str, tuple[str, str]] = {}
    for group, subs in tree.items():
        for sub, names in subs.items():
            for name in names:
                found.setdefault(name, (group, sub))
    return found


def merge(base: Tree | None, mine: Tree, theirs: Tree, was: dict[str, Place] | None = None, untouched: Tree | None = None) -> tuple[Tree, Tree, dict[str, Place]]:
    """回傳（這台的新樣子, 共用的新樣子, 兩邊不一樣要使用者選的 skill 原本放在哪）。

    base：上次一致時的樣子，沒有就是 None。was：還沒選的 skill，在 base 之前放在哪。
    untouched：沒有 base 時，使用者動手之前的樣子。還跟它一樣的不算這台放的，順序照共用的。"""
    start, first = (untouched or {}, True) if base is None else (base, False)
    before = {**places(start), **(was or {})}
    here, there = places(mine), places(theirs)
    local, shared, apart = {}, {}, {}
    for name in dict.fromkeys([*here, *there]):
        old, now, other = before.get(name), here.get(name), there.get(name)
        if now == other or now == old:
            local[name] = shared[name] = other
        elif other == old:
            local[name] = shared[name] = now
        else:
            local[name], shared[name], apart[name] = now, other, old
    return _build(start, first, mine, theirs, local), _build(start, first, mine, theirs, shared), apart


def _build(old: Tree, first: bool, mine: Tree, theirs: Tree, place: dict[str, Place]) -> Tree:
    used = {where for where in place.values() if where}
    result: Tree = {}
    for group in _order(list(old), list(mine), list(theirs), first, {group for group, _ in used}):
        trees = [tree.get(group, {}) for tree in (old, mine, theirs)]
        result[group] = {}
        for sub in _order(*map(list, trees), first, {sub for name, sub in used if name == group}):
            members = {name for name, where in place.items() if where == (group, sub)}
            names = _order(*(tree.get(sub, []) for tree in trees), first, members)
            result[group][sub] = [name for name in names if name in members]
    return result


def _order(base: list[str], mine: list[str], theirs: list[str], first: bool, needed: set[str]) -> list[str]:
    """要留下的名稱和順序。這台沒動過就照共用的；needed 是有 skill 在裡面，一定要留的。"""
    lead, rest = (theirs, mine) if first or mine == base else (mine, theirs)
    kept = [name for name in dict.fromkeys([*lead, *rest]) if name in needed or (name in mine and name in theirs) or name not in base]
    return kept + sorted(needed - set(kept))


def _changes(before: Tree | None, after: Tree) -> list[str]:
    """這台的分類被另一台的修改換了哪些，寫給使用者看。"""
    if before is None:
        return ["這台還沒有自己的分類，用了你另一台電腦的"]
    old, new = places(before), places(after)
    moved: dict[str, list[str]] = {}
    for name in dict.fromkeys([*old, *new]):
        if old.get(name) != new.get(name):
            moved.setdefault(_said(new.get(name)), []).append(name)
    if not moved:
        return ["分類的名稱或順序換了"]
    return [f"{'、'.join(names[:5])}{f' 等 {len(names)} 個' if len(names) > 5 else ' '}放到「{where}」" for where, names in moved.items()]


def _said(place: Place) -> str:
    return place[1] if place else skills.UNSORTED


# ---- 這台記住的 ----

def _read() -> dict:
    try:
        data = json.loads(state.read_text(state.state_dir() / FILE))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def _write(data: dict) -> None:
    state.write_atomic(state.state_dir() / FILE, json.dumps(data, ensure_ascii=False, indent=1))


def _place(value) -> Place:
    return (str(value[0]), str(value[1])) if value else None


def _was(data: dict) -> dict[str, Place]:
    return {name: _place(item["was"]) for name, item in data.get("apart", {}).items()}


def _tree(path: Path) -> Tree | None:
    try:
        return skills.parse(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, AttributeError, TypeError):
        return None


# ---- 跟備份合在一起。呼叫的人要先讓 clone 對齊 GitHub ----

def take(clone: Path, url: str) -> Tree | None:
    """把另一台的修改放進這台，回傳共用的那份應該變成什麼樣子；兩邊都沒有自己的分類就是 None。"""
    with skills.lock():
        mine, theirs, data = skills.own_categories(), _tree(clone / SHARED), _read()
        if data.get("address") != url:  # 換了備份的地方，以前的比對沒有意義
            data = {"address": url, "news": data.get("news")}
        if theirs is None:
            data.pop("data", None)
            if mine is None:  # 以前的版本每台各存一份：先用同一種系統的
                old = sorted(clone.glob(f"settings/*/{skills.CATEGORIES_FILE}"), key=lambda path: path.parent.name != state.platform_name())
                mine = next((tree for path in old if (tree := _tree(path)) is not None), None)
                if mine is None:
                    return None
                _tell(data, _changes(None, mine))
                skills.write_categories(mine)
            data["apart"] = {}
            _write(data)
            return mine
        if mine is None:
            local, shared, apart = theirs, theirs, {}
        else:
            was, untouched = _was(data), skills.DEFAULT_CATEGORIES
            if "data" in data and data["data"] is None:  # 見 forget()。放回預設的位置、改成未分類，也可能是這台剛改的
                was, untouched = dict.fromkeys([*places(mine), *places(theirs)], DOUBT) | was, None
            local, shared, apart = merge(data.get("data"), mine, theirs, was, untouched)
            if apart and places(shared) == places(theirs):  # 還沒選之前只差順序就不送：兩台排的不一樣，會一直互相改回來
                shared = theirs
        if local != mine:
            _tell(data, _changes(mine, local))
            skills.write_categories(local)
        here, there = places(local), places(theirs)
        data["data"] = theirs
        data["apart"] = {name: {"was": old, "here": here.get(name), "there": there.get(name)} for name, old in apart.items()}
        _write(data)
        return shared


def _tell(data: dict, changes: list[str]) -> None:
    """還沒看過的接在一起。"""
    seen = (data.get("news") or {}).get("changes", [])
    data["news"] = {"changes": list(dict.fromkeys([*seen, *changes]))[-NEWS_MAX:], "time": time.time()}


def put(clone: Path, shared: Tree | None) -> None:
    """把共用的那份寫進 clone，由呼叫的人提交、推送。"""
    if shared is None:
        return
    path = clone / SHARED
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(skills.dump(shared), encoding="utf-8", newline="\n")


def agreed(shared: Tree | None) -> None:
    """GitHub 上已經是這個樣子了。"""
    with skills.lock():
        data = _read()
        if shared is not None:
            data["data"] = shared
        data.pop("failed", None)
        _write({**data, "time": time.time()})


def forget() -> None:
    """上次一致時的樣子不能信了：兩邊不一樣的，下次同步請使用者選。"""
    with skills.lock():
        data = _read()
        if "data" in data:
            _write({**data, "data": None})


def sync() -> None:
    from assistant_speaker_for_c.modeling import vault

    try:
        vault.sync_categories()
    except Exception:
        with skills.lock():  # 記在檔案裡：重新開機之後，check() 還是要知道
            _write({**_read(), "failed": True})
        raise


# ---- 使用者做的事 ----

def seen() -> None:
    with skills.lock():
        _write({**_read(), "news": None})


def choose(skill: str, use: str) -> None:
    """兩台放得不一樣的 skill 要用哪一邊的：here 是這台的，there 是另一台的。"""
    with skills.lock():
        data = _read()
        item = data.get("apart", {}).get(skill)
        if not item or use not in ("here", "there"):
            raise ValueError("這個 skill 已經不用選了。")
        if use == "there":  # 要在拿掉待選之前：這一步失敗時還留著，不會變成選了這台的
            skills.put(skill, _place(item["there"]))
        del data["apart"][skill]  # 另一邊的看過了：之後這台跟它不一樣，就是這台要改的
        _write(data)
    start()


def moved(names: list[str]) -> None:
    """使用者自己把這些 skill 放到別的地方了：還在等他選的，就是選了這台的。"""
    with skills.lock():
        data = _read()
        if waiting := set(names) & set(data.get("apart", {})):
            for name in waiting:
                del data["apart"][name]
            _write(data)
    start()


# ---- 在背景做 ----

RETRY = 10  # 秒。上次失敗的，過這麼久再打開頁面就再試
_job = {"running": False, "again": False, "tried": 0.0, "problem": ""}
_guard = threading.Lock()


def enabled() -> bool:
    return features.enabled("backup") and github.place() is not None and shutil.which("git") is not None


def start(every: float = 0) -> None:
    """every：上次做過還不到這麼多秒就不做；0 是有修改，一定要做。"""
    if not enabled():
        return
    with _guard:
        if _job["running"]:
            _job["again"] = _job["again"] or not every
            return
        if every and time.time() - _job["tried"] < (min(every, RETRY) if _job["problem"] else every):
            return
        _job.update(running=True, again=False)
    threading.Thread(target=_run, daemon=True, name="category-sync").start()


def check() -> None:
    """背景工作叫的。沒有事就不連網路：上次沒做成，或這台的分類跟上次一致的樣子不同（包括換了備份的地方）才同步。"""
    data, mine, place = _read(), skills.own_categories(), github.place()
    differs = json.dumps(mine) != json.dumps(data.get("data"))  # 只換了順序也算
    if data.get("failed") or differs or (mine and place and data.get("address") != place["characters"]):
        start()


def _run() -> None:
    from assistant_speaker_for_c.backup import BackupError

    while True:
        problem = ""
        try:
            sync()
        except (BackupError, TimeoutError) as error:  # 沒有網路很平常，下次再試
            problem = str(error)
        except Exception as error:
            state.log_error("category-sync", error)
            problem = str(error) or "同步失敗"
        with _guard:
            _job.update(tried=time.time(), problem=problem)
            if not _job["again"]:
                _job["running"] = False
                return
            _job["again"] = False


def status() -> dict:
    data = _read()
    apart = []
    for name, item in data.get("apart", {}).items():
        here, there = _place(item["here"]), _place(item["there"])
        same = _said(here) == _said(there)  # 細分同名、大分類不同
        apart.append({"skill": name, "here": "／".join(here) if same and here else _said(here), "there": "／".join(there) if same and there else _said(there)})
    return {"on": enabled(), "running": _job["running"], "time": data.get("time"), "problem": _job["problem"], "news": data.get("news"), "apart": apart}
