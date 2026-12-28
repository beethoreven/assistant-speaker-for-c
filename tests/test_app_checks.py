"""App 打開時的兩件事：有沒有能用的 Claude Code、有沒有新版。"""

import io
import json
import subprocess
import time
from pathlib import Path

import pytest

from assistant_speaker_for_c import app_setup, claude_code, dashboard, features, install, speech, state, updates, winsched


@pytest.fixture
def mac(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return tmp_path


def says(monkeypatch, text):
    monkeypatch.setattr(claude_code, "_ask", lambda: text)


DESKTOP = ("local/Claude-Data/Claude-abc", "roaming/Claude") if state.IS_WINDOWS else ("Library/Application Support/Claude",)


def used_desktop(mac, place):
    folder = mac / place / "claude-code-sessions" / "a" / "b"
    folder.mkdir(parents=True)
    (folder / "local_1.json").write_text("{}")


@pytest.mark.parametrize("text, expected", [
    (None, "missing"),
    ('{"loggedIn": true, "subscriptionType": "max"}', "ready"),
    ('{"loggedIn": true, "authMethod": "api_key"}', "ready"),  # 沒有方案、用 API key 的也能用
    ('歡迎回來 {x\n{"loggedIn": false}\n', "unknown"),
    ('歡迎回來\n{"loggedIn": false}\n', "signed_out"),
    ("error: unknown command 'auth'", "unknown"),  # 查不出來不能鎖
    ('{"loggedIn": "?"}', "unknown"),
])
def test_only_a_sure_no_locks_the_app(mac, monkeypatch, text, expected):
    says(monkeypatch, text)
    assert claude_code.status() == expected


@pytest.mark.parametrize("place", DESKTOP)
@pytest.mark.parametrize("text", [None, '{"loggedIn": false}'])
def test_desktop_only_users_are_let_in(mac, monkeypatch, text, place):
    says(monkeypatch, text)
    used_desktop(mac, place)
    assert claude_code.status() == "ready"


def test_a_hung_shell_does_not_lock(mac, monkeypatch):
    def hang(*args, **kwargs):
        raise subprocess.TimeoutExpired("zsh", 1)

    monkeypatch.setattr(state, "run_limited", hang)
    monkeypatch.setattr(claude_code.shutil, "which", lambda name: "claude")
    assert claude_code.status() == "unknown"


def test_the_app_gets_one_word(mac, monkeypatch, capsys):
    says(monkeypatch, None)
    assert app_setup.main(["claude"]) == 0 and capsys.readouterr().out == "missing\n"
    assert app_setup.main(["fresh"]) == 0 and capsys.readouterr().out in ("yes\n", "no\n")


@pytest.fixture
def release(mac, monkeypatch):
    """GitHub 上最新的 Release；放例外就是查不到。"""
    answer = {"tag_name": "v0.2.0", "html_url": f"https://github.com/{updates.REPO}/releases/tag/v0.2.0"}
    box = {"answer": answer, "asked": 0}

    def urlopen(request, timeout):
        box["asked"] += 1
        if isinstance(box["answer"], Exception):
            raise box["answer"]
        return io.BytesIO(json.dumps(box["answer"]).encode())

    class Later:
        def __init__(self, seconds, what, args):
            box["later"] = lambda: what(*args)

        def start(self):
            pass

    monkeypatch.setattr(updates.threading, "Timer", Later)
    monkeypatch.setattr(updates.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(state, "packaged", lambda: {"version": "0.1.10", "build": "b"})
    return box


def test_a_newer_release_is_shown_and_asked_once_a_day(release, monkeypatch):
    updates.check()
    updates.check()
    assert release["asked"] == 1 and updates.newer()["version"] == "0.2.0"
    assert dashboard.full_state()["update"]["url"].endswith("v0.2.0")
    later = time.time() + updates.EVERY + 1
    monkeypatch.setattr(updates.time, "time", lambda: later)
    release["answer"] = OSError("沒有網路")
    updates.check()
    assert release["asked"] == 2 and updates.newer()["version"] == "0.2.0"  # 這次查不到，上次的還在


@pytest.mark.parametrize("trouble", [OSError("沒有網路"), updates.http.client.IncompleteRead(b"")])
def test_no_answer_does_not_count_as_checked(release, trouble):
    answer, release["answer"] = release["answer"], trouble
    updates.check()
    again = release.pop("later")  # 剛開機網路還沒好：過幾分鐘單獨再試一次
    again()
    assert release["asked"] == 2 and "later" not in release and updates.newer() is None  # 只多試一次，不會一直問
    release["answer"] = answer
    updates.check()  # 背景工作的下一輪，還不到一天
    assert release["asked"] == 3 and updates.newer()["version"] == "0.2.0"
    updates.check()
    assert release["asked"] == 3


@pytest.mark.parametrize("answer", [
    {"tag_name": "v0.1.9", "html_url": f"https://github.com/{updates.REPO}/x"},
    {"tag_name": "v0.1.10", "html_url": f"https://github.com/{updates.REPO}/x"},
    {"tag_name": "nightly", "html_url": f"https://github.com/{updates.REPO}/x"},
    {"tag_name": "v9.0.0", "html_url": "https://example.com/x"},
    {"message": "Not Found"},
    [],
])
def test_nothing_is_shown_without_a_real_newer_release(release, answer):
    release["answer"] = answer
    updates.check()
    assert updates.newer() is None


def test_running_from_the_repo_never_asks(release, monkeypatch):
    monkeypatch.setattr(state, "packaged", lambda: None)
    updates.check()
    assert release["asked"] == 0 and updates.newer() is None


@pytest.mark.parametrize("read, expected", [
    (lambda: features.switched_on("langcheck"), False),
    (lambda: features.last_run("handoff"), 5),
    (lambda: updates._read()["version"], "9"),
    (install.in_use, True),
    (app_setup._in_use, str(state.REPO)),
    (state.codebase_dir, Path(__file__).parent),
    (state.speech_rate, "+15%"),
    (state.pause_ms, 300),
])
def test_a_file_being_replaced_is_read_again(mac, monkeypatch, read, expected):
    """Windows 上，別的程式正在換掉這個檔案的那一瞬間，讀它會 PermissionError。"""
    monkeypatch.delenv("ASSISTANT_SPEAKER_FOR_C_CODEBASE", raising=False)
    for name, text in {"features.json": '{"langcheck": false}', "runs.json": '{"handoff": 5}', updates.FILE: '{"version": "9"}',
                       "installed.json": json.dumps({"program": str(state.REPO)}), "codebase.txt": f"{Path(__file__).parent}\n", "rate": "+15%", "pause": "300"}.items():
        (state.state_dir() / name).write_text(text, encoding="utf-8")
    real, busy = Path.read_text, [PermissionError(), PermissionError()]

    def read_text(self, *args, **kwargs):
        if busy:
            raise busy.pop()
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    assert read() == expected and not busy


def test_the_error_log_never_holds_the_text_that_could_not_be_read(mac):
    secret = "".join(["不能", "外流"])
    for wrong in (lambda: secret.encode("ascii"), lambda: secret.encode("utf-16").decode("utf-8")):
        with pytest.raises(UnicodeError) as error:
            wrong()
        state.log_error("test", error.value)
    state.log_error("test", ValueError("一般的錯誤"))
    log = (state.state_dir() / "error.log").read_text(encoding="utf-8")
    assert "UnicodeEncodeError: " in log and "UnicodeDecodeError: " in log and "ValueError('一般的錯誤')" in log
    assert secret not in log and repr(secret.encode("utf-16")) not in log


@pytest.mark.skipif(not state.IS_WINDOWS, reason="Mac 沒有這些程式")
def test_windows_tools_are_never_looked_up_in_the_current_folder(mac, monkeypatch):
    used = [winsched.POWERSHELL[0]]

    def run(args, **kwargs):
        used.append(args[0])
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(state, "run_hidden", run)
    state.notify("標題", "內容")
    speech._builtin("一句話")
    monkeypatch.setattr(state, "pid_alive", lambda pid: False)
    speech._kill(1)
    with pytest.raises(subprocess.TimeoutExpired):
        state.run_limited([str(state.venv_python()), "-c", "import time; time.sleep(1)"], timeout=0.1)
    assert [Path(program).name for program in used] == ["powershell.exe", "powershell.exe", "powershell.exe", "taskkill.exe", "taskkill.exe"]
    assert all(Path(program).is_absolute() and Path(program).is_file() for program in used)
