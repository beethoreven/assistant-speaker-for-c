"""不該執行的程式、不該讀的資料夾。"""

import os
import subprocess
from pathlib import Path

import pytest

from assistant_speaker_for_c import backup, state, token_usage as tu, tokenctl
from conftest import posix_shell

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def places(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "Codebase").mkdir(parents=True)
    for name in ("HOME", "USERPROFILE", "ASSISTANT_SPEAKER_FOR_C_HOME"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("ASSISTANT_SPEAKER_FOR_C_CODEBASE", str(home / "Codebase"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return home


def off_limits(*lines):
    state.config_dir().mkdir(parents=True)
    (state.config_dir() / "off-limits.txt").write_text("# 不碰的\n" + "\n".join(lines) + "\n", encoding="utf-8")


@pytest.mark.parametrize("script, args", [
    ("handoff/handoffctl", ["todo", "list"]), ("work-journal/handoffctl", ["journal"]),
    ("start-record-token/tokenctl", ["projects"]), ("stop-record-token/tokenctl", ["projects"]),
])
def test_wrapper_ignores_same_named_modules_in_the_current_folder(tmp_path, script, args):
    """在別人的專案裡執行時，不能載入那個資料夾裡同名的 .py。"""
    repo = tmp_path / "someone-elses-repo"
    (repo / "assistant_speaker_for_c").mkdir(parents=True)
    trap = "import pathlib; pathlib.Path('ran').write_text('x')\n"
    for name in ("hashlib.py", "json.py", "assistant_speaker_for_c/__init__.py"):
        (repo / name).write_text(trap, encoding="utf-8")
    done = subprocess.run([posix_shell(), str(ROOT / "skills" / script), *args], cwd=repo, env=dict(os.environ),
                          capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    assert not (repo / "ran").exists()


@pytest.mark.skipif(state.IS_WINDOWS, reason="Windows 的使用者資料夾本來就只有自己進得去")
def test_nobody_else_can_look_into_what_is_kept(tmp_path):
    folder, config = tmp_path / "state" / "assistant-speaker-for-c", state.config_dir()
    mode = lambda path: path.stat().st_mode & 0o777
    assert state.state_dir() == folder and mode(folder) == 0o700
    folder.chmod(0o755)  # 以前的版本建立的
    config.mkdir(parents=True)
    config.chmod(0o755)
    state.cleanup()
    assert mode(folder) == mode(config) == 0o700


def test_folder_holding_every_project_is_not_a_project(places):
    code = places / "Codebase"
    refused = tokenctl.add_projects([str(code), str(places), str(places.parent), str(code / "demo")])
    assert refused == [str(code), str(places), str(places.parent)] and tokenctl.projects() == [str(code / "demo")]
    # 舊名單裡已經有上層資料夾時，也只算它自己，不算底下的專案
    root = tu.projects_root()
    for folder in (code, code / "demo"):
        (root / tu.encode(str(folder))).mkdir(parents=True)
        (root / tu.encode(str(folder)) / "s.jsonl").write_text("", encoding="utf-8")
    assert [p.parent.name for p in tu.project_sessions([str(code)])] == [tu.encode(str(code))]


def test_off_limits_folder_is_left_alone(places, tmp_path):
    off_limits("private")
    code = places / "Codebase"
    for name in ("private", "private-sub", "demo"):
        (code / name).mkdir()
        memory = places / ".claude" / "projects" / tu.encode(str(code / name)) / "memory"
        memory.mkdir(parents=True)
        (memory / "MEMORY.md").write_text("- 記憶\n", encoding="utf-8")
    backup.build(places, tmp_path / "gb")
    assert [p.name for p in (tmp_path / "gb/claude/memory").iterdir()] == ["demo"]
    assert "不碰" in backup.project_backup(code / "private", push=False)
    assert tokenctl.add_projects([str(code / "private")]) == [str(code / "private")]
