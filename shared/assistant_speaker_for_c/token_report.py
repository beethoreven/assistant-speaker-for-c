"""把所有專案的對話用量彙整起來：給結算、校正，和儀表板的「用量」頁用。純讀檔計算，不花 token。"""

from __future__ import annotations

import bisect
import json
import time
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path

from assistant_speaker_for_c import state, token_share, token_usage as tu

INDEX_VERSION = 3  # 價目或解析方式改了就加一，讓快取重建
KEEP_DAYS = 31
# 每個人的額度重設時間不同，查到過官方重設時間就以官方的為準，再來是使用者自己寫在 WEEK_RESET_FILE 的，都沒有才從每週一開始算。
DEFAULT_WEEK_RESET = datetime(2026, 1, 5).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
WEEK_RESET_FILE = "token/week-reset.txt"  # 狀態資料夾裡：任何一次重設的時間，例如 2026-01-05T00:00:00+00:00


class Index:
    """每個紀錄檔的用量摘要，以檔案大小與修改時間判斷要不要重讀。紀錄檔合計超過 1 GB，全部重讀要十幾秒。"""

    def __init__(self, path: Path):
        self.path = path
        self.changed = False
        self.memory: dict[str, tu.Transcript] = {}
        try:
            data = json.loads(state.read_text(path))
            self.files = data["files"] if data.get("key") == self._key() else {}
        except (OSError, ValueError, KeyError, AttributeError):
            self.files = {}

    @staticmethod
    def _key() -> list:
        return [INDEX_VERSION, json.dumps([tu.PRICES, tu.PROMOTIONS])]

    def load(self, path: Path) -> tu.Transcript:
        name = str(path)
        if name in self.memory:
            return self.memory[name]
        try:
            info = path.stat()
        except OSError:
            return tu.Transcript()
        stamp = [info.st_size, info.st_mtime_ns]
        saved = self.files.get(name)
        if saved and saved["stamp"] == stamp:
            calls = [
                tu.Call(c[0], c[1], tu.Usage(**dict(zip(tu.NUMBERS, c[3])), models=c[4], unknown=c[5]), c[2])
                for c in saved["calls"]
            ]
            result = tu.Transcript(calls, saved["title"], saved["cwd"])
        else:
            result = tu.parse_file(path)
            self.files[name] = {
                "stamp": stamp, "title": result.title, "cwd": result.cwd,
                "calls": [
                    [c.id, c.time, c.recording, [getattr(c.usage, n) for n in tu.NUMBERS], c.usage.models, c.usage.unknown]
                    for c in result.calls
                ],
            }
            self.changed = True
        self.memory[name] = result
        return result

    def save(self) -> None:
        gone = [name for name in self.files if not Path(name).exists()]
        for name in gone:
            del self.files[name]
        if self.changed or gone:
            state.write_atomic(self.path, json.dumps({"key": self._key(), "files": self.files}, ensure_ascii=False))
            self.changed = False


