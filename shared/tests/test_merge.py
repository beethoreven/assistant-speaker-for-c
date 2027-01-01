"""兩台電腦共用一份備份：舊的不能蓋掉新的，兩邊都改過要由使用者選。遠端是暫存資料夾裡的 bare repo。"""

import json
import os
import shutil
import subprocess
import threading
import time

import pytest

from assistant_speaker_for_c import avatar, backup, dashboard, github, skills, state, voices
from assistant_speaker_for_c.modeling import characters, merge, style, vault

IN = f"{github.INSIDE}/".lstrip("/")  # 備份在 repo 裡的哪個資料夾
RED = "red"


def git(*arguments):
    return subprocess.run(["git", *map(str, arguments)], check=True, capture_output=True, text=True, encoding="utf-8").stdout


@pytest.fixture
def at(tmp_path, monkeypatch):
    """換到某一台電腦。每一台有自己的狀態資料夾，備份在同一個地方。"""
    remote = tmp_path / "characters.git"
    git("init", "-q", "--bare", "-b", "main", remote)
    monkeypatch.setattr(vault, "address", lambda: str(remote))
    monkeypatch.setattr(vault, "_require_private", lambda url: None)
    monkeypatch.setattr(vault, "_backup_records", lambda: "")
    monkeypatch.setattr(vault, "_restore_records", lambda wanted: [])
    monkeypatch.setattr(avatar, "reload", lambda: None)
    monkeypatch.setattr(state, "notify", lambda *a: None)
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "t")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "t@example.com")

    def go(computer):
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / computer))

    go("mac")
    make("第一版")
    characters.save(RED, {"name": "赤鬼"})
    vault.backup()
    go("windows")
    vault.restore()
    assert model() == "第一版"
    return go


def make(text, name="character.p2lrt"):
    path = characters.folder(RED) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode())


def model():
    return (characters.folder(RED) / "character.p2lrt").read_bytes().decode()


def smile():
    return characters.listing()[0]["style"]["smile"]


def said(key):
    return [item["name"] if isinstance(item, dict) else item for item in vault.status()[key] if item != "設定"]


def kept():
    return [path.read_bytes().decode() for path in state.state_dir().glob("before-restore/*/characters/red/character.p2lrt")]


def test_an_older_copy_never_replaces_a_newer_one(at):
    at("mac")
    make("第二版")
    assert said("pending") == ["赤鬼"]
    vault.backup()
    at("windows")
    result = vault.backup()
    assert "沒有蓋掉" in result and "從備份拿回來" in result and said("newer") == ["赤鬼"] and said("pending") == []
    assert vault.preview()["characters"] == ["赤鬼"]
    assert "換成備份裡比較新的：赤鬼" in vault.restore() and model() == "第二版" and kept() == ["第一版"]
    assert said("newer") == said("pending") == said("apart") == [] and "都有了" in vault.restore()
    at("mac")
    vault.restore()
    assert model() == "第二版"  # 沒有被 Windows 的舊版蓋掉


def test_changes_to_different_parts_are_put_together(at):
    characters.save(RED, {"style": {"smile": 0.2}})  # Windows 調個性，Mac 重做樣子
    at("mac")
    make("第二版")
    vault.backup()
    at("windows")
    assert "已經備份到 GitHub" in vault.backup()
    vault.restore()
    assert model() == "第二版" and smile() == 0.2
    at("mac")
    vault.restore()
    assert model() == "第二版" and smile() == 0.2 and said("apart") == []


@pytest.mark.parametrize("use, after", [("here", "Windows 的"), ("backup", "Mac 的")])
def test_the_user_picks_when_both_changed_the_same_thing(at, use, after):
    make("Windows 的")
    at("mac")
    make("Mac 的")
    vault.backup()
    at("windows")
    assert "兩台都改過" in vault.backup() and "兩台都改過" in vault.restore()
    assert model() == "Windows 的" and said("apart") == ["赤鬼"] and said("pending") == []
    vault.choose(RED, use)
    assert model() == after and said("apart") == said("newer") == said("pending") == []
    at("mac")
    vault.restore()
    assert model() == after


