"""/start-record-token 與 /stop-record-token 的實作：記下起點、結算、寫進 token_record.md。

資料都在狀態資料夾的 token/：
  active/<session ID>.json   進行中的紀錄（起點時間、當時的官方百分比）
  observations.jsonl         官方百分比的原始樣本。這台電腦同期的用量每次重算，專案名單或規則改了不用搬資料
  index.json                 每個紀錄檔的用量摘要（快取，刪掉會自動重建）
  records.jsonl              結算過的紀錄（給儀表板讀；token_record.md 是給人看的同一份內容）
  weekly.json                每週總結，永久保留（對話紀錄約 30 天後會被 Claude Code 清掉）
  projects.txt               校正時要加總的專案資料夾，一行一個
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from assistant_speaker_for_c import features, state, token_report, token_usage as tu


def record_file() -> Path:
    """結算紀錄。從安裝檔裝的放狀態資料夾：App 更新時整個換掉，不能存在裡面。"""
    return (state.state_dir() if state.packaged() else state.REPO) / "token_record.md"


HEADER = """# Token 使用紀錄

由 `/stop-record-token` 自動附加。「加權用量」是把各種 token 照 API 價目換算成美元，只用來比較大小，不是實際要付的錢。
「約占」是估算的最大值，1 代表整個上限；「官方」是當時整個帳號用掉多少，包含同時在跑的其他對話。

