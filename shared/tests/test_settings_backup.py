"""設定與紀錄的備份、換一台電腦拿回來，以及安裝檔的設定與移除。遠端是暫存資料夾裡的 bare repo。"""

import base64
import errno
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import make_link

from assistant_speaker_for_c import app_setup, avatar, backup, dashboard, features, github, install, prime_tts, settings_backup, state, tokenctl, voices, winsched
from assistant_speaker_for_c.modeling import characters, projects, vault

pytestmark = pytest.mark.skipif(sys.platform not in ("darwin", "win32"), reason="只有 Mac 和 Windows 有安裝檔")
IN = f"{github.INSIDE}/".lstrip("/")  # 備份在 repo 裡的哪個資料夾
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
    own = [p for p in root.rglob("*") if p.is_file() and p.relative_to(root).parts[0] not in (github.NAME, "before-restore") and p.suffix not in (".lock", ".log")]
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
    git("-C", old, "rm", "-rq", f"{IN}settings")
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


def test_a_newer_readme_waits_for_a_real_change(full, remote, monkeypatch):
    """兩台的版本不同時，各自的說明不一樣：一直換成自己的，每天都會多一個提交。"""
    vault.backup()
    before = git("-C", remote, "rev-parse", "main")
    monkeypatch.setattr(settings_backup, "README", "# new\n")
    assert "沒有新的變更" in vault.daily() and git("-C", remote, "rev-parse", "main") == before
    state.set_speech_rate("-5%")
    vault.daily()
    assert git("-C", remote, "show", f"main:{IN}settings/README.md") == "# new\n"


def test_problems_at_noon_are_always_told(full, monkeypatch):
    told = []
    monkeypatch.setattr(state, "notify", lambda title, message: told.append(message))
    assert "key.md" in vault.daily() and "key.md" in told.pop()  # 有檔案沒備份

    def locked(target):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(settings_backup, "save_records", locked)
    said = vault.daily()
    assert "備份失敗" in said and "正被別的程式使用" in told.pop() and "Access" not in said
    assert "PermissionError" in (state.state_dir() / "error.log").read_text(encoding="utf-8")


def test_a_file_in_use_does_not_stop_the_other_records(full, tmp_path, monkeypatch):
    read = Path.read_bytes

    def busy(path):
        if path.name == "old.md":
            raise PermissionError(13, "Access is denied")
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", busy)
    skipped = settings_backup.save_records(tmp_path / "saved")
    assert [one for one in skipped if "key.md" not in one] == ["handoffs/x-1/old.md：正被別的程式使用"]
    assert (tmp_path / "saved/handoffs/x-1/todo.md").exists() and not (tmp_path / "saved/handoffs/x-1/old.md").exists()
    assert list(json.loads((tmp_path / "saved/times.json").read_text(encoding="utf-8"))) == ["handoffs/x-1/todo.md"]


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


def saved_records(folder, names):
    """一份備份裡的紀錄，times.json 列出 names。"""
    for name in names:
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("備份裡的", encoding="utf-8")
    (folder / "times.json").write_text(json.dumps(dict.fromkeys(names, 1_700_000_000)), encoding="utf-8")


def saved_project(folder, name):
    data = {"id": name, "name": "赤鬼", "step": "waiting", "created": 1, "updated": time.time(), "revision": 1}
    (folder / "modeling" / name).mkdir(parents=True)
    (folder / "modeling" / name / "project.json").write_text(json.dumps(data), encoding="utf-8")
    return folder / "modeling" / name