def test_a_computer_from_before_this_was_recorded_looks_at_the_history(at):
    at("mac")
    make("第二版")
    vault.backup()
    at("windows")
    vault.daily()  # 每天中午只備份設定，但這份 clone 會跟到最新
    (state.state_dir() / merge.FILE).unlink()
    vault.daily()
    assert said("newer") == ["赤鬼"]
    (state.state_dir() / merge.FILE).unlink()
    make("從來沒備份過的")
    vault.daily()
    assert said("apart") == ["赤鬼"]  # 分不出來就問，不要猜


def test_a_change_on_the_only_computer_is_not_a_question(at):
    (state.state_dir() / merge.FILE).unlink()
    make("只有這台改")
    assert "已經備份到 GitHub" in vault.backup() and said("apart") == []


def test_a_voice_this_computer_does_not_have_is_not_a_change(at):
    at("mac")
    voice = voices.find("雲哲")
    characters.save(RED, {"voice": voice.id})
    assert said("pending") == ["赤鬼"]
    vault.backup()
    at("windows")
    vault.daily()
    assert said("pending") == []
    assert (vault.folder() / "characters/red/voice.txt").read_text(encoding="utf-8").strip() == voice.id


def voice():
    return voices.by_character()[RED]


def test_a_voice_chosen_on_one_computer_reaches_the_other(at):
    """沒換過聲音的那台，備份時不能用舊的蓋掉。"""
    old, new, other = (voices.find(name).id for name in ("曉臻", "雲哲", "曉雨"))
    at("mac")
    characters.save(RED, {"voice": old})
    vault.backup()
    at("windows")
    characters.save(RED, {"voice": old})
    vault.backup()
    at("mac")
    characters.save(RED, {"voice": new})
    vault.backup()
    at("windows")
    assert "沒有蓋掉" in vault.backup() and said("newer") == ["赤鬼"] and said("pending") == []
    vault.restore()
    assert voice() == new and said("newer") == said("pending") == said("apart") == []
    assert [path.read_text(encoding="utf-8").strip() for path in state.state_dir().glob("before-restore/*/characters/red/voice.txt")] == [old]
    characters.save(RED, {"voice": other})  # 這台自己換的，照樣備份
    assert "已經備份到 GitHub：赤鬼" in vault.backup()
    at("mac")
    vault.restore()
    assert voice() == other


@pytest.mark.parametrize("use", ["here", "backup"])
def test_the_user_picks_the_voice_when_both_chose_one(at, use):
    start, theirs, mine = (voices.find(name).id for name in ("曉臻", "雲哲", "曉雨"))
    for computer in ("mac", "windows"):
        at(computer)
        characters.save(RED, {"voice": start})
        vault.backup()
    at("mac")
    characters.save(RED, {"voice": theirs})
    vault.backup()
    at("windows")
    characters.save(RED, {"voice": mine})
    assert "兩台都改過" in vault.backup() and voice() == mine
    vault.choose(RED, use)
    after = mine if use == "here" else theirs
    assert voice() == after and said("apart") == said("newer") == said("pending") == []
    at("mac")
    vault.restore()
    assert voice() == after


def test_a_voice_saved_with_windows_line_endings_is_the_same_voice(at, tmp_path):
    at("mac")
    characters.save(RED, {"voice": voices.find("雲哲").id})
    vault.backup()
    git("clone", "-q", "-c", "core.autocrlf=false", tmp_path / "characters.git", tmp_path / "other")
    path = tmp_path / "other" / f"{IN}characters/red/voice.txt"
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    git("-C", tmp_path / "other", "-c", "core.autocrlf=false", "commit", "-qam", "CRLF")
    git("-C", tmp_path / "other", "push", "-q")
    vault.daily()
    assert said("pending") == said("newer") == []
    assert "備份成功" in vault.backup()


def test_the_drawing_style_follows_the_same_rule(at, tmp_path):
    def write(text):
        (tmp_path / "dna.md").write_text(text, encoding="utf-8")
        style.put(str(tmp_path / "dna.md"))

    at("mac")
    write("# 一")
    vault.backup()
    at("windows")
    vault.restore()
    at("mac")
    write("# 二")
    vault.backup()
    at("windows")
    assert "沒有蓋掉" in vault.backup() and said("newer") == ["畫風 DNA"]
    vault.restore()
    assert style.document().read_text(encoding="utf-8") == "# 二"


