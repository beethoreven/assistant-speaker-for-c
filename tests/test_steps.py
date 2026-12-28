"""念步驟名稱：記住清單、判斷換步驟、hook 的開關條件。"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from assistant_speaker_for_c import features, state, steps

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
    env = dict(os.environ, XDG_STATE_HOME=str(tmp_path / "state"), ASSISTANT_SPEAKER_FOR_C_TTS="say")
    return subprocess.run([sys.executable, str(ROOT / "hook-scripts" / "step_hook.py")],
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
    env = dict(os.environ, XDG_STATE_HOME=str(tmp_path / "state"))
    res = subprocess.run([sys.executable, str(ROOT / "hook-scripts" / "step_hook.py")],
                         input="不是 JSON", capture_output=True, text=True, env=env)
    assert res.returncode == 0 and res.stdout == ""


def create(number, subject):
    return "TaskCreate", {"subject": subject, "description": "細節"}, {"task": {"id": str(number), "subject": subject}}


def test_task_tools_remember_names_by_number():
    """TaskUpdate 只給編號；編號是 TaskCreate 做完才有的，在結果裡。"""
    for number, subject in ((1, "寫測試"), (2, "跑測試")):
        assert steps.next_step("s", *create(number, subject)) is None
    assert steps.next_step("s", "TaskUpdate", {"taskId": "1", "status": "in_progress"}, {"success": True}) == "寫測試"
    assert steps.next_step("s", "TaskUpdate", {"taskId": "1", "status": "in_progress"}) is None  # 同一步
    assert steps.next_step("s", "TaskUpdate", {"taskId": "1", "status": "completed"}) is None
    assert steps.next_step("s", "TaskUpdate", {"taskId": "2", "subject": "跑全部的測試"}) is None
    assert steps.next_step("s", "TaskUpdate", {"taskId": "2", "status": "in_progress"}) == "跑全部的測試"
    assert steps.next_step("s", "TaskUpdate", {"taskId": "9", "status": "in_progress"}) is None  # 沒看過的編號
    assert steps.next_step("s", "TaskCreate", {"subject": "失敗的"}, "錯誤訊息") is None
    # Claude 把欄位名稱寫錯時，結果裡的編號還是對的
    assert steps.next_step("s", "TaskUpdate", {"task_id": "1", "status": "in_progress"}, {"success": True, "taskId": "1"}) == "寫測試"


def test_tasks_created_at_the_same_time_are_all_remembered(tmp_path):
    """Claude 會一次開好幾項，每一項各跑一支 hook。"""
    features.set_enabled("step_announce", True)
    env = dict(os.environ, XDG_STATE_HOME=str(tmp_path / "state"))
    hooks = []
    for number in range(8):
        name, tool_input, response = create(number, f"第{number}項")
        payload = {"session_id": "s", "tool_name": name, "tool_input": tool_input, "tool_response": response}
        hook = subprocess.Popen([sys.executable, str(ROOT / "hook-scripts" / "step_hook.py")], stdin=subprocess.PIPE, text=True, env=env)
        hook.stdin.write(json.dumps(payload))
        hooks.append(hook)
    for hook in hooks:
        hook.stdin.close()
    assert [hook.wait(30) for hook in hooks] == [0] * 8
    for number in range(8):
        assert steps.next_step("s", "TaskUpdate", {"taskId": str(number), "status": "in_progress"}) == f"第{number}項"