def being_replaced(monkeypatch):
    """Windows 上狀態檔剛好在換的那一瞬間讀不到：每次都要讀第二遍才讀得到。回傳讀過的檔名。"""
    real, waiting, names = Path.read_text, set(), set()

    def read(path, *args, **kwargs):
        if path.is_relative_to(state.state_dir()) and path not in waiting:
            waiting.add(path)
            names.add(path.name)
            raise PermissionError(13, "being replaced")
        waiting.discard(path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    return names


def test_files_being_replaced_are_read_again(full, tmp_path, monkeypatch):
    found, saved = settings_backup.settings(), tmp_path / "saved"
    for name, text in found.items():
        (saved / name).parent.mkdir(parents=True, exist_ok=True)
        (saved / name).write_text(text, encoding="utf-8", newline="\n")
    (saved / "token/records.jsonl").write_text('{"b": 2}\n', encoding="utf-8")
    (saved / "token/weekly.json").write_text('[{"start": "2026-12-08", "cost": 1}]', encoding="utf-8")
    monkeypatch.setattr(settings_backup, "_apply", lambda login: [])
    with monkeypatch.context() as patch:
        names = being_replaced(patch)
        assert settings_backup.settings() == found and {"voice.json", "desktop.json", "projects.txt"} <= names
        names.clear()
        assert settings_backup.restore(saved) == [] and "voice.json" in names
        settings_backup.restore_records(saved)
        assert {"records.jsonl", "weekly.json"} <= names
    assert settings_backup.settings() == found and not (state.state_dir() / "before-restore").exists()  # 內容一樣就不用換
    assert (state.state_dir() / "token/records.jsonl").read_text(encoding="utf-8") == '{"b": 2}\n{"a": 1}\n'
    assert [week["cost"] for week in json.loads((state.state_dir() / "token/weekly.json").read_text(encoding="utf-8"))] == [5, 1]


def test_a_character_that_cannot_be_copied_leaves_nothing_behind(remote, tmp_path, monkeypatch):
    """沒放完的資料夾不能一直留在角色旁邊。"""
    saved = tmp_path / "saved"
    (saved_project(saved, "20260101-aaaaaa") / "reference.jpg").write_bytes(b"image")

    def full_disk(source, target, **more):
        shutil.copyfile(source, target)
        raise OSError(errno.ENOSPC, "磁碟滿了")

    copytree = shutil.copytree
    with monkeypatch.context() as patch:
        patch.setattr(shutil, "copytree", lambda source, target: copytree(source, target, copy_function=full_disk))
        with pytest.raises(OSError, match="磁碟滿了"):
            settings_backup.restore_records(saved)
    assert not list(projects.root().iterdir())
    assert settings_backup.restore_records(saved) == ["赤鬼"]
    assert [path.name for path in projects.root().iterdir()] == ["20260101-aaaaaa"]


def test_only_what_is_backed_up_can_come_back(remote, tmp_path):
    """times.json 是備份裡的檔案，照著它放的話，改過的備份就能放進會被執行的程式。"""
    saved = tmp_path / "saved"
    good = ["handoffs/x-1/a.md", "handoffs/x-1/todo.md", "speak/s1"]
    bad = ["prime-tts/ready", "prime-tts/packages/numpy/__init__.py", "features.json", "handoffs/x-1/deep/a.md", "handoffs/x-1/a.py"]
    saved_records(saved, good + bad)
    times = json.loads((saved / "times.json").read_text(encoding="utf-8"))
    (saved / "times.json").write_text(json.dumps(times | {"speak/..\\prime-tts\\ready": 1, "speak/../prime-tts/ready": 1}), encoding="utf-8")
    saved_project(saved, "Not An Id")
    root = state.state_dir()
    assert settings_backup.restore_records(saved) == ["2 份交接紀錄"]
    assert sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()) == good
    assert (root / "speak/s1").stat().st_mtime == 1_700_000_000