def test_a_file_in_use_is_explained_and_can_be_tried_again(at, monkeypatch):
    at("mac")
    make("第二版")
    vault.backup()
    at("windows")

    def locked(source, target, **more):
        raise PermissionError(13, "Access is denied", str(source))

    for key, value in {"running": True, "ok": True, "result": ""}.items():
        monkeypatch.setitem(dashboard._vault_job, key, value)
    with monkeypatch.context() as patch:
        patch.setattr(state, "move", locked)
        dashboard._run_vault(vault.restore)
    told = dashboard._vault_job
    assert not told["ok"] and not told["running"] and "再按一次" in told["result"] and "Access" not in told["result"]
    assert model() == "第一版" and said("newer") == ["赤鬼"]
    vault.restore()
    assert model() == "第二版" and said("newer") == []


@pytest.fixture
def moved(at, tmp_path, monkeypatch):
    """備份過之後換到另一個還是空的 repo。"""
    at("mac")
    other = tmp_path / "other.git"
    git("init", "-q", "--bare", "-b", "main", other)
    monkeypatch.setattr(vault, "address", lambda: str(other))


def test_an_empty_backup_never_removes_a_character(moved):
    vault.restore()
    assert model() == "第一版" and said("pending") == ["赤鬼"] and said("newer") == said("apart") == []


def test_what_was_agreed_with_one_backup_says_nothing_about_another(at, tmp_path, monkeypatch):
    at("mac")
    make("第二版")
    vault.backup()
    old = tmp_path / "old.git"
    git("clone", "-q", "--bare", tmp_path / "characters.git", old)
    git("-C", old, "update-ref", "refs/heads/main", "refs/heads/main~1")  # 另一個地方只有第一版
    monkeypatch.setattr(vault, "address", lambda: str(old))
    vault.restore()
    assert model() == "第二版" and said("newer") == []


def test_a_record_made_against_another_backup_is_not_used(at):
    """中間用回以前的版本，在另一個地方備份過，再換回來：這台重做過的不能當成已經備份，也不能被這裡的舊版換掉。"""
    at("mac")
    make("第二版")
    merge.write({RED: vault._content(characters.folder(RED))}, "另一個備份")
    assert "已經備份到 GitHub：赤鬼" in vault.backup() and said("newer") == [] and model() == "第二版"


def test_everything_is_saved_again_in_a_new_place(moved):
    vault.backup()
    assert (vault.folder() / "characters/red/character.p2lrt").read_bytes().decode() == "第一版" and said("pending") == []


def test_a_character_removed_from_the_backup_stays_on_this_computer(at, tmp_path):
    at("mac")
    work = tmp_path / "work"
    git("clone", "-q", tmp_path / "characters.git", work)
    git("-C", work, "rm", "-rq", f"{IN}characters/red")
    git("-C", work, "commit", "-qm", "刪掉")
    git("-C", work, "push", "-q", "origin", "main")
    vault.restore()
    assert model() == "第一版" and said("pending") == ["赤鬼"]
    vault.backup()
    assert (vault.folder() / "characters/red/character.p2lrt").exists()


def test_only_what_it_wrote_goes_into_the_backup(at, tmp_path, monkeypatch):
    """同一個 repo 裡還有別的東西。它們在這份 clone 裡剛好不見了（被防毒收走，或檔名這個系統存不了），不能跟著從 GitHub 上刪掉。"""
    others = ["main.py", f"{IN}global_backup/elsewhere/notes.md", f"{IN}settings/elsewhere/look.json"]
    work = tmp_path / "work"
    git("clone", "-q", tmp_path / "characters.git", work)
    for name in others:
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_text("別人的\n", encoding="utf-8")
    git("-C", work, "add", "-A")
    git("-C", work, "commit", "-qm", "別人的")
    git("-C", work, "push", "-q", "origin", "main")
    real, gone = vault.category_sync.put, []

    def put(tree, shared):
        gone.extend((github.clone() / name).unlink() for name in others)
        return real(tree, shared)

    monkeypatch.setattr(vault.category_sync, "put", put)
    at("mac")
    make("第二版")
    skills.write_categories({"我的": {"常用": ["alpha"]}})
    assert "已經備份到 GitHub" in vault.backup() and said("pending") == []
    skills.write_categories({"我的": {"常用": ["beta"]}})
    vault.sync_categories()
    listed = git("--git-dir", vault.address(), "ls-tree", "-r", "--name-only", "main").split()
    assert len(gone) == 2 * len(others) and {*others, f"{IN}shared/skill-categories.json", f"{IN}settings/README.md"} <= {*listed}
    assert git("--git-dir", vault.address(), "log", "-1", "--format=%s", "main").strip() == "同步 skill 分類"


