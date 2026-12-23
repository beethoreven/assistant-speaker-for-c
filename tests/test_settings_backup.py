"""設定與紀錄的備份、換一台電腦拿回來，以及安裝檔的設定與移除。遠端是暫存資料夾裡的 bare repo。"""

import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from assistant_arthur import app_setup, avatar, backup, dashboard, features, install, prime_tts, settings_backup, state, tokenctl, voices, winsched
from assistant_arthur.modeling import characters, projects, vault

pytestmark = pytest.mark.skipif(sys.platform not in ("darwin", "win32"), reason="只有 Mac 和 Windows 有安裝檔")
RECORDS = f"records-{state.platform_name()}"


def git(*arguments):
    return subprocess.run(["git", *map(str, arguments)], check=True, capture_output=True, text=True).stdout


def use_home(monkeypatch, home):
    for name in ("HOME", "USERPROFILE"):  # Path.home() 在 Windows 看的是 USERPROFILE
        monkeypatch.setenv(name, str(home))
    return home


@pytest.fixture
def remote(tmp_path, monkeypatch):
    remote = tmp_path / "characters.git"
    git("init", "-q", "--bare", "-b", "main", remote)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    use_home(monkeypatch, tmp_path / "home")
    monkeypatch.setattr(vault, "address", lambda: str(remote))
    monkeypatch.setattr(vault, "_require_private", lambda url: None)
    monkeypatch.setattr(state, "notify", lambda *a: None)
    monkeypatch.setattr(tokenctl, "record_file", lambda: state.state_dir() / "token_record.md")
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "t")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "t@example.com")
    return remote


def put(name, text, changed=None):
    path = state.state_dir() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    if changed:
        os.utime(path, (changed, changed))
    return path


def everything():
    """使用者會在意的檔案 → 內容雜湊。"""
    root = state.state_dir()
    own = [p for p in root.rglob("*") if p.is_file() and p.relative_to(root).parts[0] not in ("character-backup", "before-restore") and p.suffix not in (".lock", ".log")]
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in own} 


@pytest.fixture
def full(remote):
    """一台用了一陣子的電腦。"""
    gold = characters.folder("gold")
    gold.mkdir(parents=True)
    (gold / "character.p2lrt").write_bytes(b"model")
    characters.save("gold", {"name": "金髮", "voice": voices.find("雲哲").id})
    voices.set_voice(voices.find("雲哲"))
    features.set_enabled("global_backup", True)
    features.set_enabled("records_backup", True)
    state.set_speech_rate("+25%")
    state.set_pause_ms(350)
    put("desktop.json", json.dumps({"avatar": "gold", "width": 300, "position": [1, 2]}))
    put("look.json", '{"chosen": "energy"}')
    put("token/projects.txt", f"{Path.home() / 'Codebase' / 'x'}\n")
    put("project-backups.json", '{"x": 1}')
    put("token/records.jsonl", '{"a": 1}\n')
    put("token/weekly.json", '[{"start": "2026-12-01", "cost": 5}]')
    put("token_record.md", "# 標題\n| 一 |\n")
    put("handoffs/x-1/old.md", "舊的", time.time() - 40 * 86400)
    put("handoffs/x-1/todo.md", "- 待辦")
    put("handoffs/x-1/key.md", "api_key = abcdefghijklmnopqrstuvwxyz123456")
    for name, step in (("20260101-aaaaaa", "waiting"), ("20260101-bbbbbb", "cutting")):
        put(f"modeling/{name}/project.json", json.dumps({"id": name, "name": name[-1], "step": step, "created": 1, "updated": time.time(), "revision": 1}))
        put(f"modeling/{name}/reference.jpg", "圖")


