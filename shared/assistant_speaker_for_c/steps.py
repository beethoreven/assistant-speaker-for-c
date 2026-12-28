"""念步驟名稱：任務清單換到下一步時，念「開始下一步：某某」。純程式、不花額度。

支援三種任務清單：
- Claude 桌面 App 的 mcp__ccd_turn__update_plan：{"items": [...]} 給整份清單，
  {"advance": true} 往下一步，{"done": [...], "start": N} 跳到第 N 步（從 1 起算）。
  advance／start 不帶步驟名稱，所以每個 session 要記住最近一份清單和目前在第幾步。
- 終端機版的 TaskCreate／TaskUpdate：一次一項，TaskUpdate 只給編號，所以要記住每個編號的名稱。
- 終端機版的 TodoWrite（較舊）：每次給整份清單，看 status 為 in_progress 的那一項。
"""

from __future__ import annotations

import json

from assistant_speaker_for_c import state

PLAN_TOOLS = ("mcp__ccd_turn__update_plan",)
TODO_TOOLS = ("TodoWrite",)
TASK_TOOLS = ("TaskCreate", "TaskUpdate")


def _path(session_id: str):
    folder = state.state_dir() / "steps"
    folder.mkdir(exist_ok=True)
    return folder / f"{state._safe(session_id)}.json"


def _load(session_id: str) -> dict:
    try:
        data = json.loads(state.read_text(_path(session_id)))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def _save(session_id: str, data: dict) -> None:
    state.write_atomic(_path(session_id), json.dumps(data, ensure_ascii=False))


def _content(item) -> str:
    if isinstance(item, dict):
        return str(item.get("content") or item.get("activeForm") or "").strip()
    return str(item).strip()


def next_step(session_id: str, tool_name: str, tool_input: dict, tool_response=None) -> str | None:
    """更新這個 session 記住的清單；目前步驟換了就回傳新步驟的名稱，否則回傳 None。"""
    with state.FileLock("steps.lock", wait=5):  # Claude 會一次呼叫好幾個 TaskCreate，每個各跑一支 hook
        saved = _load(session_id)
        if tool_name in TASK_TOOLS:
            step = _next_task(saved, tool_name, tool_input, tool_response)
            _save(session_id, saved)
            return step
        return _next_in_list(session_id, saved, tool_name, tool_input)


def _next_task(saved: dict, tool_name: str, tool_input: dict, tool_response) -> str | None:
    """就地更新 saved：tasks 是編號對名稱，task 是目前那一項的編號。"""
    names = saved.setdefault("tasks", {})
    result = tool_response if isinstance(tool_response, dict) else {}  # 失敗時是一段文字
    if tool_name == "TaskCreate":
        number = (result.get("task") or {}).get("id")
    else:
        number = tool_input.get("taskId") or result.get("taskId")
    if not number:
        return None
    if subject := str(tool_input.get("subject") or "").strip():
        names[number] = subject
    status = tool_input.get("status")
    if status == "in_progress":
        changed = saved.get("task") != number
        saved["task"] = number
        return names.get(number) if changed else None
    if status and saved.get("task") == number:
        saved["task"] = None
    return None


def _next_in_list(session_id: str, saved: dict, tool_name: str, tool_input: dict) -> str | None:
    items: list[str] = saved.get("items") or []
    current = saved.get("current")

    if tool_name in PLAN_TOOLS:
        if isinstance(tool_input.get("items"), list):
            raw = tool_input["items"]
            items = [_content(i) for i in raw]
            new = next((n for n, i in enumerate(raw) if isinstance(i, dict) and i.get("status") == "in_progress"), None)
        elif isinstance(tool_input.get("start"), int):
            new = tool_input["start"] - 1
        elif tool_input.get("advance"):
            new = (current + 1) if isinstance(current, int) else None
        else:
            new = current
    elif tool_name in TODO_TOOLS and isinstance(tool_input.get("todos"), list):
        raw = tool_input["todos"]
        items = [_content(i) for i in raw]
        new = next((n for n, i in enumerate(raw) if isinstance(i, dict) and i.get("status") == "in_progress"), None)
    else:
        return None

    if not isinstance(new, int) or not 0 <= new < len(items):
        new = None
    # 用步驟名稱判斷有沒有換：重給一份清單但目前步驟沒變（例如重排、補項目）就不念
    changed = new is not None and items[new] != _name_at(saved, current)
    _save(session_id, {**saved, "items": items, "current": new})
    return items[new] if changed and items[new] else None


def _name_at(saved: dict, index) -> str | None:
    items = saved.get("items") or []
    return items[index] if isinstance(index, int) and 0 <= index < len(items) else None


def announcement(step: str) -> str:
    return f"開始下一步：{step}"