def test_links_in_a_backup_are_never_followed(remote, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    for name in ("mine.md", "project.json"):
        (outside / name).write_text(json.dumps({"id": "20260101-bbbbbb", "name": "", "step": "waiting", "created": 1, "updated": time.time()}), encoding="utf-8")
    saved = tmp_path / "saved"
    saved_records(saved, ["handoffs/x-1/a.md"])
    make_link(saved / "handoffs/linked-1", outside)
    times = {"handoffs/x-1/a.md": 1_700_000_000, "handoffs/linked-1/mine.md": 1_700_000_000}
    (saved / "times.json").write_text(json.dumps(times), encoding="utf-8")
    make_link(saved_project(saved, "20260101-aaaaaa") / "parts", outside)
    make_link(saved / "modeling/20260101-bbbbbb", outside)
    make_link(saved / "token", outside)
    assert settings_backup.restore_records(saved) == ["赤鬼", "1 份交接紀錄"]
    here = {p.relative_to(state.state_dir()).as_posix() for p in state.state_dir().rglob("*") if p.is_file()}
    assert here == {"handoffs/x-1/a.md", "modeling/20260101-aaaaaa/project.json"}
    assert (outside / "mine.md").exists() and (outside / "project.json").exists()  # 只拿掉連結，不動它指到的地方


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
    monkeypatch.setenv("ASSISTANT_SPEAKER_FOR_C_APP", str(tmp_path / "App" / (f"{avatar.NAME}.exe" if state.IS_WINDOWS else "App.app")))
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
    monkeypatch.delenv("ASSISTANT_SPEAKER_FOR_C_CODEBASE")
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
    monkeypatch.setattr(github, "_url", lambda owner, name: str(tmp_path / owner / name))
    put("backup-place.json", '{"owner": "t"}')
    assert vault.address() == str(tmp_path / "t" / github.NAME)
    monkeypatch.setattr(github, "_url", lambda owner, name: str(program))
    tree = backup.workspace()
    assert (github.clone_of(tree) / "a").exists() and tree.is_relative_to(state.state_dir()) and backup.output_root() == tree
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
    assert {p.name for p in (computer / ".claude/skills").iterdir()} == {"assistant-speaker-for-c", "speak"}
    features.set_enabled("handoff", True)
    app_setup.set_up()  # 更新 App 會再跑一次，選好的不能變
    assert features.enabled("handoff") and not features.enabled("usage") and (computer / ".claude/skills/work-journal").exists()


def test_a_first_setup_that_failed_is_still_the_first_one(computer, monkeypatch, capsys):
    chat = []
    monkeypatch.setattr(app_setup.avatar, "apply_chat", lambda on: chat.append(on) or "")

    def fresh():
        capsys.readouterr()
        app_setup.main(["fresh"])
        return capsys.readouterr().out.strip()

    assert fresh() == "yes"
    monkeypatch.setattr(install, "PATIENCE", 0)
    settings = computer / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text("{壞掉", encoding="utf-8")
    assert app_setup.main(["install"]) == 1 and "settings.json" in capsys.readouterr().out
    assert fresh() == "yes" and not chat
    settings.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(app_setup.dashboard, "install_service", lambda: "載入失敗")
    assert app_setup.main(["install"]) == 1 and fresh() == "yes"
    features.set_enabled("usage", True)  # 兩次之間改過的開關
    monkeypatch.setattr(app_setup.dashboard, "install_service", lambda: "已啟動")
    assert app_setup.main(["install"]) == 0 and chat == [True] and fresh() == "no"
    assert features.enabled("usage") and not features.enabled("langcheck") and install.hooked(computer)
    app_setup.set_up()  # 更新 App 時也把外掛接到新的那一份
    assert chat == [True, True]
    features.set_enabled("avatar_chat", False)
    app_setup.set_up()
    assert chat == [True, True, False]  # 最後那個是撥開關時關掉的，更新不會又打開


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
            calls.append((env["ARG_TASK"], script))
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
    app_setup._record("安裝檔的版本")
    with monkeypatch.context() as broken:
        broken.setattr(app_setup, "_end_the_rest", lambda: 1 / 0)
        with pytest.raises(RuntimeError, match="division by zero"):
            app_setup.take_down()
    left = json.loads(app_setup.record().read_text(encoding="utf-8"))
    assert left == {"program": str(state.REPO), "build": ""}  # 沒移除完，還要能再按一次；留下來用的話，App 看版本不對會重新設定
    app_setup.set_up()
    calls = pretend_running_from(state.REPO, monkeypatch)
    good = settings.read_text(encoding="utf-8")
    settings.write_text(good + "}", encoding="utf-8")
    monkeypatch.setattr(install, "PATIENCE", 0)
    with pytest.raises(RuntimeError, match="settings.json"):
        app_setup.take_down()
    assert settings.read_text(encoding="utf-8") == good + "}" and app_setup.record().exists()
    assert not list((home / ".claude/skills").iterdir()) and calls  # 設定檔壞了，其他的還是要拿掉
    settings.write_text(good, encoding="utf-8")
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
    assert not (tmp_path / "state" / "assistant-speaker-for-c").exists()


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
    monkeypatch.delenv("ASSISTANT_SPEAKER_FOR_C_CODEBASE", raising=False)
    use_home(monkeypatch, tmp_path / "home")
    monkeypatch.setattr(state, "packaged", lambda: {"version": "1", "build": "b", "origin": ""})


def test_projects_stay_where_the_old_repo_was(tmp_path, packaged, monkeypatch):
    """專案不一定在 ~/Codebase：從 repo 換成安裝檔的，要記得原本放在哪裡。"""
    repo, worktree = tmp_path / "Projects" / "assistant-speaker-for-c", tmp_path / "elsewhere" / "tree"  # 程式在裡面的 shared/
    (repo / ".git").mkdir(parents=True)
    worktree.mkdir(parents=True)
    (worktree / ".git").write_text("gitdir: x", encoding="utf-8")
    default = Path.home() / "Codebase"
    for nothing_to_learn in (None, state.REPO, worktree / "shared"):
        monkeypatch.setattr(app_setup, "_program_of", lambda service: nothing_to_learn)
        app_setup.carry_over()
        assert state.codebase_dir() == default
    monkeypatch.setattr(app_setup, "_program_of", lambda service: repo / "shared")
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
    monkeypatch.setattr(state, "REPO", tmp_path / "code" / "outer" / "program" / "shared")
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