class Ledger:
    """所有專案的每一次呼叫，去重後依時間排好，並照官方的百分比分好每一次占多少。

    others：這台的對話紀錄裡沒有的對話（別台電腦的、紀錄已經被清掉的），格式跟 sessions 一樣。"""

    def __init__(self, folders: Iterable[str], observations: list[dict], index_path: Path, plan_changed: datetime | None = None,
                 others: Iterable[dict] = ()):
        self.observations = observations
        self.plan_changed = plan_changed
        index = Index(index_path)
        self.load = index.load
        oldest = time.time() - KEEP_DAYS * 86400
        self.sessions: list[dict] = []
        seen: set[str] = set()
        mains = []
        for main, folder in tu.project_sessions(folders).items():
            files = tu.session_files(main)
            stats = [f.stat() for f in files if f.exists()]
            if stats and max(s.st_mtime for s in stats) >= oldest:
                # 分支對話會複製原對話的舊訊息，建立時間早的先算，用量才會留在原本的對話
                mains.append((getattr(stats[0], "st_birthtime", stats[0].st_ctime), str(main), main, folder, files))
        for _, _, main, folder, files in sorted(mains):
            calls = []
            for path in files:
                for call in self.load(path).calls:
                    if call.id not in seen:
                        seen.add(call.id)
                        calls.append((call, path != main))
            self.sessions.append({"id": main.stem, "folder": folder, "title": self.load(main).title, "calls": calls, "machine": ""})
        index.save()
        here = {s["id"] for s in self.sessions}
        self.sessions += [s for s in others if s["machine"] or s["id"] not in here]
        ordered = sorted(((call.time, call.usage.counted, call.id) for s in self.sessions for call, _ in s["calls"]), key=lambda c: c[:2])
        self._times = [t for t, _, _ in ordered]
        self._costs = [c for _, c, _ in ordered]
        self._ids = [i for _, _, i in ordered]
        self._sums = [0.0]
        for cost in self._costs:
            self._sums.append(self._sums[-1] + cost)
        self.five_windows = self._windows("five")
        self.five_starts = [start for start, _, _ in self.five_windows]
        self._shared: dict[datetime, tuple[dict, dict]] = {}

    def local(self, since: datetime, until: datetime) -> float:
        """(since, until] 之間一共用了多少計入上限的美元。"""
        a, b = (bisect.bisect_right(self._times, t.timestamp()) for t in (since, until))
        return max(self._sums[b] - self._sums[a], 0.0)

    def _windows(self, kind: str) -> list[tuple[float, float, list[tuple[float, float]]]]:
        """每個窗口的（起點, 終點, 官方數字），由舊到新，包含每一次呼叫。

        有官方數字的照官方的起點。5 小時的沒有官方數字就模擬：第一次呼叫起算（往前取整到 10 分鐘），滿 5 小時後的下一次呼叫
        開新窗口，跟官方的重設時間比對過是吻合的。每週的照重設的時間往前後推。"""
        span, known = tu.KINDS[kind].total_seconds(), {}
        for one in self.observations:
            if one.get(kind):
                start, moment = tu.window_start(kind, one[kind]["resets_at"]).timestamp(), tu.parse_time(one["time"]).timestamp()
                if start <= moment <= start + span:
                    known.setdefault(start, []).append((moment, one[kind]["percent"]))
        marks, result = sorted(known), []

        def add(start: float) -> None:
            after = bisect.bisect_right(marks, start)
            end = min(start + span, marks[after] if after < len(marks) else start + span)  # 官方中途重設過，舊的窗口到那裡為止
            result.append((start, end, [r for r in sorted(known.get(start, ())) if r[0] <= end]))

        for moment in self._times:
            if result and moment < result[-1][1]:
                continue
            at = bisect.bisect_right(marks, moment) - 1
            if at >= 0 and moment < marks[at] + span:
                add(marks[at])
            else:
                start = moment // 600 * 600 if kind == "five" else self.week_start(datetime.fromtimestamp(moment, timezone.utc)).timestamp()
                add(max(start, result[-1][1]) if result else start)
        have = {start for start, _, _ in result}
        for start in marks:  # 這裡完全沒有用量的窗口：全部是別處用的
            if start not in have:
                add(start)
        return sorted(result)

    def split(self, at: datetime) -> tuple[dict[str, dict[str, float | None]], dict[str, list[tuple[float, float]]]]:
        """每一次呼叫占上限的百分比（種類 → 呼叫 → 百分比），和別處用掉的（種類 → 時間與百分比）。"""
        if at not in self._shared:
            rates, shares, elsewhere = self.rates(at), {}, {}
            for kind in tu.KINDS:
                shares[kind], elsewhere[kind] = {}, []
                for start, end, readings in self._windows(kind):
                    a, b = bisect.bisect_left(self._times, start), bisect.bisect_left(self._times, end)
                    found = token_share.split(
                        self._times[a:b], self._costs[a:b], readings, start, usual=sum(rates[kind]) / 2 if rates[kind] else None,
                        may_drop=tu.may_have_reset(datetime.fromtimestamp(start, timezone.utc), datetime.fromtimestamp(end, timezone.utc)))
                    shares[kind].update(zip(self._ids[a:b], found.shares))
                    elsewhere[kind] += found.elsewhere
            self._shared[at] = shares, elsewhere
        return self._shared[at]

    def share(self, kind: str, ids: Iterable[str], at: datetime) -> float | None:
        """這些呼叫合計約占上限多少，1 代表整個上限。有一次算不出來，合計就算不出來。"""
        found = self.split(at)[0][kind]
        values = [found.get(i) for i in ids]
        return None if any(v is None for v in values) else sum(values) / 100

    def by_window(self, calls: Iterable[tu.Call]) -> dict[float, list[str]]:
        """把呼叫依所在的 5 小時窗口分開：窗口起點 → 呼叫。"""
        result: dict[float, list[str]] = {}
        for call in calls:
            result.setdefault(self.five_starts[bisect.bisect_right(self.five_starts, call.time) - 1], []).append(call.id)
        return result

    def fullest(self, calls: Iterable[tu.Call], at: datetime) -> tuple[float | None, float | None]:
        """這些呼叫在哪一個 5 小時窗口占得最多：（占多少, 窗口起點）。"""
        found = {start: self.share("five", ids, at) for start, ids in self.by_window(calls).items()}
        if not found or None in found.values():
            return (None, None) if found else (0.0, None)
        start = max(found, key=found.get)
        return found[start], start

    def _fullest(self, kind: str, at: datetime) -> float:
        """最近幾週（換方案後）用得最多的一個窗口花了多少美元。"""
        oldest = at - timedelta(days=tu.CALIBRATION_DAYS)
        if self.plan_changed and self.plan_changed > oldest:
            oldest = self.plan_changed
        if kind == "five":
            return max((self.local(datetime.fromtimestamp(s, timezone.utc), datetime.fromtimestamp(s, timezone.utc) + tu.KINDS[kind])
                        for s in self.five_starts if oldest.timestamp() <= s <= at.timestamp()
                        and not tu.may_have_reset(datetime.fromtimestamp(s, timezone.utc),
                                                  datetime.fromtimestamp(s, timezone.utc) + tu.KINDS[kind])), default=0.0)
        best, start = 0.0, self.week_start(at)
        while start >= oldest:
            if not tu.may_have_reset(start, start + tu.KINDS[kind]):
                best = max(best, self.local(start, start + tu.KINDS[kind]))
            start -= tu.KINDS[kind]
        return best

    def rates(self, at: datetime) -> dict[str, tuple[float, float] | None]:
        samples = []
        for obs in self.observations:
            filled = {"time": obs["time"]}
            for kind in tu.KINDS:
                if obs.get(kind):
                    since = tu.window_start(kind, obs[kind]["resets_at"])
                    filled[kind] = {**obs[kind], "local": self.local(since, tu.parse_time(obs["time"]))}
            samples.append(filled)
        return {kind: tu.rate(samples, kind, at, self.plan_changed, self._fullest(kind, at)) for kind in tu.KINDS}

    def latest(self, kind: str) -> dict | None:
        return next(({"time": o["time"], **o[kind]} for o in reversed(self.observations) if o.get(kind)), None)

    def week_start(self, at: datetime) -> datetime:
        """目前這一週的起點，也就是最近一次重設額度的時間。"""
        last = self.latest("week")
        start = tu.window_start("week", last["resets_at"] if last else _own_week_reset())
        while start > at:
            start -= timedelta(days=7)
        while start + timedelta(days=7) <= at:
            start += timedelta(days=7)
        return start