def test_a_repo_made_again_gets_everything(at, tmp_path):
    at("mac")
    state.remove_tree(tmp_path / "characters.git")
    git("init", "-q", "--bare", "-b", "main", tmp_path / "characters.git")
    vault.daily()
    assert model() == "第一版" and said("pending") == ["赤鬼"]
    vault.backup()
    assert said("pending") == [] and "p2lrt" in git("--git-dir", vault.address(), "ls-tree", "-r", "--name-only", "main")


def test_wrong_choices_are_refused(at, monkeypatch):
    for key, use in ((RED, "both"), ("../x", "here"), ("nobody", "backup")):
        with pytest.raises(vault.BackupError):
            vault.choose(key, use)
    done = []
    monkeypatch.setattr(vault, "choose", lambda key, use: done.append((key, use)) or "好")
    monkeypatch.setitem(dashboard._vault_job, "running", False)
    assert dashboard.act("/api/modeling/choose", {"id": RED, "use": "here"})[0] == 200
    for _ in range(50):
        if done and not dashboard._vault_job["running"]:
            break
        __import__("time").sleep(0.02)
    assert done == [(RED, "here")] and json.loads(json.dumps(dashboard._vault_job))["result"] == "好"


# ---- 備份到一半被中斷 ----

class Killed(BaseException):
    """程式被關掉：什麼善後都來不及做。"""


def when_git_runs(patch, command, error):
    """git 執行到這個指令時出事，其他的照常。"""
    real = state.run_limited

    def run(args, timeout, env=None):
        if command in args:
            raise error
        return real(args, timeout, env)

    patch.setattr(state, "run_limited", run)


def when_copying(patch, error):
    """放進備份的第二個檔案出事，再試也一樣；第一個已經放進去了。"""
    real, copied = shutil.copyfile, []

    def copy(source, target):
        copied.append(source)
        if len(copied) >= 2:
            raise error
        return real(source, target)

    patch.setattr(shutil, "copyfile", copy)


BROKEN = {
    "推送逾時": lambda patch: when_git_runs(patch, "push", subprocess.TimeoutExpired("git", 1)),
    "推送前被關掉": lambda patch: when_git_runs(patch, "push", Killed()),
    "檔案被占用": lambda patch: when_copying(patch, PermissionError(13, "Access is denied")),
    "放到一半被關掉": lambda patch: when_copying(patch, Killed()),
}


@pytest.mark.parametrize("how", BROKEN)
def test_an_interrupted_backup_is_still_waiting(at, monkeypatch, how):
    at("mac")
    make("第二版")
    make("第二版的臉", "face.bin")
    with monkeypatch.context() as patch, pytest.raises((vault.BackupError, PermissionError, Killed)):
        BROKEN[how](patch)
        vault.backup()
    assert said("pending") == ["赤鬼"] and said("newer") == said("apart") == []
    vault.daily()
    assert said("pending") == ["赤鬼"] and said("newer") == said("apart") == []
    vault.restore()
    assert model() == "第二版" and kept() == []
    assert "已經備份到 GitHub：赤鬼" in vault.backup() and said("pending") == []
    assert git("--git-dir", vault.address(), "log", "--format=%s", "main").count("赤鬼") == 2
    at("windows")
    vault.restore()
    assert model() == "第二版"


