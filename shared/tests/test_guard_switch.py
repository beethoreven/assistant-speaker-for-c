"""金鑰檔防護的開關：hook 在不在 Claude Code 的設定檔裡，就是開著或關著；關掉和暫時開放只有使用者能做。"""

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from assistant_speaker_for_c import app_setup, consolectl, avatar, backup, credential_guard, credentialctl, dashboard, features, full_restore, install, state

GUARD = features.GUARD


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    place = tmp_path / "home"
    (place / ".claude").mkdir(parents=True)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(place))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(avatar, "running", lambda: False)
    monkeypatch.setattr(avatar, "apply", lambda on: "")
    state.write_atomic(app_setup.record(), json.dumps({"program": str(state.REPO), "build": ""}))  # 這台用的就是這一份
    return place


def settings() -> dict:
    return json.loads((Path.home() / ".claude" / "settings.json").read_text(encoding="utf-8"))


def write(value) -> None:
    (Path.home() / ".claude" / "settings.json").write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")


def skill() -> Path:
    return Path.home() / ".claude" / "skills" / credential_guard.SKILL


def hooks() -> list[dict]:
    return [entry for entry in settings().get("hooks", {}).get("PreToolUse", []) if credential_guard.MARKER in json.dumps(entry)]


def test_it_starts_off_and_the_hook_comes_and_goes(capsys):
    mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "my-own-guard"}]}
    write({"theme": "dark", "hooks": {"PreToolUse": [mine]}})
    install.link_skills(Path.home())
    assert not features.enabled(GUARD) and not skill().exists() and not hooks()
    assert consolectl.main(["on", "金鑰檔防護"]) == 0
    assert features.enabled(GUARD) and (skill() / "SKILL.md").is_file()
    assert len(hooks()) == 1 and hooks()[0]["matcher"] == ".*" and hooks()[0]["hooks"][0]["command"].endswith(("|| true", "exit 0"))
    assert GUARD not in features._read("features.json")  # 只有一個地方記著，不會兩邊不一樣
    assert credentialctl.main(["off"]) == 0 and "關掉了" in capsys.readouterr().out
    assert not features.enabled(GUARD) and not skill().exists() and settings()["hooks"]["PreToolUse"] == [mine] and settings()["theme"] == "dark"


def test_only_the_user_can_switch_it_off(capsys):
    features.set_enabled(GUARD, True)
    assert consolectl.main(["off", "金鑰檔防護"]) == 1 and "只有你能關" in capsys.readouterr().out
    assert consolectl.main(["all-off"]) == 0
    said = capsys.readouterr().out
    assert "金鑰檔防護：" in said and "只有你能關" in said
    assert features.enabled(GUARD) and not features.enabled("langcheck")
    code, reply = dashboard.act("/api/feature", {"key": GUARD, "on": False})
    assert code == 409 and "只有你能關" in reply["error"] and features.enabled(GUARD)
    credentialctl.main(["off"])
    assert GUARD not in features.set_all(False) and dashboard.act("/api/feature", {"key": GUARD, "on": True})[0] == 200
    assert features.enabled(GUARD)


def test_a_new_computer_starts_without_it():
    features.start_fresh()
    assert GUARD not in features._read("features.json") and not features.enabled(GUARD)


def test_opening_for_a_while(capsys):
    assert credentialctl.main(["open", "60"]) == 1 and "沒有打開" in capsys.readouterr().out
    assert not Path(credential_guard.timer_file()).exists()
    features.set_enabled(GUARD, True)
    assert credentialctl.main(["open", "2h"]) == 0 and "暫時開放到" in capsys.readouterr().out
    assert 7100 < credential_guard.open_until() - time.time() <= 7200
    row = next(row for row in dashboard.features_state() if row["key"] == GUARD)
    assert row["on"] and row["open_until"] == credential_guard.open_until()
    for wrong in ("25h", "abc", "0"):
        assert credentialctl.main(["open", wrong]) == 1 and "24 小時" in capsys.readouterr().out
    assert credential_guard.open_until()  # 寫錯時間不影響正在開放的
    assert credentialctl.main(["close"]) == 0 and not credential_guard.open_until()
    credentialctl.main(["open"])
    credentialctl.main(["off"])
    features.set_enabled(GUARD, True)
    assert not credential_guard.open_until()  # 關掉再打開，不會還開放著