def week_reset(ledger: Ledger, at: datetime) -> dict:
    """每週幾點重設，給畫面看：weekday 0 是星期一；source 是 official、own（使用者填的）或 unknown（還不知道，先從週一算）。"""
    start = ledger.week_start(at).astimezone()
    source = "official" if ledger.latest("week") else "own" if _own_week_reset() != DEFAULT_WEEK_RESET else "unknown"
    return {"weekday": start.weekday(), "time": start.strftime("%H:%M"), "source": source}


def set_week_reset(weekday: int, clock: str, at: datetime) -> None:
    """記住使用者填的重設時間，用這台電腦的時區。"""
    if not 0 <= weekday <= 6:
        raise ValueError("星期不對。")
    try:
        moment = datetime.strptime(clock, "%H:%M")
    except ValueError:
        raise ValueError("時間要寫成 08:00 這樣。") from None
    day = at.astimezone().date()
    day += timedelta(days=(weekday - day.weekday()) % 7)
    reset = datetime(day.year, day.month, day.day, moment.hour, moment.minute).astimezone()
    path = state.state_dir() / WEEK_RESET_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    state.write_atomic(path, reset.isoformat() + "\n")


def _own_week_reset() -> str:
    try:
        text = state.read_text(state.state_dir() / WEEK_RESET_FILE).strip()
        tu.parse_time(text)
        return text
    except FileNotFoundError:
        return DEFAULT_WEEK_RESET
    except ValueError as error:  # 寫錯了：用量頁不能整個打不開
        state.log_error("week-reset", error)
        return DEFAULT_WEEK_RESET