@pytest.mark.parametrize("how", ["推送逾時", "推送前被關掉"])
def test_an_interrupted_first_backup_is_still_waiting(moved, monkeypatch, how):
    with monkeypatch.context() as patch, pytest.raises((vault.BackupError, Killed)):
        BROKEN[how](patch)
        vault.backup()
    assert said("pending") == ["赤鬼"]
    assert "已經備份到 GitHub：赤鬼" in vault.backup() and said("pending") == []
    assert "p2lrt" in git("--git-dir", vault.address(), "ls-tree", "-r", "--name-only", "main")


@pytest.mark.parametrize("name", ["refs/remotes/origin/main", "index", "HEAD", "config"])
def test_a_damaged_clone_still_knows_which_side_changed(at, name):
    """斷電之後 git 的檔案變成空白：重新拿一份，但上次一致的樣子要留著，不然備份比較新的會變成請使用者選。"""
    at("mac")
    make("第二版")
    vault.backup()
    at("windows")
    (github.clone() / ".git" / name).write_bytes(b"")
    vault.daily()
    assert said("newer") == ["赤鬼"] and said("apart") == said("pending") == []
    vault.restore()
    assert model() == "第二版"
    make("第三版")
    (github.clone() / ".git" / name).write_bytes(b"")
    assert "已經備份到 GitHub：赤鬼" in vault.backup()


def test_a_working_clone_is_not_taken_again(at, tmp_path, monkeypatch):
    at("mac")
    (github.clone() / ".git" / "old").touch()
    make("第二版")
    with monkeypatch.context() as patch, pytest.raises(vault.BackupError):
        patch.setattr(vault, "_push", lambda *a: "被拒絕")
        vault.backup()
    away = (tmp_path / "characters.git").rename(tmp_path / "away.git")
    with pytest.raises(vault.BackupError):
        vault.backup()
    away.rename(tmp_path / "characters.git")
    assert "赤鬼" in vault.backup() and (github.clone() / ".git" / "old").exists()


def test_a_clone_that_stays_broken_is_taken_again_only_once(at, monkeypatch):
    at("mac")
    make("第二版")
    pushed = []

    def refused(*a):
        pushed.append(1)
        assert len(pushed) <= 8, "停不下來"
        return "推不上去"

    monkeypatch.setattr(vault, "_push", refused)
    monkeypatch.setattr(github, "broken", lambda tree: True)
    with pytest.raises(vault.BackupError, match="推不上 GitHub"):
        vault.backup()
    assert len(pushed) == 8 and said("newer") == said("apart") == []


def test_the_daily_backup_waits_longer_than_a_person_would(at, monkeypatch):
    monkeypatch.setattr(vault, "LOCK_WAIT", .1)
    held, done = threading.Event(), threading.Event()

    def another():
        with state.FileLock("character-backup.lock"):
            held.set()
            done.wait(20)

    other = threading.Thread(target=another)
    other.start()
    held.wait()
    with pytest.raises(vault.BackupError, match="另一個備份正在執行"):
        vault.backup()
    threading.Timer(1, done.set).start()
    assert "失敗" not in vault.daily()
    other.join()


def test_a_push_that_arrived_but_was_never_answered(at, monkeypatch):
    at("mac")
    make("第二版")
    real = state.run_limited
    before = git("-C", vault.folder(), "rev-parse", "origin/main").strip()

    def run(args, timeout, env=None):
        done = real(args, timeout, env)
        if "push" in args:
            git("-C", vault.folder(), "update-ref", "refs/remotes/origin/main", before)  # 沒收到回應，這台不知道已經送到了
            raise subprocess.TimeoutExpired(args, timeout)
        return done

    with monkeypatch.context() as patch, pytest.raises(vault.BackupError):
        patch.setattr(state, "run_limited", run)
        vault.backup()
    assert said("pending") == ["赤鬼"]
    vault.backup()
    assert said("pending") == said("newer") == said("apart") == [] and model() == "第二版"


def left_behind(seconds):
    """git 寫到一半當機留下的鎖定檔。"""
    path = github.clone() / ".git" / "index.lock"
    path.touch()
    os.utime(path, (time.time() - seconds,) * 2)
    return path