def test_the_screen_follows_the_settings_file():
    on = lambda: next(row["on"] for row in dashboard.features_state() if row["key"] == GUARD)
    assert not on()
    features.set_enabled(GUARD, True)
    assert on()
    write({**settings(), "disableAllHooks": True})  # 使用者自己改的：掛著也不會執行，不能說開著
    assert not on()
    code, reply = dashboard.act("/api/feature", {"key": GUARD, "on": True})
    assert code == 409 and "disableAllHooks" in reply["error"]
    write("{壞掉")
    assert not on() and dashboard.act("/api/feature", {"key": GUARD, "on": True})[0] == 409
    assert GUARD in features.set_all(True)


def test_updating_keeps_it_on_and_points_to_the_new_program(tmp_path):
    install.install_settings(Path.home())
    assert not hooks()  # 安裝不會替人打開
    old = install._command(credential_guard.MARKER).replace(state.REPO.as_posix(), "/old/place")
    write({"hooks": {"PreToolUse": [{"matcher": ".*", "hooks": [{"type": "command", "command": old, "timeout": 15}]}]}})
    assert features.enabled(GUARD)
    assert "PreToolUse（更新路徑）" in install.install_settings(Path.home())
    assert len(hooks()) == 1 and "/old/place" not in json.dumps(hooks()) and "沒有變更" in install.install_settings(Path.home())
    install.change_settings(Path.home(), install.drop_hooks)
    assert not hooks()  # 移除時一起拿掉


def test_the_skill_the_user_already_had_is_kept_aside(tmp_path):
    skill().mkdir(parents=True)
    (skill() / "SKILL.md").write_text("自己裝的", encoding="utf-8")
    install.link_skills(Path.home())
    assert (skill() / "SKILL.md").read_text(encoding="utf-8") == "自己裝的"  # 還沒打開就不動它
    features.set_enabled(GUARD, True)
    assert "credentialctl" in (skill() / "SKILL.md").read_text(encoding="utf-8")
    kept = list((Path.home() / ".claude" / "skills-backup").glob(f"{credential_guard.SKILL}-*/SKILL.md"))
    assert [one.read_text(encoding="utf-8") for one in kept] == ["自己裝的"]


def test_another_state_folder_never_touches_the_real_settings(monkeypatch):
    monkeypatch.setattr(state, "real_home", lambda: True)
    with pytest.raises(ValueError, match="測試用"):
        features.set_enabled(GUARD, True)
    assert not (Path.home() / ".claude" / "settings.json").exists()


# ---- 還原 ----

@pytest.mark.parametrize("saved", [{"language": "zh"}, {"disableAllHooks": True, "language": "zh"},
                                   {"hooks": {"PreToolUse": [{"matcher": ".*", "hooks": [{"type": "command", "command": '"/old/.venv/bin/python" "/old/hook-scripts/credential_hook.py" || true'}]}]}, "language": "zh"}])
def test_restoring_the_settings_keeps_it_on(tmp_path, saved):
    source, target = tmp_path / "saved.json", Path.home() / ".claude" / "settings.json"
    source.write_text(json.dumps(saved), encoding="utf-8")
    write({"theme": "dark"})
    full_restore._put("settings", source, target, Path.home(), tmp_path / "old")
    assert not hooks()  # 這台沒開、備份裡是舊的位置：不能留下一個不會執行的
    write({"theme": "dark"})
    features.set_enabled(GUARD, True)
    full_restore._put("settings", source, target, Path.home(), tmp_path / "old")
    assert features.enabled(GUARD) and len(hooks()) == 1 and settings()["language"] == "zh" and "/old/" not in json.dumps(hooks())
    credentialctl.main(["off"])
    assert backup._keep_guard(json.dumps(saved), Path.home()) == json.dumps(saved)
    features.set_enabled(GUARD, True)
    assert install.guarded(json.loads(backup._keep_guard(json.dumps(saved), Path.home())))
    with pytest.raises(backup.BackupError, match="失效"):
        backup._keep_guard("{", Path.home())


def test_the_wrapper_runs_the_switch(home):
    from conftest import posix_shell

    script = state.REPO / "skills" / credential_guard.SKILL / "credentialctl"
    done = subprocess.run([posix_shell(), str(script), "status"], capture_output=True, text=True, encoding="utf-8", env=dict(os.environ))
    assert done.returncode == 0 and "沒有打開" in done.stdout
