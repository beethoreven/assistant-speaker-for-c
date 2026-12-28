"""好幾個 session、儀表板同時寫同一份狀態檔。"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from assistant_speaker_for_c import features, handoff, state

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))


def run_together(code, count=6):
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    procs = [subprocess.Popen([sys.executable, "-c", code, str(n)], env=env, stderr=subprocess.PIPE, text=True) for n in range(count)]
    for p in procs:
        assert p.wait(30) == 0, p.stderr.read()


def test_simultaneous_writes_lose_nothing(tmp_path):
    folder = tmp_path / "todo.md"
    run_together(f"""
import sys
from pathlib import Path
from assistant_speaker_for_c import features, handoff
n = sys.argv[1]
for i in range(5):
    features.mark_run(f"job{{n}}")
    features.set_enabled(f"switch{{n}}", True)
    handoff.add_todos(Path({str(folder)!r}), [f"第 {{n}} 個 session 的第 {{i}} 項"])
""")
    root = state.state_dir()
    assert len(json.loads((root / "runs.json").read_text(encoding="utf-8"))) == 6
    assert len(json.loads((root / "features.json").read_text(encoding="utf-8"))) == 6
    assert len(handoff._read_todos(folder)) == 30
    assert not (root / "error.log").exists() and not list(root.glob("*.tmp"))


def test_multiline_todo_survives_later_changes(tmp_path):
    cwd = str(tmp_path / "proj")
    handoff._todo_command(["add", "第一行\n第二行"], cwd)
    handoff._todo_command(["add", "另一項"], cwd)
    assert handoff.todos(cwd) == ["第一行 第二行", "另一項"]


def conversation(tmp_path, start):
    path = tmp_path / "home" / ".claude" / "projects" / state.encode_path(start) / "sid.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in (
        {"type": "summary"},
        {"type": "user", "cwd": str(start), "message": {"content": "請做這件事"}},
        {"type": "assistant", "cwd": str(start / "backend"), "message": {"content": [{"type": "text", "text": "好"}]}},
    )), encoding="utf-8")
    return path


def test_handoff_belongs_to_the_folder_the_session_started_in(tmp_path, monkeypatch):
    start = tmp_path / "proj"
    (start / "backend").mkdir(parents=True)
    path = conversation(tmp_path, start)
    stray = handoff.project_dir(str(start / "backend"))  # 舊版留在子資料夾的那一份
    stray.mkdir(parents=True)
    (stray / "sid.md").write_text("舊的\n", encoding="utf-8")
    saved = handoff.save("sid", str(path), str(start / "backend"))
    assert saved.parent == handoff.project_dir(str(start)) and not (stray / "sid.md").exists()
    # 指令在子資料夾執行時也對到同一個專案；Stop hook 還沒記過這個 session 也找得到
    assert handoff.session_folder("sid", str(start / "backend")) == str(start)
    state.remember_transcript("sid", str(path))
    assert handoff.session_folder("sid", str(tmp_path)) == str(start)
    assert handoff.session_folder("unknown", str(start)) == str(start)


def test_day_records_use_local_midnight(tmp_path):
    folder = state.state_dir() / "handoffs" / "demo-1234"
    folder.mkdir(parents=True)
    for name, stamp in (("a", "2026-12-21 23:59:59"), ("b", "2026-12-22 00:00:00"), ("c", "2026-12-23 00:00:00")):
        (folder / f"{name}.md").write_text("x\n", encoding="utf-8")
        moment = time.mktime(time.strptime(stamp, "%Y-%m-%d %H:%M:%S"))
        os.utime(folder / f"{name}.md", (moment, moment))
    assert [p.stem for _, p in handoff.day_records("2026-12-22")] == ["b"]


def test_reading_waits_for_a_file_that_is_being_replaced(tmp_path, monkeypatch):
    """Windows 上別的程式正在換掉檔案的那一瞬間讀不到，等一下就好，不能當成壞掉。"""
    path, tries = tmp_path / "runs.json", []
    path.write_text("{}", encoding="utf-8")
    real = Path.read_text

    def busy_twice(self, *args, **kwargs):
        tries.append(1)
        if len(tries) < 3:
            raise PermissionError(13, "being replaced")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", busy_twice)
    assert state.read_text(path) == "{}" and len(tries) == 3


def test_logging_an_error_never_raises(tmp_path, monkeypatch):
    """記錄錯誤都在 except 裡呼叫：紀錄檔剛好被占著時再拋一次，外面的迴圈就停了。"""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    log = state.state_dir() / "error.log"
    log.write_text("x" * 200_001, encoding="utf-8")

    def busy(*args, **kwargs):
        raise PermissionError(13, "in use")

    monkeypatch.setattr(Path, "unlink", busy)
    state.log_error("test", RuntimeError("第一筆"))
    assert "第一筆" in log.read_text(encoding="utf-8")
    monkeypatch.setattr("builtins.open", busy)
    state.log_error("test", RuntimeError("第二筆"))
