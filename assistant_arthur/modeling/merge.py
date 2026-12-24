"""兩台電腦共用一份備份時，逐檔判斷是哪一邊改的，才不會用舊的蓋掉新的。

每個檔案記住上次兩邊一致時的內容（狀態資料夾的 character-base.json）：
- 這台跟它一樣、備份不一樣：備份比較新（在另一台改的）。
- 備份跟它一樣、這台不一樣：這台改過，還沒備份。
- 都不一樣：兩邊都改過，要問使用者。
以前的版本沒有記，就從備份的 git 歷史找：這台的內容是以前備份過的某一版，代表備份比較新。
紀錄只對同一個備份有意義，所以連備份的網址一起記：換了地方就從頭算，不然新地方沒有的檔案會被當成在另一台刪掉的。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from assistant_arthur import state

FILE = "character-base.json"
UNKNOWN = "?"  # 查過歷史還是分不出來，當成兩邊都改過
Files = dict[str, str]  # 檔名 → 內容的雜湊


@dataclass
class Compared:
    mine: list[str] = field(default_factory=list)  # 這台改過
    theirs: list[str] = field(default_factory=list)  # 備份比較新
    both: list[str] = field(default_factory=list)


def _raw() -> dict:
    try:
        data = json.loads((state.state_dir() / FILE).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def read() -> dict[str, Files]:
    return {key: files for key, files in _raw().items() if isinstance(files, dict)}


def address() -> str:
    """這份紀錄是跟哪一個備份比的。"""
    return str(_raw().get("address") or "")


def write(base: dict[str, Files], url: str = "") -> None:
    """url：換了備份的地方才要給，沒給就跟原本的一樣。"""
    state.write_atomic(state.state_dir() / FILE, json.dumps({**base, "address": url or address()}, ensure_ascii=False, indent=1, sort_keys=True))


def compare(here: Files, saved: Files, base: Files) -> Compared:
    """沒有記到、也還沒查歷史的，先當成這台改過。"""
    found = Compared()
    for name in sorted({*here, *saved}):
        mine, theirs = here.get(name, ""), saved.get(name, "")
        if mine == theirs:
            continue
        before = base.get(name)
        if before is None or before == theirs:
            found.mine.append(name)
        elif before == mine:
            found.theirs.append(name)
        else:
            found.both.append(name)
    return found


def agreed(here: Files, saved: Files, base: Files) -> Files:
    """把現在一致的檔案記下來，其他的維持原本的紀錄。"""
    now = {name: digest for name, digest in here.items() if saved.get(name) == digest}
    gone = {name for name in base if name not in here and name not in saved}
    return {name: digest for name, digest in (base | now).items() if name not in gone}


def learn(here: Files, saved: Files, base: Files, local: Callable[[str], str], versions: Callable[[str], list[str]]) -> Files:
    """替沒有記到的檔案從歷史找答案。local、versions：這台的檔案、備份裡每一版的 git 雜湊。"""
    found = dict(base)
    for name in {*here, *saved}:
        mine, theirs = here.get(name, ""), saved.get(name, "")
        if mine == theirs or name in base:
            continue
        old = versions(name)
        if not mine or (theirs and local(name) in old):
            found[name] = mine  # 以前備份過的某一版：備份後來又更新了
        elif len(old) <= 1:
            found[name] = theirs  # 備份從來沒改過，不一樣的只可能是這台
        else:
            found[name] = UNKNOWN
    return found


def blobs(log: str) -> list[str]:
    """從 git log --raw --no-abbrev 的輸出取出每一版的雜湊。"""
    found = []
    for line in log.splitlines():
        if line.startswith(":"):
            found += [digest for digest in line.split()[2:4] if digest.strip("0")]
    return list(dict.fromkeys(found))


def folder(*parts: str) -> Path:
    return state.state_dir() / "before-restore" / Path(*parts)