def test_everything_comes_back_on_a_clean_computer(full, remote):
    before = everything()
    old_time = (state.state_dir() / "handoffs/x-1/old.md").stat().st_mtime
    result = vault.backup()
    assert "金髮、設定" in result and "key.md" in result  # 像金鑰的不備份，而且要說
    state.remove_tree(state.state_dir())
    state.write_atomic(state.state_dir() / "desktop.json", '{"avatar": ""}')  # App 一打開就會寫一份預設的

    result = vault.restore(settings_too=True)
    assert "金髮" in result and "設定" in result
    after = everything()
    changed = {name for name in before if before[name] != after.get(name)}
    assert changed == {"handoffs/x-1/key.md", "modeling/20260101-bbbbbb/project.json"}
    assert abs((state.state_dir() / "handoffs/x-1/old.md").stat().st_mtime - old_time) < 2  # 接手工作時靠時間認最新的
    steps = {item["id"][-1]: item for item in projects.listing()}
    assert steps["a"]["step"] == "waiting" and steps["b"]["step"] == "failed"  # 切到一半的不能自己接著切
    assert voices.saved().name == "雲哲" and state.speech_rate() == "+25%" and features.switched_on("records_backup")
    assert list(state.state_dir().glob("before-restore/*/desktop.json"))
    assert vault.status()["pending"] == []


def test_a_backup_without_settings_says_so(full, remote, tmp_path):
    """只備份過人物的 repo（加上設定備份以前的）。"""
    vault.backup()
    old = tmp_path / "old"
    git("clone", "-q", remote, old)
    git("-C", old, "rm", "-rq", "settings")
    git("-C", old, "commit", "-q", "-m", "x")
    git("-C", old, "push", "-q")
    result = vault.restore(settings_too=True)
    assert "這台的設定沒有變" in result and "、設定" not in result and state.speech_rate() == "+25%"


def test_records_need_the_switch_and_leave_no_history(full, remote):
    vault.backup()
    names = lambda: git("-C", remote, "ls-tree", "-r", "--name-only", RECORDS)
    assert "handoffs/x-1/todo.md" in names()
    features.set_enabled("records_backup", False)
    vault.backup()
    assert "handoffs" not in names() and "token" not in names() and "modeling" in names()
    assert git("-C", remote, "rev-list", "--count", RECORDS).strip() == "1"


def test_moving_the_character_is_not_a_change_and_noon_leaves_characters_alone(full):
    vault.backup()
    put("desktop.json", json.dumps({"avatar": "gold", "width": 300, "position": [9, 9]}))
    assert vault.status()["pending"] == []
    characters.save("gold", {"name": "改名"})
    state.set_speech_rate("-5%")
    assert "設定" in vault.daily()
    assert vault.status()["pending"] == ["改名"]


def test_restoring_never_overwrites_newer_records(full):
    vault.backup()
    put("handoffs/x-1/todo.md", "- 新的")
    put("token/weekly.json", '[{"start": "2026-12-01", "cost": 9}, {"start": "2026-12-08", "cost": 1}]')
    put("token/records.jsonl", '{"b": 2}\n')
    state.set_speech_rate("-5%")
    vault.restore()
    root = state.state_dir()
    assert (root / "handoffs/x-1/todo.md").read_text(encoding="utf-8") == "- 新的" and state.speech_rate() == "-5%"
    assert [week["cost"] for week in json.loads((root / "token/weekly.json").read_text(encoding="utf-8"))] == [9, 1]
    assert (root / "token/records.jsonl").read_text(encoding="utf-8") == '{"a": 1}\n{"b": 2}\n'


def test_a_failed_voice_download_does_not_undo_the_rest(full, monkeypatch):
    voices._save_menu([*voices.menu(), next(v for v in voices.catalog() if v.source == "prime")])
    vault.backup()
    state.set_speech_rate("-5%")

    def broken():
        raise RuntimeError("沒有網路")

    monkeypatch.setattr(prime_tts, "install", broken)
    assert "沒有網路" in vault.restore(settings_too=True) and state.speech_rate() == "+25%"


def test_chat_can_be_hooked_up_on_a_computer_that_never_ran_claude(tmp_path, monkeypatch):
    use_home(monkeypatch, tmp_path / "home")
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setenv("ASSISTANT_ARTHUR_APP", str(tmp_path / "App" / (f"{avatar.NAME}.exe" if state.IS_WINDOWS else "App.app")))
    plugin, link, settings = avatar._plugin(), avatar.plugin_link(), tmp_path / "home/.claude/settings.json"
    plugin.mkdir(parents=True)
    (plugin / "register.ts").write_text("x", encoding="utf-8")
    avatar.apply_chat(True)
    avatar.apply_chat(True)  # 更新 App 之後會再掛一次
    assert (link / "register.ts").exists() and settings.read_text(encoding="utf-8").count("--ask") == 1
    avatar.apply_chat(False)
    assert not link.exists() and (plugin / "register.ts").exists() and "--ask" not in settings.read_text(encoding="utf-8")