def test_a_lock_left_by_a_crash_is_cleared(at):
    at("mac")
    make("第二版")
    lock = left_behind(seconds=3600)
    assert "已經備份到 GitHub：赤鬼" in vault.backup() and not lock.exists()
    assert said("pending") == said("newer") == []
    at("windows")
    vault.restore()
    assert model() == "第二版"


def test_a_lock_that_may_be_in_use_stops_the_backup_and_says_so(at):
    at("mac")
    make("第二版")
    before, lock = vault.status()["time"], left_behind(seconds=300)
    with pytest.raises(vault.BackupError, match="自動清掉"):
        vault.backup()
    assert "備份失敗" in vault.daily()
    assert lock.exists() and said("pending") == ["赤鬼"] and vault.status()["time"] == before
    lock.unlink()
    assert "已經備份到 GitHub：赤鬼" in vault.backup() and said("newer") == []


def test_a_file_in_use_for_a_moment_does_not_fail_the_backup(at, monkeypatch):
    at("mac")
    make("第二版")
    real, busy = shutil.copyfile, [1, 1]

    def copy(source, target, **more):
        if busy:
            busy.pop()
            raise PermissionError(13, "檔案正被使用")
        return real(source, target, **more)

    monkeypatch.setattr(vault.shutil, "copyfile", copy)
    assert "已經備份到 GitHub：赤鬼" in vault.backup() and not busy and said("pending") == []


@pytest.mark.skipif(not state.IS_WINDOWS, reason="只有 Windows 上檔案開著就換不掉")
def test_a_file_in_use_is_explained_and_nothing_is_lost(at):
    at("mac")
    make("第二版")
    vault.backup()
    at("windows")
    with open(vault.folder() / "characters/red/character.p2lrt", "rb"):
        assert "正被別的程式使用" in vault.daily()
    vault.daily()
    assert said("newer") == ["赤鬼"] and said("pending") == []


def test_a_file_git_ignores_is_not_a_backup(at, tmp_path, monkeypatch):
    (tmp_path / "ignored").write_text("*.bin\n")
    for key, value in {"COUNT": "1", "KEY_0": "core.excludesFile", "VALUE_0": str(tmp_path / "ignored")}.items():
        monkeypatch.setenv(f"GIT_CONFIG_{key}", value)
    at("mac")
    make("新的臉", "face.bin")
    with pytest.raises(vault.BackupError, match="忽略規則"):
        vault.backup()
    assert said("pending") == ["赤鬼"]


def test_a_finished_backup_does_not_fail_because_the_page_is_reading(at, monkeypatch):
    at("mac")
    make("第二版")
    real = vault._push

    def push(tree, message):
        problem = real(tree, message)
        reading = open(github.clone_of(tree) / ".git" / vault.UNSENT, "rb")
        threading.Timer(.2, reading.close).start()
        return problem

    monkeypatch.setattr(vault, "_push", push)
    assert "已經備份到 GitHub：赤鬼" in vault.backup() and said("pending") == []


def test_a_backup_nobody_could_check_is_not_called_finished(at, monkeypatch):
    """推上去了、但下載不回來核對：不能說成功，要請使用者再備份一次；再一次就核對得到。"""
    at("mac")
    make("第二版")
    real, ran = state.run_limited, []

    def run(args, timeout, env=None):
        ran.extend(word for word in args if word in ("push", "fetch"))
        if ran[-2:] == ["push", "fetch"]:
            raise subprocess.TimeoutExpired(args, timeout)
        return real(args, timeout, env)

    monkeypatch.setattr(state, "run_limited", run)
    told = []
    monkeypatch.setattr(state, "notify", lambda title, text: told.append(text))
    with pytest.raises(vault.BackupError, match="還不能確定有沒有備份好.*再備份一次"):
        vault.backup()
    assert len(told) == 1 and "備份失敗" in told[0]
    monkeypatch.setattr(state, "run_limited", real)
    assert "核對過" in vault.backup() and said("pending") == []


# ---- clone ----

