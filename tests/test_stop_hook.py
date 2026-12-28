"""把假的 Stop hook 輸入用管線餵給 hook，檢查它對外的行為。"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / "hook-scripts" / "stop_hook.py"

ENGLISH = (
    "I found the Stop hook documentation. The hook receives last_assistant_message "
    "and stop_hook_active, and it can block stopping by printing a JSON object with "
    "decision set to block. Multiple hooks run in parallel and the default timeout "
    "is six hundred seconds."
)


@pytest.fixture
def env(tmp_path, monkeypatch):
    import os

    e = dict(os.environ)
    e["XDG_STATE_HOME"] = str(tmp_path / "state")
    e.pop("ASSISTANT_SPEAKER_FOR_C_LANGCHECK", None)
    e.pop("CLAUDE_CODE_SESSION_ATTENDED", None)
    return e


def _transcript(tmp_path, user_text):
    path = tmp_path / "t.jsonl"
    path.write_text(json.dumps({"type": "user", "message": {"content": user_text}}) + "\n", encoding="utf-8")
    return str(path)


def run(payload, env, raw=None):
    stdin = raw if raw is not None else json.dumps(payload)
    return subprocess.run(
        [sys.executable, str(HOOK)], input=stdin, capture_output=True, text=True, env=env
    )


def test_blocks_english_reply(tmp_path, env):
    res = run(
        {
            "session_id": "s1",
            "transcript_path": _transcript(tmp_path, "幫我查 hook"),
            "last_assistant_message": ENGLISH,
            "stop_hook_active": False,
        },
        env,
    )
    assert res.returncode == 0
    out = json.loads(res.stdout)
    assert out["decision"] == "block" and "繁體中文" in out["reason"]


def test_never_blocks_twice(tmp_path, env):
    res = run(
        {
            "session_id": "s1",
            "transcript_path": _transcript(tmp_path, "幫我查 hook"),
            "last_assistant_message": ENGLISH,
            "stop_hook_active": True,
        },
        env,
    )
    assert res.returncode == 0 and res.stdout.strip() == ""


def test_passes_traditional_reply(tmp_path, env):
    res = run(
        {
            "session_id": "s1",
            "transcript_path": _transcript(tmp_path, "好"),
            "last_assistant_message": "好的，我已經把設定改好了，接下來開一個新的 session 測試。" * 3,
            "stop_hook_active": False,
        },
        env,
    )
    assert res.returncode == 0 and res.stdout.strip() == ""


def test_project_can_turn_check_off(tmp_path, env):
    env["ASSISTANT_SPEAKER_FOR_C_LANGCHECK"] = "off"
    res = run({"session_id": "s1", "last_assistant_message": ENGLISH}, env)
    assert res.returncode == 0 and res.stdout.strip() == ""


@pytest.mark.parametrize("raw", ["", "not json", "{}", "[1, 2]"])
def test_bad_input_always_lets_claude_stop(env, raw):
    res = run(None, env, raw=raw)
    assert res.returncode == 0 and res.stdout.strip() == ""


def test_settings_command_survives_missing_project(env):
    """settings.json 裡的指令：專案被搬走時也必須回 0，不能變成 exit 2 擋住每個 session。"""
    command = '"/nonexistent/.venv/bin/python" "/nonexistent/hook-scripts/stop_hook.py" || true'
    from conftest import posix_shell

    res = subprocess.run([posix_shell("sh"), "-c", command], input="{}", capture_output=True, text=True)
    assert res.returncode == 0 and res.stdout.strip() == ""


def _write_jsonl(tmp_path, entries):
    path = tmp_path / "t.jsonl"
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + "\n", encoding="utf-8")
    return str(path)


def test_system_inserted_english_message_is_not_the_user_prompt(tmp_path, env):
    path = _write_jsonl(
        tmp_path,
        [
            {"type": "user", "message": {"content": "幫我查 Stop hook 的規格"}},
            {
                "type": "user",
                "isMeta": True,
                "message": {"content": "<system-reminder>\nWebFetch is not available directly in this context, use the Agent tool instead please.\n</system-reminder>"},
            },
        ],
    )
    res = run(
        {"session_id": "s1", "transcript_path": path, "last_assistant_message": ENGLISH},
        env,
    )
    assert json.loads(res.stdout)["decision"] == "block"


def test_speak_next_skips_its_own_turn(tmp_path, env, monkeypatch):
    import os

    monkeypatch.setenv("XDG_STATE_HOME", env["XDG_STATE_HOME"])
    from assistant_speaker_for_c import state

    state.set_speak_mode("s2", "next-pending")
    reply = "好的，已經設定好了，下一則回覆會念出來給你聽。" * 2
    payload = {"session_id": "s2", "last_assistant_message": reply}
    env["ASSISTANT_SPEAKER_FOR_C_VOICE"] = "Meijia"
    env["PATH"] = str(tmp_path) + os.pathsep + env["PATH"]  # 用假的 say，測試時不出聲
    fake_say = tmp_path / "say"
    fake_say.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_say.chmod(0o755)

    run(payload, env)
    assert state.speak_mode("s2") == "once"  # 第一次（設定那一輪）不念，只降級
    run(payload, env)
    assert state.speak_mode("s2") == "off"  # 第二次念了，開關歸零


@pytest.mark.parametrize("inserted", [
    {"isCompactSummary": True, "isVisibleInTranscriptOnly": True, "message": {"content": "This session is being continued from a previous conversation that ran out of context. " + ENGLISH}},
    {"isCompactSummary": True, "isVisibleInTranscriptOnly": True, "message": {"content": "先前的討論：README 要不要做英文版，還有簡體字的檢查。"}},
    {"message": {"content": "[SYSTEM NOTIFICATION]\nThis is an automated background-task event.\n<task-notification>\n<task-id>b1</task-id>\n<summary>Background command \"run the full test suite\" completed (exit code 0)</summary>\n</task-notification>"}},
])
def test_only_what_the_user_typed_can_ask_for_english(tmp_path, env, inserted):
    """長對話壓縮後的摘要、背景工作做完的通知也記成 user，但不是使用者打的。"""
    path = _write_jsonl(tmp_path, [
        {"type": "user", "message": {"content": "幫我重構結帳頁"}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "好，開始做。"}]}},
        {"type": "user", **inserted},
    ])
    res = run({"session_id": "s1", "transcript_path": path, "last_assistant_message": ENGLISH}, env)
    assert json.loads(res.stdout)["decision"] == "block"


def test_a_run_nobody_is_watching_is_not_checked(tmp_path, env):
    """claude -p 的輸出是給腳本讀的，退回重寫會讓它拿到另一種內容。"""
    payload = {"session_id": "s1", "transcript_path": _transcript(tmp_path, "寫提交訊息，只輸出訊息本身"), "last_assistant_message": ENGLISH}
    assert json.loads(run(payload, env | {"CLAUDE_CODE_SESSION_ATTENDED": "1"}).stdout)["decision"] == "block"
    res = run(payload, env | {"CLAUDE_CODE_SESSION_ATTENDED": "0"})
    assert res.returncode == 0 and res.stdout.strip() == ""


@pytest.mark.parametrize("first, added", [("幫我寫 README，用英文寫", "標題短一點"), ("幫我寫 README", "用英文寫")])
def test_a_request_for_english_counts_wherever_the_user_says_it(tmp_path, env, first, added):
    """Claude 做事途中又說了別的，開頭要求的英文仍然算數；途中才要求的也算。"""
    path = _write_jsonl(tmp_path, [
        {"type": "user", "message": {"content": first}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {}}]}},
        {"type": "attachment", "attachment": {"type": "queued_command", "commandMode": "prompt", "prompt": added, "origin": {"kind": "human"}}},
    ])
    assert run({"session_id": "s1", "transcript_path": path, "last_assistant_message": ENGLISH}, env).stdout.strip() == ""