def show(value: float | None) -> str:
    """占比一律寫成小數，例如 0.56，不寫百分比：同一頁還有官方的百分比，寫法一樣會看混。儀表板的 ratio() 規則相同。"""
    if value is None:
        return "資料不足"
    if 0 < value < 0.001:
        return "不到 0.001"
    return f"{value:.2f}" if value >= 0.1 or value == 0 else f"{value:.3f}"


SOURCES = ("主對話", "子代理", "顧問模型", "記錄 token 的 skill")


def _detail(calls: list) -> tuple[tu.Usage, dict]:
    total = tu.Usage()
    sources = dict.fromkeys(SOURCES, 0.0)
    days: dict[str, float] = {}
    for call, sub in calls:
        total.add(call.usage)
        day = datetime.fromtimestamp(call.time).strftime("%Y-%m-%d")
        days[day] = days.get(day, 0) + call.usage.cost
        if call.recording:  # 記錄 skill 那幾步全部算它的，不再拆到別類，四類相加才會等於總數
            sources["記錄 token 的 skill"] += call.usage.cost
        else:
            sources["顧問模型"] += call.usage.advisor
            sources["子代理" if sub else "主對話"] += call.usage.cost - call.usage.advisor

    def rows(items):
        return [{"name": n, "tokens": t, "cost": c, "part": c / total.cost if total.cost else 0} for n, t, c in items]

    return total, {
        "sources": rows((n, None, c) for n, c in sources.items()),
        "kinds": rows([
            ("重讀前面的對話（讀快取）", total.read, total.cost_read),
            ("第一次讀進來的內容（寫快取）", total.write, total.cost_write),
            ("Claude 寫出來的（輸出）", total.output, total.cost_output),
            ("沒走快取的輸入", total.fresh, total.cost_fresh),
        ]),
        "models": rows((n.removeprefix("claude-"), None, c) for n, c in sorted(total.models.items(), key=lambda x: -x[1])),
        "days": rows((d, None, c) for d, c in sorted(days.items())),
    }


def report(ledger: Ledger, period: str, at: datetime, since: datetime | None = None, now: datetime | None = None) -> dict:
    """儀表板「用量」頁的資料：since（或這段期間的開頭）到 at 為止，每個對話一列，附展開用的細節。now：算比例用的時間，預設是 at。"""
    if since:
        pass
    elif period == "today":
        since = at.astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    elif period == "month":
        since = at - timedelta(days=30)
    else:
        period, since = "week", ledger.week_start(at)
    now = now or at

    def shares(calls: list[tu.Call]) -> dict:
        return {kind: ledger.share(kind, [c.id for c in calls], now) for kind in tu.KINDS}

    rows, unknown, everything = [], {}, []
    for session in ledger.sessions:
        calls = [(c, sub) for c, sub in session["calls"] if since.timestamp() < c.time <= at.timestamp()]
        if not calls:
            continue
        usage, detail = _detail(calls)
        for model, count in usage.unknown.items():
            unknown[model] = unknown.get(model, 0) + count
        own = [c for c, _ in calls]
        everything += own
        rows.append({
            "id": session["id"], "project": Path(session["folder"]).name, "folder": session["folder"], "machine": session["machine"],
            "title": session["title"] or f"（沒有標題）{session['id'][:8]}",
            "tokens": usage.fresh + usage.write + usage.read + usage.output, "cost": usage.cost, "calls": usage.calls,
            "share": shares(own), "counted": usage.counted, "peak": ledger.fullest(own, now)[0],
            "last": max(c.time for c in own), "detail": detail,
        })
    rows.sort(key=lambda r: -r["cost"])
    peak, peak_at = ledger.fullest(everything, now)
    official = {}
    for kind in tu.KINDS:
        last = ledger.latest(kind)
        if last:
            official[kind] = {
                "percent": last["percent"], "time": tu.parse_time(last["time"]).timestamp(),
                "expired": tu.parse_time(last["resets_at"]) <= at,
            }
    return {
        "period": period, "since": since.timestamp(), "sessions": rows, "official": official,
        "total": {"cost": sum(r["cost"] for r in rows), "tokens": sum(r["tokens"] for r in rows), "share": shares(everything),
                  "peak": peak, "peak_at": peak_at},
        "elsewhere": sum(p for t, p in ledger.split(now)[1]["week"] if since.timestamp() < t <= at.timestamp()) / 100,
        "unknown_models": unknown, "promotion": tu.active_promotion(at),
    }