def test_packaged_program_uses_its_own_clone(tmp_path, monkeypatch, remote):
    """裝在 App 裡的程式不是 git clone：全域備份要自己拿一份，放在使用者選的位置。"""
    monkeypatch.undo()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "t")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "t@example.com")
    program, seed = tmp_path / "program.git", tmp_path / "seed"
    git("init", "-q", "--bare", "-b", "main", program)
    git("clone", "-q", program, seed)
    (seed / "a").write_text("x")
    git("-C", seed, "add", "a")
    git("-C", seed, "commit", "-q", "-m", "x")
    git("-C", seed, "push", "-q", "origin", "HEAD:main")
    monkeypatch.setattr(state, "packaged", lambda: {"version": "1", "build": "b"})
    with pytest.raises(backup.BackupError, match="備份位置"):
        vault.address()
    chosen = {"owner": "t", "global": str(program), "characters": str(tmp_path / "program-characters.git")}
    put("backup-place.json", json.dumps(chosen))
    assert vault.address() == chosen["characters"]
    tree = backup.workspace()
    assert (tree / "a").exists() and tree.is_relative_to(state.state_dir()) and backup.output_root() == tree
    assert tokenctl.record_file() == state.state_dir() / "token_record.md" and state.codebase_dir() == Path.home() / "Codebase"


@pytest.fixture
def computer(tmp_path, monkeypatch):
    """一台乾淨的電腦，系統服務都是假的。"""
    use_home(monkeypatch, tmp_path / "home")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(app_setup.backup, "install_schedule", lambda: "已排程")
    monkeypatch.setattr(app_setup.dashboard, "install_service", lambda: "已啟動")
    return tmp_path / "home"


OPTIONAL = ("langcheck", "handoff", "backup", "usage")


def test_a_new_computer_starts_with_the_assistant_only(computer):
    state.state_dir()  # App 一打開就會建立，不能拿來判斷
    app_setup.set_up()
    assert features.enabled("speak") and features.switched_on("avatar_chat") and not any(features.enabled(key) for key in OPTIONAL)
    assert {p.name for p in (computer / ".claude/skills").iterdir()} == {"arthur", "speak"}
    features.set_enabled("handoff", True)
    app_setup.set_up()  # 更新 App 會再跑一次，選好的不能變
    assert features.enabled("handoff") and not features.enabled("usage") and (computer / ".claude/skills/work-journal").exists()


@pytest.mark.parametrize("trace", ["runs.json", "features.json", "settings"])
def test_someone_already_using_it_keeps_every_switch(computer, trace):
    if trace == "settings":
        install.install_settings(computer)
    else:
        put(trace, "{}")
    app_setup.set_up()
    assert all(features.enabled(key) for key in OPTIONAL)


def test_restoring_switches_never_touched_brings_back_the_defaults(computer, tmp_path):
    app_setup.set_up()
    saved = tmp_path / "saved"
    saved.mkdir()
    (saved / "rate").write_text("+25%", encoding="utf-8")  # 備份那台調過語速，沒動過開關
    settings_backup.restore(saved)
    assert all(features.enabled(key) for key in OPTIONAL) and (computer / ".claude/skills/handoff").exists()
    assert list(state.state_dir().glob("before-restore/*/features.json"))


