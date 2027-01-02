"""收外掛記下的官方用量百分比（mod/hooks/register.ts 寫的小檔），存進 observations.jsonl。

官方只給整個帳號用了幾 %，5 小時和每週各一個。同時開著的每個對話都會回報同一組數字，閒置的還可能報舊的，
所以同一個窗口裡沒有變大的就不存。"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

from assistant_speaker_for_c import state, token_usage as tu

NAMES = {"five_hour": "five", "seven_day": "week"}
HALF_WRITTEN = 60  # 秒。比這個新又看不懂的，可能還在寫，下次再看


def parse(text: str) -> dict:
    """一個小檔 → observations.jsonl 的一筆。格式不對就拋 ValueError。"""
    try:
        data = json.loads(text)
        at = datetime.fromtimestamp(data["time"] / 1000, timezone.utc)
        found = {}
        for one in data["limits"]:
            kind, percent = NAMES.get(one["kind"]), float(one["percentUsed"])
            # 已經重設過的窗口是舊的數字
            if kind and 0 <= percent <= 100 and tu.window_start(kind, one["resetsAt"]) <= at < tu.parse_time(tu.window_key(one["resetsAt"])):
                found[kind] = {"percent": percent, "resets_at": one["resetsAt"]}
    except (KeyError, TypeError, AttributeError, OverflowError, OSError) as error:
        raise ValueError(str(error)) from None
    return {"time": at.isoformat(), **found}


def _rises(before: float | None, percent: float, at: datetime) -> bool:
    """比上一筆新。同一個窗口裡只會變大；官方發放「重設一次」的期間才可能變小。"""
    return before is None or percent > before or (tu.reset_offered(at) and before - percent >= tu.MIN_DELTA)


def collect(folder: Path, known: list[dict]) -> tuple[list[dict], list[Path]]:
    """看過 folder 裡的小檔，回傳要加進去的，和看完的檔案。known 是已經存著的，由舊到新。"""
    last: dict[tuple, float] = {}
    for one in known:
        for kind in tu.KINDS:
            if one.get(kind):
                key = (kind, tu.window_key(one[kind]["resets_at"]))
                if _rises(last.get(key), one[kind]["percent"], tu.parse_time(one["time"])):
                    last[key] = one[kind]["percent"]
    fresh, done = [], []
    for path in sorted(folder.glob("*.json")):  # 檔名開頭是時間
        try:
            one = parse(state.read_text(path))
        except FileNotFoundError:
            continue
        except ValueError:
            if time.time() - path.stat().st_mtime < HALF_WRITTEN:
                continue
            one = {}
        news = {}
        for kind in tu.KINDS:
            if one.get(kind):
                key = (kind, tu.window_key(one[kind]["resets_at"]))
                if _rises(last.get(key), one[kind]["percent"], tu.parse_time(one["time"])):
                    last[key], news[kind] = one[kind]["percent"], one[kind]
        if news:
            fresh.append({"time": one["time"], **news})
        done.append(path)
    return fresh, done