| 開始 | 結束 | 專案_對話 | 模型 | 輸出 | 寫快取 | 讀快取 | 未快取輸入 | 加權用量 | 約占 5 小時上限 | 約占週上限 | 官方 5 小時 | 官方週 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
"""


def folder() -> Path:
    path = state.state_dir() / "token"
    (path / "active").mkdir(parents=True, exist_ok=True)
    return path


def now() -> datetime:
    return datetime.now(timezone.utc)


def _read_lines(path: Path) -> list[dict]:
    try:
        lines = state.read_text(path).splitlines()
    except FileNotFoundError:
        return []
    result = []
    for line in lines:
        try:
            result.append(json.loads(line))
        except ValueError:
            continue
    return result


def _append(path: Path, text: str) -> None:
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(text + "\n")


def observations() -> list[dict]:
    return sorted(_read_lines(folder() / "observations.jsonl"), key=lambda o: tu.parse_time(o["time"]))


# ---- 專案名單 ----

def projects() -> list[str]:
    try:
        return [x for x in state.read_text(folder() / "projects.txt").splitlines() if x.strip()]
    except FileNotFoundError:
        return []


def add_projects(paths: list[str]) -> list[str]:
    """加進名單，回傳不能加的：太上層的會把底下所有專案都算進來；使用者列為不碰的也不加。"""
    refused = [p for p in dict.fromkeys(paths) if state.is_too_broad(p) or state.is_off_limits(p)]
    known = projects()
    fresh = [p for p in dict.fromkeys(paths) if p not in known and p not in refused]
    if fresh:
        state.write_atomic(folder() / "projects.txt", "\n".join([*known, *fresh]) + "\n")
    return refused


def unlisted() -> dict[str, Path]:
    """最近在這台電腦跑過、但不在名單上的資料夾：編碼後的名稱 → 其中一個對話紀錄檔。

    只看 Stop hook 記下的紀錄檔位置，不列 projects 資料夾，也不讀檔案內容；要不要列入由使用者決定。"""
    listed = [tu.encode(p) for p in projects()]
    tops = {tu.encode(str(p)) for p in (state.codebase_dir(), Path.home())}  # 太上層，本來就不能列入
    found = {}
    for note in sorted((state.state_dir() / "transcripts").glob("*")):
        try:
            path = Path(note.read_text(encoding="utf-8").strip())
        except OSError:
            continue
        name = path.parent.name
        if name in tops or state.is_off_limits(name):
            continue
        if path.parent.parent == tu.projects_root() and not any(name == x or name.startswith(x + "-") for x in listed):
            found[name] = path
    return found


def _covers(folder_path: str, name: str) -> bool:
    """把這個資料夾列入名單後，projects 底下叫這個名稱的資料夾算不算在內。"""
    encoded = tu.encode(folder_path)
    return name == encoded or name.startswith(encoded + "-")


def _folder_named(name: str, path: Path) -> str:
    """projects 底下這個名稱的資料夾，原本是哪個專案資料夾。找不到就回傳空字串。

    專案改過名時，紀錄開頭寫的可能已經是新的路徑，但紀錄還留在舊名稱底下。列入新的路徑對不上，
    所以要找對得上名稱的那一個；整份紀錄都沒有，就用新路徑旁邊的舊名稱。"""
    first = tu.parse_file(path).cwd
    if not first or state.is_off_limits(first):
        return ""
    current = state.project_folder(first)
    if _covers(current, name):
        return current
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if '"cwd"' not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            cwd = entry.get("cwd") if isinstance(entry, dict) else None
            # 要完全一致：上層資料夾也是名稱的開頭，列入它會把底下所有專案都算進來
            if isinstance(cwd, str) and tu.encode(cwd) == name:
                return state.project_folder(cwd)
    beside = tu.encode(str(Path(current).parent)).rstrip("-") + "-"
    return str(Path(current).parent / name[len(beside):]) if name.startswith(beside) and name != beside else ""


def add_unlisted(name: str) -> str | None:
    """把 unlisted() 裡的一個資料夾加進名單，回傳它的路徑。"""
    path = unlisted().get(name)
    folder_path = _folder_named(name, path) if path and path.is_file() else ""
    if not folder_path:
        return None
    return None if add_projects([folder_path]) else folder_path


# ---- 目前的對話 ----

def find_transcript(session_id: str) -> Path | None:
    """只在記住的位置、目前資料夾、名單上的專案裡找，不掃其他專案。"""
    remembered = state.transcript_for(session_id)
    if remembered and Path(remembered).is_file():
        return Path(remembered)
    root = tu.projects_root()
    for place in (os.environ.get("CLAUDE_PROJECT_DIR"), os.getcwd(), *projects()):
        if place:
            path = root / tu.encode(place) / f"{session_id}.jsonl"
            if path.is_file():
                return path
    return None


# ---- 官方百分比樣本 ----

def official(args: argparse.Namespace) -> dict[str, dict]:
    found = {}
    for kind in tu.KINDS:
        percent, resets = getattr(args, kind), getattr(args, f"{kind}_reset")
        if percent is not None and resets:
            tu.parse_time(resets)  # 格式錯就在這裡失敗，不要存進壞資料
            found[kind] = {"percent": percent, "resets_at": resets}
    return found


def observe(found: dict[str, dict], at: datetime) -> None:
    if found:
        _append(folder() / "observations.jsonl", json.dumps({"time": at.isoformat(), **found}, ensure_ascii=False))


def plan_changed_at() -> datetime | None:
    try:
        return tu.parse_time(state.read_text(folder() / "plan-changed").strip())
    except FileNotFoundError:
        return None


def ledger() -> token_report.Ledger:
    """這台電腦名單上所有專案的用量，加上官方百分比樣本。"""
    return token_report.Ledger(projects(), observations(), folder() / "index.json", plan_changed_at())


def weeks_path() -> Path:
    return folder() / "weekly.json"


def save_weeks(book: token_report.Ledger) -> int:
    """總開關開著才存。"""
    if not features.enabled("token_weekly"):
        return 0
    changed = token_report.save_weeks(book, weeks_path(), now())
    features.mark_run("token_weekly")
    return changed


# ---- 顯示 ----

def show_official(before: dict, after: dict, kind: str) -> str:
    a, b = before.get(kind), after.get(kind)
    if not a and not b:
        return "沒查到"
    text = f"{a['percent'] / 100:.2f}" if a else "?"
    text += f" → {b['percent'] / 100:.2f}" if b else " → ?"
    if a and b and tu.window_key(a["resets_at"]) != tu.window_key(b["resets_at"]):
        text += "（中間重設過）"
    return text


def cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "｜")


def short(text: str, limit: int = 40) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def local_time(text: str) -> str:
    return tu.parse_time(text).astimezone().strftime("%Y-%m-%d %H:%M")


# ---- 指令 ----

def _session(args) -> str:
    return args.session or os.environ.get("CLAUDE_CODE_SESSION_ID") or ""


def cmd_start(args) -> int:
    session = _session(args)
    transcript = find_transcript(session) if session else None
    if transcript is None:
        print("找不到目前對話的紀錄檔，沒有開始記錄。")
        return 1
    active = folder() / "active" / f"{state._safe(session)}.json"
    if active.exists():
        started = json.loads(state.read_text(active))["start"]
        print(f"這個對話已經在記錄了，從 {local_time(started)} 開始。要結算請用 /stop-record-token；要放棄重來，先執行 cancel。")
        return 0
    at, found, cwd = now(), official(args), state.project_folder(tu.parse_file(transcript).cwd or os.getcwd())
    refused = add_projects([cwd])
    data = {"start": at.isoformat(), "session": session, "transcript": str(transcript), "cwd": cwd, "official": found}
    state.write_atomic(active, json.dumps(data, ensure_ascii=False))
    observe(found, at)
    print(f"開始記錄：{Path(cwd).name}，{local_time(at.isoformat())}。做完輸入 /stop-record-token 結算。")
    if refused:
        print("這個資料夾沒有列入名單（太上層，會把底下所有專案都算進來；或列在不碰的資料夾）。這個對話本身照樣會記。")
    if not found:
        print("這次沒有官方百分比，token 照樣會記。")
    return 0


def cmd_stop(args) -> int:
    session = _session(args)
    active = folder() / "active" / f"{state._safe(session)}.json"
    if not session or not active.exists():
        print("這個對話沒有在記錄。請先用 /start-record-token 開始（要在同一個對話裡開始和停止）。")
        found = find_transcript(session) if session else None
        here = state.project_folder((found and tu.parse_file(found).cwd) or os.getcwd())
        for other in _recording():
            if os.path.normcase(other["cwd"]) == os.path.normcase(here):
                print(f"這個專案另外有一段從 {local_time(other['start'])} 開始、還沒結算的（用過 /clear 之後，對話會換編號）。"
                      f"要結算那一段，加上 --session {other['session']}")
        return 1
    begun = json.loads(state.read_text(active))
    transcript = Path(begun["transcript"])
    if not transcript.is_file():
        print("對話紀錄檔不見了，沒辦法結算，這次記錄已經拿掉。")
        active.unlink()
        return 1
    at, found = now(), official(args)
    observe(found, at)
    book = ledger()
    usage = tu.collect(tu.session_files(transcript), tu.parse_time(begun["start"]), at, book.load)
    current = book.rates(at)
    shares = {kind: token_report.largest(usage.counted, current[kind]) for kind in tu.KINDS}
    name = f"{Path(begun['cwd']).name}_{short(book.load(transcript).title or session[:8])}"
    models = sorted(usage.models, key=usage.models.get, reverse=True)
    record = {
        "start": begun["start"], "end": at.isoformat(), "name": name, "project": begun["cwd"], "session": session,
        "output": usage.output, "cache_write": usage.write, "cache_read": usage.read, "input": usage.fresh,
        "calls": usage.calls, "cost": round(usage.cost, 4), "counted": round(usage.counted, 4), "models": usage.models, "unknown_models": usage.unknown,
        "share": shares, "rate": current, "official_before": begun["official"], "official_after": found,
    }
    official_text = {k: show_official(begun["official"], found, k) for k in tu.KINDS}
    row = [
        local_time(begun["start"]), local_time(at.isoformat()), cell(name),
        "、".join(m.removeprefix("claude-") for m in models) or "無",
        f"{usage.output:,}", f"{usage.write:,}", f"{usage.read:,}", f"{usage.fresh:,}", f"${usage.cost:.2f}",
        token_report.show(shares["five"]), token_report.show(shares["week"]), official_text["five"], official_text["week"],
    ]
    if not record_file().exists():
        record_file().write_text(HEADER, encoding="utf-8", newline="\n")
    _append(record_file(), "| " + " | ".join(row) + " |")
    _append(folder() / "records.jsonl", json.dumps(record, ensure_ascii=False))
    active.unlink()

    print(f"已記錄：{name}")
    print(f"時間：{row[0]} 到 {row[1]}")
    print(f"加權用量：${usage.cost:.2f}（{usage.calls} 次呼叫；輸出 {row[4]}、寫快取 {row[5]}、讀快取 {row[6]}、未快取輸入 {row[7]}）")
    print(f"約占 5 小時上限：{row[9]}（官方 {row[11]}）")
    print(f"約占週上限：{row[10]}（官方 {row[12]}）")
    if usage.counted < usage.cost:
        print("這段期間有官方的用量活動，占比已經照活動折算。")
    for line in elsewhere(book, begun, found, at, usage.counted, current):
        print(line)
    if usage.unknown:
        print(f"注意：查不到價目、沒算進用量的模型：{'、'.join(usage.unknown)}。請更新 token_usage.py 的 PRICES。")
    print(f"寫入：{record_file()}")
    return 0


def elsewhere(book, begun: dict, after: dict, at: datetime, cost: float, current: dict) -> list[str]:
    """記錄期間，官方增加的百分比裡有多少不是這個對話用的。"""
    result = []
    for kind, label in (("five", "5 小時"), ("week", "週")):
        a, b = begun["official"].get(kind), after.get(kind)
        if not (a and b and current[kind]) or tu.window_key(a["resets_at"]) != tu.window_key(b["resets_at"]):
            continue
        delta = b["percent"] - a["percent"]
        if delta < tu.MIN_DELTA:
            continue
        local = book.local(tu.parse_time(begun["start"]), at)
        others = max(local - cost, 0) / current[kind][0]
        rest = delta - 1 - local / current[kind][0]  # 用最寬鬆的估計扣完還有剩，才說是別處用的
        if others >= 1:
            result.append(f"同一段時間，這台電腦的其他對話約占{label}上限 {others / 100:.2f}。")
        if rest >= 1:
            result.append(f"另外至少約 {rest / 100:.2f} 的{label}上限來自別處（另一台電腦、網頁版 Claude，或沒列入名單的專案）。")
    return result


def cmd_cancel(args) -> int:
    active = folder() / "active" / f"{state._safe(_session(args))}.json"
    print("已放棄這次記錄。" if active.exists() else "這個對話沒有在記錄。")
    active.unlink(missing_ok=True)
    return 0


def _recording() -> list[dict]:
    """正在記錄的每一段，由舊到新。"""
    return sorted((json.loads(state.read_text(path)) for path in (folder() / "active").glob("*.json")), key=lambda one: one["start"])


def cmd_status(args) -> int:
    for data in _recording():
        print(f"記錄中：{Path(data['cwd']).name}，從 {local_time(data['start'])} 開始")
    current = ledger().rates(now())
    for kind, label in (("five", "5 小時"), ("week", "週")):
        value = current[kind]
        print(f"{label}上限 1% 約等於：" + (f"${value[0]:.2f}～{value[1]:.2f}" if value else "資料不足"))
    print(f"官方百分比樣本：{len(observations())} 筆；列入名單的專案：{'、'.join(Path(p).name for p in projects()) or '無'}")
    return 0


def cmd_observe(args) -> int:
    found = official(args)
    if not found:
        print("沒有給官方百分比。")
        return 1
    observe(found, tu.parse_time(args.at) if args.at else now())
    print("已存一筆校正樣本。")
    return 0


def cmd_projects(args) -> int:
    for path in add_projects([str(state.codebase_dir() / n) if not Path(n).is_absolute() else n for n in args.names]):
        print(f"沒有加入：{path}（太上層，或列在不碰的資料夾）")
    print("\n".join(projects()) or "名單是空的。")
    return 0


def cmd_plan_changed(args) -> int:
    state.write_atomic(folder() / "plan-changed", now().isoformat())
    print("已記下方案變更，之後只用變更後的樣本校正。")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tokenctl")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, run in (
        ("start", cmd_start), ("stop", cmd_stop), ("cancel", cmd_cancel), ("status", cmd_status),
        ("observe", cmd_observe), ("projects", cmd_projects), ("plan-changed", cmd_plan_changed),
    ):
        sub = commands.add_parser(name)
        sub.set_defaults(run=run)
        if name in ("start", "stop", "cancel"):
            sub.add_argument("--session", default="")
        if name in ("start", "stop", "observe"):
            for kind in tu.KINDS:
                sub.add_argument(f"--{kind}", type=float)
                sub.add_argument(f"--{kind}-reset")
        if name == "observe":
            sub.add_argument("--at", help="補登過去查到的百分比時用")
        if name == "projects":
            sub.add_argument("names", nargs="*")
    args = parser.parse_args(argv)
    with state.FileLock("token.lock", wait=60):
        return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
