"""念步驟名稱：記住清單、判斷換步驟、hook 的開關條件。"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from assistant_arthur import features, state, steps

ROOT = Path(__file__).resolve().parent.parent
PLAN = "mcp__ccd_turn__update_plan"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def items(n, current):
    return [{"content": f"步驟{i + 1}", "status": "in_progress" if i == current else "pending"} for i in range(n)]


def test_plan_items_advance_start():
    assert steps.next_step("s", PLAN, {"items": items(3, 0)}) == "步驟1"
    assert steps.next_step("s", PLAN, {"advance": True}) == "步驟2"
    assert steps.next_step("s", PLAN, {"done": [2], "start": 3}) == "步驟3"
    assert steps.next_step("s", PLAN, {"advance": True}) is None  # 超出清單


def test_resending_same_step_is_silent():
    steps.next_step("s", PLAN, {"items": items(3, 1)})
    assert steps.next_step("s", PLAN, {"items": items(4, 1)}) is None


def test_todowrite():
    todos = [{"content": "寫測試", "status": "completed"}, {"content": "跑測試", "status": "in_progress"}]
    assert steps.next_step("s", "TodoWrite", {"todos": todos}) == "跑測試"


def test_other_tools_ignored():
    assert steps.next_step("s", "Bash", {"command": "ls"}) is None


def run_hook(tmp_path, payload):
    import os

    env = dict(os.environ, XDG_STATE_HOME=str(tmp_path / "state"), ASSISTANT_ARTHUR_TTS="say")
    return subprocess.run([sys.executable, str(ROOT / "hooks" / "step_hook.py")],
                          input=json.dumps(payload), capture_output=True, text=True, env=env)


def test_hook_off_by_default_tracks_nothing(tmp_path):
    res = run_hook(tmp_path, {"session_id": "s", "tool_name": PLAN, "tool_input": {"items": items(2, 0)}})
    assert res.returncode == 0 and res.stdout == ""
    assert features.last_run("step_announce") is None


def test_hook_tracks_but_silent_without_speak(tmp_path):
    features.set_enabled("step_announce", True)
    run_hook(tmp_path, {"session_id": "s", "tool_name": PLAN, "tool_input": {"items": items(2, 0)}})
    assert features.last_run("step_announce") is None
    assert steps.next_step("s", PLAN, {"advance": True}) == "步驟2"  # 清單有被記住


def test_hook_tracks_while_speak_is_switched_off(tmp_path):
    features.set_enabled("step_announce", True)
    features.set_enabled("speak", False)
    state.set_speak_mode("s", "on")
    run_hook(tmp_path, {"session_id": "s", "tool_name": PLAN, "tool_input": {"items": items(2, 0)}})
    assert features.last_run("step_announce") is None
    assert steps.next_step("s", PLAN, {"advance": True}) == "步驟2"  # 做到一半打開朗讀也接得上


def test_hook_bad_input_exits_zero(tmp_path):
    import os

    env = dict(os.environ, XDG_STATE_HOME=str(tmp_path / "state"))
    res = subprocess.run([sys.executable, str(ROOT / "hooks" / "step_hook.py")],
                         input="不是 JSON", capture_output=True, text=True, env=env)
    assert res.returncode == 0 and res.stdout == ""
