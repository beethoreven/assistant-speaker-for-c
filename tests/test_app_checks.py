"""App 打開時的兩件事：有沒有能用的 Claude Code、有沒有新版。"""

import io
import json
import subprocess
import time

import pytest

from assistant_arthur import app_setup, claude_code, dashboard, state, updates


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
