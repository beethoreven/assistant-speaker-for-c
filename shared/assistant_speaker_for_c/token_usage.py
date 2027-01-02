"""從 Claude Code 的對話紀錄算 token 用量，換算成同一個單位（API 價目的美元），再估計占方案上限多少。

純程式計算，不呼叫 Claude。只讀每則回覆的 usage 數字，不讀對話內容。

為什麼要換算成美元：讀快取、寫快取、輸出的價格差很多，token 直接相加沒有意義。
美元只是比較用的單位，不是使用者要付的錢（訂閱方案不照這個收費）。

看不到的用量：Claude Code 有些背景呼叫（重讀整個對話的那種）不寫進對話紀錄，只在對話結束時
記一筆總帳（cost-state），進行中的對話補不回來。跟總帳比，大多只差幾個百分點，個別對話可能少算兩成左右。
校正用的是同一把尺，所以換算成「占上限幾 %」時大部分會抵銷。
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from assistant_speaker_for_c import state, transcript

# 每百萬 token 的美元：輸入、寫快取 5 分鐘、寫快取 1 小時、讀快取、輸出
# 來源：https://platform.claude.com/docs/en/about-claude/pricing（2026-12-22 查）
# 比對方式是「模型 ID 以這個字串開頭」，長的優先，所以 opus-5-5 不會被 opus-5 吃掉。
PRICES: dict[str, tuple[float, float, float, float, float]] = {
    "claude-fable-5-2": (8, 10, 16, 0.20, 40),
    "claude-fable-5-1": (10, 12.5, 20, 0.25, 50),
    "claude-fable-5": (10, 12.5, 20, 1, 50),
    "claude-opus-5-6": (4, 5, 8, 0.20, 20),
    "claude-opus-5-5": (4, 5, 8, 0.20, 20),
    "claude-opus-5": (5, 6.25, 10, 0.50, 25),
    "claude-opus-4": (5, 6.25, 10, 0.50, 25),
    "claude-sonnet-5-6": (2, 2.5, 4, 0.10, 10),
    "claude-sonnet-5-5": (2, 2.5, 4, 0.10, 10),
    "claude-sonnet-5": (2, 2.5, 4, 0.20, 10),
    "claude-sonnet-4": (3, 3.75, 6, 0.30, 15),
    "claude-haiku-5-5": (0.10, 0.125, 0.20, 0.01, 0.50),
    "claude-haiku-4-5": (1, 1.25, 2, 0.10, 5),
}
HAIKU_LONG = ("claude-haiku-5-5", 100_000, 5)  # 提示超過 10 萬 token，整個請求五倍價
FAST_MULTIPLIER = 2  # 快速模式

# 官方的用量活動：（開始, 結束, 期間的用量按幾成計入上限, 名稱）。有新活動就加一列；舊的留著，過去的用量才算得對。
# 來源：https://support.claude.com/en/articles/19096155-holiday-2026-usage-promotion（2026-12-22 查）
PROMOTIONS = (
    ("2026-12-21T19:00:00Z", "2027-01-04T00:00:00Z", 0.5, "2026 假期兩倍用量"),
)
# 官方發放「重設一次上限」的期間：這期間的窗口可能重設過，用量可以超過 100%，不能拿來推算 1% 等於多少
RESET_OFFERS = (("2026-12-21T19:00:00Z", "2026-12-25T07:59:59Z"),)

KINDS = {"five": timedelta(hours=5), "week": timedelta(days=7)}
MIN_DELTA = 3  # 官方百分比只有整數，增加不到 3% 時四捨五入誤差太大，不拿來校正
CALIBRATION_DAYS = 28
AGREE = 0.15  # 兩段的比例相差在這個範圍內，算互相印證
UNCONFIRMED = 0.30  # 只有一段資料時，下限再往下放寬


def price(model: str) -> tuple[float, float, float, float, float] | None:
    for key in sorted(PRICES, key=len, reverse=True):
        if model == key or model.startswith(key + "-"):
            return PRICES[key]
    return None


NUMBERS = ("fresh", "write", "read", "output", "cost", "calls",
           "cost_fresh", "cost_write", "cost_read", "cost_output", "counted", "advisor")
COUNTS = ("fresh", "write", "read", "output", "calls")  # 其中是整數的


@dataclass
class Usage:
    fresh: int = 0  # 沒有走快取的輸入
    write: int = 0
    read: int = 0
    output: int = 0
    cost: float = 0.0
    calls: int = 0
    cost_fresh: float = 0.0  # 上面四種 token 各占多少美元
    cost_write: float = 0.0
    cost_read: float = 0.0
    cost_output: float = 0.0
    counted: float = 0.0  # 計入方案上限的美元：平常等於 cost，用量活動期間會打折。算占比一律用這個
    advisor: float = 0.0  # 其中顧問模型的美元
    models: dict[str, float] = field(default_factory=dict)  # 模型 → 美元
    unknown: dict[str, int] = field(default_factory=dict)  # 查不到價目的模型 → 次數

    def add(self, other: "Usage") -> None:
        for name in NUMBERS:
            setattr(self, name, getattr(self, name) + getattr(other, name))
        for mine, theirs in ((self.models, other.models), (self.unknown, other.unknown)):
            for key, value in theirs.items():
                mine[key] = mine.get(key, 0) + value


def _call_usage(message: dict) -> Usage:
    """一次 API 回覆的用量。顧問模型的 token 不含在最外層的總數裡，只在 iterations，而且要用它自己的價目。"""
    raw = message.get("usage") or {}
    result = Usage(calls=1)
    for part in raw.get("iterations") or [raw]:
        model = part.get("model") or message.get("model") or "?"
        fresh = part.get("input_tokens") or 0
        write = part.get("cache_creation_input_tokens") or 0
        read = part.get("cache_read_input_tokens") or 0
        output = part.get("output_tokens") or 0
        hour = min((part.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0, write)
        result.fresh += fresh
        result.write += write
        result.read += read
        result.output += output
        rates = price(model)
        if rates is None:
            result.unknown[model] = result.unknown.get(model, 0) + 1
            continue
        scale = FAST_MULTIPLIER if raw.get("speed") == "fast" else 1
        if model.startswith(HAIKU_LONG[0]) and fresh + write + read > HAIKU_LONG[1]:
            scale *= HAIKU_LONG[2]
        parts = [
            fresh * rates[0], (write - hour) * rates[1] + hour * rates[2], read * rates[3], output * rates[4],
        ]
        parts = [value * scale / 1e6 for value in parts]
        cost = sum(parts)
        result.cost_fresh += parts[0]
        result.cost_write += parts[1]
        result.cost_read += parts[2]
        result.cost_output += parts[3]
        result.cost += cost
        if part.get("type") == "advisor_message":
            result.advisor += cost
        result.models[model] = result.models.get(model, 0) + cost
    return result


def parse_time(text: str) -> datetime:
    moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.astimezone()


# 底線的是改名前的舊名稱：以前的對話紀錄裡還是舊名稱，要留著才認得出來
RECORD_SKILLS = ("start-record-token", "stop-record-token", "start_record_token", "stop_record_token")


@dataclass
class Call:
    """一次 API 回覆。"""

    id: str
    time: float
    usage: Usage
    recording: bool = False  # 這次呼叫是不是在執行記錄 token 的 skill


@dataclass
class Transcript:
    """一個紀錄檔裡需要的東西：每次呼叫的用量、標題、所在資料夾。不含任何對話內容。"""

    calls: list[Call] = field(default_factory=list)
    title: str = ""
    cwd: str = ""


def _runs_record_skill(message: dict) -> bool:
    content = message.get("content")
    return isinstance(content, list) and any(
        isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "Skill"
        and str((b.get("input") or {}).get("skill", "")).split(":")[-1] in RECORD_SKILLS
        for b in content
    )


def parse_file(path: Path) -> Transcript:
    """讀一個紀錄檔。

    同一則回覆會拆成好幾行、每行都帶同一份 usage，所以用訊息 ID 去重，取輸出最多（寫完整）的那一行。
    從使用者下記錄指令、或 Claude 叫起記錄 skill 開始，到使用者下一則訊息為止，都算記錄 skill 花的。"""
    result = Transcript()
    calls: dict[str, tuple[float, dict, bool]] = {}
    recording = False
    try:
        fh = path.open(encoding="utf-8", errors="replace")
    except OSError:
        return result
    with fh:
        for line in fh:
            prompt = '"user"' in line and '"tool_result"' not in line
            if not (prompt or '"usage"' in line or '"custom-title"' in line):
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            kind = entry.get("type")
            if not result.cwd and entry.get("cwd"):
                result.cwd = entry["cwd"]
            if kind == "custom-title":
                result.title = " ".join(str(entry.get("customTitle") or result.title).split())
            elif kind == "user":
                text = transcript._prompt_text(entry)
                if text is not None:
                    recording = text.lstrip("/").split(" ")[0].split(":")[-1] in RECORD_SKILLS and text.startswith("/")
            elif kind == "assistant":
                message = entry.get("message") or {}
                recording = recording or _runs_record_skill(message)
                if not message.get("usage") or message.get("model") == "<synthetic>" or not entry.get("timestamp"):
                    continue
                key = message.get("id") or entry.get("uuid") or ""
                moment = parse_time(entry["timestamp"]).timestamp()
                old = calls.get(key)
                if old is None:
                    calls[key] = (moment, message, recording)
                else:
                    newer = (message["usage"].get("output_tokens") or 0) >= (old[1]["usage"].get("output_tokens") or 0)
                    calls[key] = (min(moment, old[0]), message if newer else old[1], old[2] or recording)
    for key, (moment, message, flag) in calls.items():
        usage = _call_usage(message)
        usage.counted = usage.cost * promotion_factor(moment)
        result.calls.append(Call(key, moment, usage, flag))
    return result


def promotion_factor(moment: float) -> float:
    for start, end, factor, _ in PROMOTIONS:
        if parse_time(start).timestamp() <= moment < parse_time(end).timestamp():
            return factor
    return 1.0


def active_promotion(at: datetime) -> dict | None:
    for start, end, factor, name in PROMOTIONS:
        if parse_time(start) <= at < parse_time(end):
            return {"name": name, "factor": factor, "end": parse_time(end).timestamp()}
    return None


def may_have_reset(start: datetime, end: datetime) -> bool:
    return any(start < parse_time(b) and end > parse_time(a) for a, b in RESET_OFFERS)


def reset_offered(at: datetime) -> bool:
    return any(parse_time(a) <= at < parse_time(b) for a, b in RESET_OFFERS)


def collect(paths: Iterable[Path], since: datetime, until: datetime, load=parse_file) -> Usage:
    """加總這些紀錄檔在 (since, until] 之間的用量。分支出來的對話會複製舊訊息，靠訊息 ID 只算一次。"""
    total, seen = Usage(), set()
    for path in paths:
        for call in load(path).calls:
            if since.timestamp() < call.time <= until.timestamp() and call.id not in seen:
                seen.add(call.id)
                total.add(call.usage)
    return total


# ---- 對話紀錄在哪裡 ----

def projects_root() -> Path:
    return Path.home() / ".claude" / "projects"


def encode(path: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def session_files(main: Path) -> list[Path]:
    """一個對話的主紀錄，加上它派出去的子代理。"""
    return [main, *sorted(main.with_suffix("").rglob("*.jsonl"))]


def project_sessions(folders: Iterable[str]) -> dict[Path, str]:
    """每個專案資料夾（含它底下的子資料夾、worktree）的對話主紀錄 → 屬於哪個專案資料夾。

    只讀給的這幾個，不掃整個 projects 資料夾：使用者有明定不能碰的專案。
    其他的用量會落在「別處」。名稱長的先認領，避免 a 把另一個專案 a-b 算成自己的。"""
    root = projects_root()
    found: dict[Path, str] = {}
    for folder in sorted(folders, key=len, reverse=True):
        name = encode(folder)
        below = [] if state.is_too_broad(folder) else sorted(root.glob(name + "-*"))
        for base in (root / name, *below):
            if base.is_dir() and not state.is_off_limits(base.name):
                for main in base.glob("*.jsonl"):
                    found.setdefault(main, folder)
    return found


# ---- 校正：官方 1% 等於多少用量 ----

def window_key(resets_at: str) -> str:
    """官方回報的重設時間會差幾秒，四捨五入到 10 分鐘，才認得出是同一個窗口。"""
    seconds = round(parse_time(resets_at).timestamp() / 600) * 600
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def window_start(kind: str, resets_at: str) -> datetime:
    return parse_time(window_key(resets_at)) - KINDS[kind]


@dataclass(frozen=True)
class Interval:
    """同一個窗口裡，兩次官方百分比之間：官方增加多少、這台電腦記到多少用量。"""

    delta: float
    local: float
    error: float  # 官方百分比四捨五入造成的誤差

    @property
    def low(self) -> float:
        return self.local / (self.delta + self.error)

    @property
    def high(self) -> float:
        return self.local / (self.delta - self.error)

    @property
    def middle(self) -> float:
        return self.local / self.delta


def intervals(observations: list[dict], kind: str) -> list[Interval]:
    groups: dict[str, list[dict]] = {}
    for obs in observations:
        if obs.get(kind):
            groups.setdefault(window_key(obs[kind]["resets_at"]), []).append(obs)
    result = []
    for group in groups.values():
        base_percent, base_local, base_error = 0.0, 0.0, 0.0  # 窗口開始時一定是 0%，沒有誤差
        for obs in sorted(group, key=lambda o: o["time"]):
            delta = obs[kind]["percent"] - base_percent
            if delta < 0:  # 中途用掉了官方送的重設，從這裡重新起算
                base_percent, base_local, base_error = obs[kind]["percent"], obs[kind]["local"], 0.5
                continue
            if delta < MIN_DELTA:
                continue  # 太小就先累積，下一筆再算
            local = obs[kind]["local"]
            if local > base_local:
                result.append(Interval(delta, local - base_local, base_error + 0.5))
            base_percent, base_local, base_error = obs[kind]["percent"], local, 0.5
    return result


def rate(observations: list[dict], kind: str, now: datetime, since: datetime | None = None,
         fullest: float = 0.0) -> tuple[float, float] | None:
    """官方 1% 約等於多少美元，回傳（下限, 上限）；沒有可用的資料回傳 None。

    別處的用量（另一台電腦、網頁版）只會讓「本機用量 ÷ 官方增加」變小，不會變大，
    所以取比例最高的那一段當基準，比它低很多的那幾段就是混進了別處的用量。
    比較時用扣掉四捨五入誤差的下限，不然 3% 的小段誤差大，比例會一路被雜訊推高。
    沒有第二段互相印證時，把下限放寬。只看最近幾週，方案或上限改了才會跟著變。

    fullest 是這段期間用得最多的一個窗口花了多少：一個窗口最多用到 100%，所以 1% 至少是它的百分之一。
    （前提是沒有開額外付費用量；開了就可能超過 100%。）"""
    oldest = now - timedelta(days=CALIBRATION_DAYS)
    if since and since > oldest:
        oldest = since
    recent = [o for o in observations if oldest <= parse_time(o["time"]) <= now]
    found = intervals(recent, kind)
    floor = fullest / 100
    if not found:
        return None
    best = max(found, key=lambda i: i.low)
    agree = [i for i in found if i is not best and i.middle >= best.middle * (1 - AGREE)]
    low = min([best.low, *(i.middle for i in agree)])
    low, high = (low if agree else best.low * (1 - UNCONFIRMED)), best.high
    if floor > low:
        # 校正樣本都混進了別處的用量時，上限也不可信，只知道至少是 floor，往上放寬
        low, high = floor, high if high > floor else floor / (1 - UNCONFIRMED)
    return low, high


def share(cost: float, rates: tuple[float, float] | None) -> tuple[float, float] | None:
    """用量約占上限的百分比（下限, 上限）。"""
    return None if rates is None else (cost / rates[1], cost / rates[0])
