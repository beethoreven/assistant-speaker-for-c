"""總開關與 /assistant-speaker-for-c 控制台。"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from assistant_speaker_for_c import consolectl, avatar, dashboard, features, install, state

ROOT = Path(__file__).resolve().parent.parent
ENGLISH = (
    "I found the Stop hook documentation. The hook receives last_assistant_message "
    "and stop_hook_active, and it can block stopping by printing a JSON object with "
    "decision set to block. Multiple hooks run in parallel and the default timeout "
    "is six hundred seconds."
)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def choose_a_place():
    place = {"owner": "t", "global": "https://example.com/x.git", "characters": "https://example.com/x.git"}
    (state.state_dir() / "backup-place.json").write_text(json.dumps(place), encoding="utf-8")


def test_defaults_existing_on_new_off():
    assert features.enabled("langcheck") and features.enabled("handoff") and features.enabled("speak")
    assert not features.enabled("step_announce")


def test_toggle_by_chinese_name(capsys):
    assert consolectl.main(["off", "語言檢查"]) == 0
    assert not features.enabled("langcheck")
    assert consolectl.main(["on", "念步驟名稱"]) == 0
    assert features.enabled("step_announce")
    assert consolectl.main(["off", "不存在"]) == 1


def test_child_needs_parent(capsys):
    features.set_enabled("speak", False)
    assert consolectl.main(["on", "念步驟名稱"]) == 1
    assert "朗讀" in capsys.readouterr().out and not features.switched_on("step_announce")
    features.set_enabled("step_announce", True)
    assert not features.enabled("step_announce")
    consolectl.main(["list"])
    assert "「朗讀」關著，鎖定為關" in capsys.readouterr().out


def test_all_off_and_on(capsys):
    choose_a_place()
    features.set_all(False)
    assert not any(features.enabled(f.key) for f in features.FEATURES)
    assert consolectl.main(["all-on"]) == 0 and capsys.readouterr().out == "所有外掛功能都已開啟。\n"
    assert all(features.enabled(f.key) for f in features.FEATURES if "avatar" not in (f.key, f.parent))  # 人物看 App 有沒有開著


def test_all_on_skips_what_cannot_be_on_yet(capsys):
    features.set_all(False)
    assert consolectl.main(["all-on"]) == 0
    said = capsys.readouterr().out
    backups = {"backup", "global_backup", "records_backup"}
    assert {f.key for f in features.FEATURES if f"- {f.name}：" in said} == backups and "GitHub" in said and "要先打開「備份」" in said
    assert not any(features.switched_on(key) for key in backups)
    assert all(features.enabled(f.key) for f in features.FEATURES if f.key not in backups and "avatar" not in (f.key, f.parent))
    choose_a_place()
    assert features.set_all(True) == {} and all(features.enabled(key) for key in backups)


@pytest.fixture
def linked(tmp_path, monkeypatch):
    """這台裝的就是這一份程式。回傳 ~/.claude/skills 裡有哪些。"""
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / "home"))
    (state.state_dir() / "installed.json").write_text(json.dumps({"program": str(state.REPO), "build": ""}), encoding="utf-8")
    install.link_skills(Path.home())
    return lambda: {p.name for p in (Path.home() / ".claude" / "skills").iterdir()}


def test_skills_come_and_go_with_their_switch(linked):
    choose_a_place()
    everything = linked()
    guard = {"auto-block-credential"}  # 預設關著
    assert everything | guard == {p.parent.name for p in (ROOT / "skills").glob("*/SKILL.md")} and not everything & guard
    features.set_enabled("handoff", False)
    assert everything - linked() == {"handoff", "work-journal"}
    mine = Path.home() / ".claude" / "skills" / "handoff"
    mine.mkdir()  # 使用者自己放的同名 skill 不動
    features.set_all(False)
    assert linked() == {"assistant-speaker-for-c", "speak", "handoff"} and mine.is_dir()
    mine.rmdir()
    features.set_all(True)
    assert linked() == everything | guard


def test_another_copy_of_the_program_leaves_the_skills_alone(linked):
    (state.state_dir() / "installed.json").write_text(json.dumps({"program": "/somewhere/else", "build": ""}), encoding="utf-8")
    before = linked()
    features.set_all(False)
    assert linked() == before


def test_backup_needs_a_place_first(capsys):
    features.set_enabled("backup", False)
    assert consolectl.main(["on", "備份"]) == 1 and "GitHub" in capsys.readouterr().out
    status, answer = dashboard.act("/api/feature", {"key": "backup", "on": True})  # App 拿到的
    assert status == 409 and list(answer) == ["error"] and "GitHub" in answer["error"]
    assert not features.enabled("backup") and features.locked_by("global_backup").key == "backup"
    features.set_enabled("backup", True)  # 還不能選位置的舊版本就開著了
    assert consolectl.main(["on", "全域備份"]) == 1 and "GitHub" in capsys.readouterr().out
    choose_a_place()
    assert consolectl.main(["on", "備份"]) == 0 and features.enabled("backup")
    assert dashboard.act("/api/feature", {"key": "global_backup", "on": True}) == (200, {"ok": True})


def test_the_switch_counts_even_if_claude_codes_settings_are_broken(monkeypatch):
    def broken(on):
        raise ValueError("Claude Code 的設定檔第 1 行附近不是正確的 JSON，所以沒有改它。")

    monkeypatch.setattr(avatar, "apply_chat", broken)
    features.set_enabled("avatar_chat", True)
    assert features.switched_on("avatar_chat") and "沒有改它" in (state.state_dir() / "error.log").read_text(encoding="utf-8")


def test_corrupt_file_falls_back_to_defaults():
    (state.state_dir() / "features.json").write_text("{壞掉", encoding="utf-8")
    assert features.enabled("langcheck") and not features.enabled("step_announce")


def test_list_shows_last_run(capsys):
    features.mark_run("handoff")
    consolectl.main(["list"])
    out = capsys.readouterr().out
    assert "【開】交接紀錄" in out and "還沒跑過" in out and out.count("    上次執行：") == len(features.FEATURES) and "/handoff、/work-journal（跟著這個開關）" in out and "- /speak：" in out and "- /handoff：" not in out


def _stop(payload, tmp_path):
    import os

    env = dict(os.environ, XDG_STATE_HOME=str(tmp_path / "state"))
    env.pop("ASSISTANT_SPEAKER_FOR_C_LANGCHECK", None)
    return subprocess.run(
        [sys.executable, str(ROOT / "hook-scripts" / "stop_hook.py")],
        input=json.dumps(payload), capture_output=True, text=True, env=env,
    )


def test_stop_hook_respects_langcheck_switch(tmp_path):
    payload = {"session_id": "s1", "last_assistant_message": ENGLISH, "stop_hook_active": False}
    assert "block" in _stop(payload, tmp_path).stdout
    features.set_enabled("langcheck", False)
    assert _stop(payload, tmp_path).stdout == ""


def test_prompt_hook_silent_when_speak_switch_off(tmp_path):
    import os

    state.set_speak_mode("s1", "on")
    env = dict(os.environ, XDG_STATE_HOME=str(tmp_path / "state"))
    run = lambda: subprocess.run(
        [sys.executable, str(ROOT / "hook-scripts" / "prompt_hook.py")],
        input=json.dumps({"session_id": "s1"}), capture_output=True, text=True, env=env,
    ).stdout
    assert "我做了什麼" in json.loads(run())["hookSpecificOutput"]["additionalContext"]
    features.set_enabled("speak", False)
    assert run() == ""
