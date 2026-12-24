"""兩台電腦共用一份備份：舊的不能蓋掉新的，兩邊都改過要由使用者選。遠端是暫存資料夾裡的 bare repo。"""

import json
import subprocess

import pytest

from assistant_arthur import avatar, dashboard, state, voices
from assistant_arthur.modeling import characters, merge, style, vault

RED = "red"


def git(*arguments):
    return subprocess.run(["git", *map(str, arguments)], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def at(tmp_path, monkeypatch):
    """換到某一台電腦。每一台有自己的狀態資料夾，備份在同一個地方。"""
    remote = tmp_path / "characters.git"
    git("init", "-q", "--bare", "-b", "main", remote)
    monkeypatch.setattr(vault, "address", lambda: str(remote))
    monkeypatch.setattr(vault, "_require_private", lambda url: None)
    monkeypatch.setattr(vault, "_backup_records", lambda: "")
    monkeypatch.setattr(vault, "_restore_records", lambda: [])
    monkeypatch.setattr(avatar, "reload", lambda: None)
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

    def locked(source, target):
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


def test_everything_is_saved_again_in_a_new_place(moved):
    vault.backup()
    assert (vault.folder() / "characters/red/character.p2lrt").read_bytes().decode() == "第一版" and said("pending") == []


def test_a_character_removed_from_the_backup_stays_on_this_computer(at, tmp_path):
    at("mac")
    work = tmp_path / "work"
    git("clone", "-q", tmp_path / "characters.git", work)
    git("-C", work, "rm", "-rq", "characters/red")
    git("-C", work, "commit", "-qm", "刪掉")
    git("-C", work, "push", "-q", "origin", "main")
    vault.restore()
    assert model() == "第一版" and said("pending") == ["赤鬼"]
    vault.backup()
    assert (vault.folder() / "characters/red/character.p2lrt").exists()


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