def test_only_the_main_branch_is_downloaded(at, tmp_path):
    def branches():
        return git("-C", vault.folder(), "for-each-ref", "--format=%(refname)", "refs/remotes").split()

    work = tmp_path / "work"
    git("clone", "-q", tmp_path / "characters.git", work)
    for computer in ("mac", "windows"):
        git("-C", work, "push", "-q", "origin", f"HEAD:refs/heads/records-{computer}")
    at("third")
    vault.preview()
    assert branches() == ["refs/remotes/origin/main"]
    at("mac")
    (work / "big.psd").write_text("別台做到一半的")
    git("-C", work, "add", "-A")
    git("-C", work, "commit", "-qm", "紀錄")
    git("-C", work, "push", "-q", "origin", "HEAD:refs/heads/records-windows")
    vault.daily()
    assert branches() == ["refs/remotes/origin/main"]
    record = git("-C", work, "rev-parse", "HEAD").strip()
    assert subprocess.run(["git", "-C", str(vault.folder()), "cat-file", "-e", record], capture_output=True).returncode != 0
    make("第二版")
    assert "已經備份到 GitHub" in vault.backup()


def test_a_new_place_interrupted_halfway_does_not_use_the_old_record(at, tmp_path, monkeypatch):
    at("mac")
    make("臉", "face.bin")
    vault.backup()
    other = tmp_path / "other.git"
    git("clone", "-q", "--bare", tmp_path / "characters.git", other)
    git("-C", other, "update-ref", "refs/heads/main", "refs/heads/main~1")  # 新的地方沒有 face.bin
    monkeypatch.setattr(vault, "address", lambda: str(other))
    with monkeypatch.context() as patch, pytest.raises(Killed):
        when_git_runs(patch, "reset", Killed())
        vault.restore()
    vault.restore()
    assert (characters.folder(RED) / "face.bin").exists() and said("pending") == ["赤鬼"]


def test_locks_are_found_in_a_clone_and_in_a_worktree(tmp_path):
    clone, tree = tmp_path / "clone", tmp_path / "tree"
    git("init", "-q", clone)
    git("-C", clone, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "x")
    git("-C", clone, "worktree", "add", "-q", "--detach", tree)
    mine, other = clone / ".git/worktrees/tree/index.lock", clone / ".git/index.lock"
    mine.touch()
    other.touch()
    assert not github.clear_stale_locks(tree) and not github.clear_stale_locks(clone)  # 可能還有 git 在用
    for lock in (mine, other):
        os.utime(lock, (time.time() - 3600,) * 2)
    assert github.clear_stale_locks(tree) and not mine.exists() and other.exists()
    assert github.clear_stale_locks(clone) and not other.exists()
    assert not github.clear_stale_locks(tmp_path / "nothing")


def test_transfers_get_more_time_but_a_whole_backup_has_a_limit(tmp_path, monkeypatch):
    given, clock = [], [1000.0]
    monkeypatch.setattr(state, "run_limited", lambda args, timeout, env=None: given.append(round(timeout)) or subprocess.CompletedProcess(args, 0, "", ""))
    monkeypatch.setattr(github.time, "monotonic", lambda: clock[0])
    with github.transfer_budget():
        github.git("add", "-A", cwd=tmp_path)
        github.git("push", cwd=tmp_path)
        clock[0] += github.TRANSFER_TOTAL - 100
        github.git("fetch", cwd=tmp_path)
        clock[0] += 200
        github.git("push", cwd=tmp_path)
    github.git("clone", cwd=tmp_path)
    assert given == [github.GIT_TIMEOUT, github.TRANSFER_TIMEOUT, 100, 0, github.TRANSFER_TIMEOUT]
    assert 2 * (github.TRANSFER_TOTAL + backup.SCHEDULE_WAIT) < 7200 / 2  # Windows 的排程工作整個只有 2 小時，全域和設定兩次備份都在裡面，還要留時間給不連網路的部分


def test_a_git_failure_is_never_taken_as_no_change(tmp_path):
    with pytest.raises(github.GitHubError):
        github.staged(tmp_path / "nothing")
    git("init", "-q", tmp_path / "tree")
    assert github.staged(tmp_path / "tree") is False
    (tmp_path / "tree/a").write_text("a")
    github.git("add", "-A", cwd=tmp_path / "tree", check=True)
    assert github.staged(tmp_path / "tree") is True and github.staged(tmp_path / "tree", "b") is False