def pretend_running_from(old, monkeypatch):
    """假裝目前的背景服務和排程跑的是 old 這一份程式。回傳之後對它們下的指令，不會真的執行。"""
    calls = []
    if state.IS_WINDOWS:
        def run(script, env):
            calls.append((env["AA_TASK"], script))
            return subprocess.CompletedProcess([], 0, base64.b64encode(str(old).encode()).decode() + "\n", "")

        monkeypatch.setattr(winsched, "_run", run)
    else:
        monkeypatch.setattr(app_setup.subprocess, "run", lambda command, **k: calls.append((Path(command[-1]).stem, command[1])))
        for path in (dashboard.plist_path(), backup.plist_path()):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"<plist><dict><key>WorkingDirectory</key><string>{old}</string></dict></plist>", encoding="utf-8")
    return calls


def test_set_up_and_take_down_leave_other_settings_alone(tmp_path, monkeypatch):
    home = use_home(monkeypatch, tmp_path / "home")
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(app_setup.backup, "install_schedule", lambda: "已排程")
    monkeypatch.setattr(app_setup.dashboard, "install_service", lambda: "已啟動")
    mine = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mine"}]}]}, "theme": "dark"}
    settings = home / ".claude" / "settings.json"
    settings.write_text(json.dumps(mine), encoding="utf-8")
    old = tmp_path / "old-repo"
    old.mkdir()
    (old / "token_record.md").write_text("舊的紀錄", encoding="utf-8")
    calls = pretend_running_from(old, monkeypatch)
    monkeypatch.setattr(tokenctl, "record_file", lambda: state.state_dir() / "token_record.md")

    app_setup.set_up()
    skill = home / ".claude/skills/speak"
    assert "stop_hook.py" in settings.read_text(encoding="utf-8") and (skill.is_symlink() or skill.is_junction())
    assert json.loads(app_setup.record().read_text(encoding="utf-8"))["program"] == str(state.REPO)
    assert tokenctl.record_file().read_text(encoding="utf-8") == "舊的紀錄"
    with monkeypatch.context() as broken:
        broken.setattr(app_setup, "_end_the_rest", lambda: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            app_setup.take_down()
    assert app_setup.record().exists()  # 沒移除完，還要能再按一次
    calls = pretend_running_from(state.REPO, monkeypatch)
    app_setup.take_down()
    assert json.loads(settings.read_text(encoding="utf-8")) == mine
    assert not list((home / ".claude/skills").iterdir()) and not dashboard.plist_path().exists() and not app_setup.record().exists()
    if state.IS_WINDOWS:
        assert [task for task, script in calls if "Unregister-ScheduledTask" in script] == ["dashboard", "global-backup"]
    else:
        assert calls == [(dashboard.LABEL, "bootout"), (backup.LABEL, "bootout")]
    assert tokenctl.record_file().exists()  # 資料不動
    shutil.rmtree(tmp_path / "state")  # App 把資料移到資源回收筒之後，解除安裝程式會再收尾一次
    app_setup.take_down()
    assert not (tmp_path / "state" / "assistant-arthur").exists()


def test_removing_the_app_leaves_another_copy_in_use_alone(tmp_path, monkeypatch):
    """裝了 App 之後又改回用 repo：移除 App 不能把 repo 掛好的 hook、skill 和服務一起拿掉。"""
    home = use_home(monkeypatch, tmp_path / "home")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = tmp_path / "repo"
    (repo / "skills/speak").mkdir(parents=True)
    (repo / "skills/speak/SKILL.md").write_text("x", encoding="utf-8")
    calls = pretend_running_from(repo, monkeypatch)
    with monkeypatch.context() as there:
        there.setattr(install, "REPO", repo)
        install.link_skills(home)
        install.install_settings(home)
    state.write_atomic(app_setup.record(), json.dumps({"program": str(repo), "build": ""}))
    before = (home / ".claude/settings.json").read_text(encoding="utf-8")
    app_setup.stop()
    app_setup.take_down()
    assert (home / ".claude/settings.json").read_text(encoding="utf-8") == before and (home / ".claude/skills/speak/SKILL.md").exists()
    assert app_setup.record().exists()
    changing = ("Stop-ScheduledTask", "Unregister-ScheduledTask", "bootout")
    assert not [call for call in calls if any(word in call[1] for word in changing)]


@pytest.mark.skipif(not state.IS_WINDOWS, reason="Mac 的服務不經過這裡")
def test_a_separate_state_folder_never_touches_the_real_tasks(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(state, "run_hidden", lambda *a, **k: pytest.fail("動到真正的排程了"))
    assert winsched.folder(dashboard.WINDOWS_TASK) is None and not winsched.exists(dashboard.WINDOWS_TASK)
    winsched.stop(dashboard.WINDOWS_TASK, ["x"])
    winsched.remove(dashboard.WINDOWS_TASK, ["x"])
    assert winsched.install(dashboard.WINDOWS_TASK, ["x"], done="好了") == "好了"


@pytest.fixture
def packaged(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("ASSISTANT_ARTHUR_CODEBASE", raising=False)
    use_home(monkeypatch, tmp_path / "home")
    monkeypatch.setattr(state, "packaged", lambda: {"version": "1", "build": "b", "origin": ""})


def test_projects_stay_where_the_old_repo_was(tmp_path, packaged, monkeypatch):
    """專案不一定在 ~/Codebase：從 repo 換成安裝檔的，要記得原本放在哪裡。"""
    repo, worktree = tmp_path / "Projects" / "assistant-arthur", tmp_path / "elsewhere" / "tree"
    (repo / ".git").mkdir(parents=True)
    worktree.mkdir(parents=True)
    (worktree / ".git").write_text("gitdir: x", encoding="utf-8")
    default = Path.home() / "Codebase"
    for nothing_to_learn in (None, state.REPO, worktree):
        monkeypatch.setattr(app_setup, "_program_of", lambda service: nothing_to_learn)
        app_setup.carry_over()
        assert state.codebase_dir() == default
    monkeypatch.setattr(app_setup, "_program_of", lambda service: repo)
    app_setup.carry_over()
    assert state.codebase_dir() == tmp_path / "Projects"
    shutil.rmtree(tmp_path / "Projects")  # 換了電腦或拔掉硬碟
    assert state.codebase_dir() == default


def test_the_project_folder_can_be_chosen(tmp_path, packaged):
    place = tmp_path / "我的專案"
    place.mkdir()
    assert dashboard.act("/api/codebase", {"path": str(place)})[0] == 200 and state.codebase_dir() == place
    assert dashboard.full_state()["codebase"] == {"path": str(place), "exists": True}
    for wrong in ("", "相對路徑", str(tmp_path / "沒有"), str(place.anchor)):
        assert dashboard.act("/api/codebase", {"path": wrong})[0] == 400
    assert state.codebase_dir() == place


def test_running_from_a_repo_inside_another_repo(tmp_path, packaged, monkeypatch):
    """程式的 repo 是別的 repo 的 submodule 時，專案在外面那個 repo 的旁邊。"""
    monkeypatch.setattr(state, "packaged", lambda: None)
    monkeypatch.setattr(state, "REPO", tmp_path / "code" / "outer" / "program")
    assert state.codebase_dir() == tmp_path / "code" / "outer"
    (tmp_path / "code" / "outer" / ".git").mkdir(parents=True)
    assert state.codebase_dir() == tmp_path / "code"


def test_restoring_keeps_this_computers_project_folder(tmp_path, packaged):
    here, saved = tmp_path / "here", tmp_path / "backup" / state.platform_name()
    here.mkdir()
    saved.mkdir(parents=True)
    state.write_atomic(state.codebase_file(), f"{here}\n")
    (saved / "codebase.txt").write_text(f"{tmp_path / 'other-computer'}\n", encoding="utf-8")
    settings_backup.restore(saved)
    assert state.codebase_dir() == here
    (tmp_path / "other-computer").mkdir()
    settings_backup.restore(saved)
    assert state.codebase_dir() == tmp_path / "other-computer"


def test_a_folder_that_cannot_be_opened_is_left_as_it_is(tmp_path, monkeypatch):
    """Mac 上打不開資料夾時，rmtree 交給我們處理的是 os.open：不能拋例外，也不能改它的權限。"""
    monkeypatch.setattr(shutil, "rmtree", lambda path, onexc: onexc(os.open, str(path), PermissionError()))
    changed = []
    monkeypatch.setattr(os, "chmod", lambda *a: changed.append(a))
    state.remove_tree(tmp_path)
    assert not changed