# ---- 每週總結：Claude Code 預設約 30 天會清掉舊的對話紀錄，趁還在的時候存成小摘要，永久保留 ----

def read_weeks(path: Path) -> list[dict]:
    """新的在前。檔案壞掉就拋出錯誤，不要當成空的而把舊紀錄蓋掉。"""
    try:
        return sorted(json.loads(state.read_text(path)), key=lambda w: w["start"], reverse=True)
    except FileNotFoundError:
        return []


def _uncovered(start: datetime, end: datetime, saved: Iterable[dict]) -> tuple[datetime, datetime]:
    """扣掉已經存過的期間。官方重設時間會變（換方案、用掉免費重設），用新的界線重算過去幾週，會跟存好的重疊。"""
    original_end = end
    for week in saved:
        a, b = tu.parse_time(week["start"]), tu.parse_time(week["end"])
        if b == original_end or b <= start or a >= end:  # 結束時間相同的就是同一筆，留給呼叫端決定要不要更新
            continue
        if a <= start:
            start = b
        else:
            end = a
    return start, end


def save_weeks(ledger: Ledger, path: Path, at: datetime) -> int:
    """把已經結束、對話紀錄還完整的每一週存起來，回傳這次新增或更新了幾週。

    同一週重算後用量變多（例如後來多算了漏掉的專案）才更新；變少代表紀錄已經被清掉，保留原本的。"""
    saved = {w["start"]: w for w in read_weeks(path)}
    changed = 0
    end = ledger.week_start(at)
    while end - timedelta(days=7) >= at - timedelta(days=30):
        start = end - timedelta(days=7)
        first, last = _uncovered(start, end, saved.values())
        if first >= last:
            end = start
            continue
        data = _week(ledger, first, last, at)
        old = saved.get(data["start"])
        if data["cost"] > 0 and (
            old is None or "share_max" not in old or data["cost"] > old["cost"] + 0.01  # share_max：早期存的是文字範圍
        ):
            saved[data["start"]] = data
            changed += 1
        end = start
    if changed:
        state.write_atomic(path, json.dumps(sorted(saved.values(), key=lambda w: w["start"]), ensure_ascii=False, indent=1))
    return changed


def _week(ledger: Ledger, start: datetime, end: datetime, at: datetime) -> dict:
    data = report(ledger, "week", end, since=start, now=at)
    folders: dict[str, dict] = {}
    for row in data["sessions"]:
        item = folders.setdefault(row["project"], {"name": row["project"], "tokens": 0, "cost": 0.0})
        item["tokens"] += row["tokens"]
        item["cost"] += row["cost"]
    official = [o["week"]["percent"] for o in ledger.observations
                if o.get("week") and start < tu.parse_time(o["time"]) <= end]
    total = data["total"]
    return {
        "start": start.isoformat(), "end": end.isoformat(), "cost": round(total["cost"], 4), "tokens": total["tokens"],
        "share_max": total["share"]["week"], "peak_max": total["peak"], "official": max(official, default=None),
        "folders": [
            {**f, "cost": round(f["cost"], 4), "part": f["cost"] / total["cost"] if total["cost"] else 0}
            for f in sorted(folders.values(), key=lambda f: -f["cost"])
        ],
        "sessions": [
            {"project": r["project"], "title": r["title"], "last": r["last"], "tokens": r["tokens"],
             "cost": round(r["cost"], 4), "share_max": r["share"]["week"]}
            for r in data["sessions"]
        ],
    }


def now() -> datetime:
    return datetime.now(timezone.utc)
