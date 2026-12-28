"""skill 分類在兩台電腦之間同步。遠端是暫存資料夾裡的 bare repo。"""

import json
import os
import subprocess
import time

import pytest

from assistant_speaker_for_c import category_sync, dashboard, features, github, skills, state
from assistant_speaker_for_c.backup import BackupError
from assistant_speaker_for_c.modeling import vault

START = {"工作": {"寫程式": ["alpha", "beta"], "檢查": ["gamma"]}, "其他": {"外面的": ["delta"]}}


# ---- 合併的規則 ----

def test_only_one_side_changed_is_taken_exactly():
    changed = {"其他": {"外面的": ["delta"], "空的": []}, "工作": {"檢查": ["gamma", "alpha"], "寫程式": ["beta"]}}  # 搬了一個、換順序、加了空的
    assert category_sync.merge(START, START, changed) == (changed, changed, {})
    assert category_sync.merge(START, changed, START) == (changed, changed, {})


def test_changes_to_different_skills_are_put_together():
    mine = {"工作": {"寫程式": ["alpha"], "檢查": ["gamma", "beta"]}, "其他": {"外面的": ["delta"]}}
    theirs = {"工作": {"寫程式": ["alpha", "beta"], "檢查": []}, "其他": {"外面的": ["delta", "gamma"]}, "新的": {"剛裝的": ["epsilon"]}}
    local, shared, apart = category_sync.merge(START, mine, theirs)
    assert local == shared == {"工作": {"寫程式": ["alpha"], "檢查": ["beta"]}, "其他": {"外面的": ["delta", "gamma"]}, "新的": {"剛裝的": ["epsilon"]}} and apart == {}


def test_a_renamed_category_keeps_what_the_other_computer_put_in_it():
    mine = {"工作": {"開發": ["alpha", "beta"], "檢查": ["gamma"]}, "其他": {"外面的": ["delta"]}}
    theirs = {"工作": {"寫程式": ["alpha", "beta", "epsilon"], "檢查": ["gamma"]}, "其他": {"外面的": ["delta"]}}
    local, _, apart = category_sync.merge(START, mine, theirs)
    assert local["工作"] == {"開發": ["alpha", "beta"], "檢查": ["gamma"], "寫程式": ["epsilon"]} and apart == {}


def test_a_deleted_category_stays_deleted():
    mine = {"工作": START["工作"]}
    assert category_sync.merge(START, mine, START)[0] == mine and category_sync.merge(START, START, mine)[0] == mine


def test_the_same_skill_in_two_places_is_left_for_the_user():
    mine = {"工作": {"寫程式": ["alpha"], "檢查": ["gamma", "beta"]}, "其他": {"外面的": ["delta"]}}
    theirs = {"工作": {"寫程式": ["alpha"], "檢查": ["gamma"]}, "其他": {"外面的": ["delta", "beta"]}}
    local, shared, apart = category_sync.merge(START, mine, theirs)
    assert (local, shared, apart) == (mine, theirs, {"beta": ("工作", "寫程式")})


def test_two_computers_that_never_met_keep_everything():
    mine, theirs = {"我的": {"常用": ["alpha", "zeta"]}}, {"工作": {"寫程式": ["alpha", "beta"]}}
    local, shared, apart = category_sync.merge(None, mine, theirs)
    assert local == {"工作": {"寫程式": ["beta"]}, "我的": {"常用": ["alpha", "zeta"]}} and shared == {"工作": {"寫程式": ["alpha", "beta"]}, "我的": {"常用": ["zeta"]}} and apart == {"alpha": None}


# ---- 兩台電腦 ----

def git(*arguments):
    return subprocess.run(["git", *map(str, arguments)], check=True, capture_output=True, text=True, encoding="utf-8").stdout


@pytest.fixture
def at(tmp_path, monkeypatch):
    remote = tmp_path / "characters.git"
    git("init", "-q", "--bare", "-b", "main", remote)
    monkeypatch.setattr(github, "place", lambda: {"owner": "t", "global": str(remote), "characters": str(remote)})
    monkeypatch.setattr(vault, "_require_private", lambda url: None)
    monkeypatch.setattr(vault, "_backup_records", lambda: "")
    monkeypatch.setattr(vault, "_restore_records", lambda wanted: [])
    monkeypatch.setattr(category_sync, "start", lambda every=0: None)  # 背景的那一段另外測
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "t")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "t@example.com")

    def go(computer):
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / computer))

    go("mac")
    skills.write_categories(START)
    category_sync.sync()
    return go


def news():
    return (category_sync.status()["news"] or {}).get("changes")


def test_a_change_reaches_the_other_computer_and_says_so(at):
    assert news() is None
    at("windows")
    assert skills.categories() == skills.DEFAULT_CATEGORIES
    category_sync.sync()
    assert skills.categories() == START and "另一台" in news()[0]  # 預設的分類沒有混進來，也沒有蓋掉另一台的
    category_sync.seen()
    skills.place("beta", ("工作", "檢查"))
    category_sync.sync()
    assert news() is None  # 自己改的不用說
    at("mac")
    category_sync.sync()
    assert skills.category_of("beta") == ("工作", "檢查") and news() == ["beta 放到「檢查」"]
    category_sync.sync()
    assert news() == ["beta 放到「檢查」"]  # 看過之前都在
    category_sync.seen()
    assert news() is None


def test_nothing_is_uploaded_when_nobody_sorted_anything(at, tmp_path, monkeypatch):
    empty = tmp_path / "empty.git"
    git("init", "-q", "--bare", "-b", "main", empty)
    monkeypatch.setattr(github, "place", lambda: {"owner": "t", "global": str(empty), "characters": str(empty)})
    at("third")
    category_sync.sync()
    assert skills.own_categories() is None and git("--git-dir", empty, "for-each-ref") == ""


@pytest.mark.parametrize("use, after", [("here", ("工作", "檢查")), ("there", ("其他", "外面的"))])
def test_the_user_picks_when_both_moved_the_same_skill(at, use, after):
    at("windows")
    category_sync.sync()
    skills.place("beta", ("其他", "外面的"))
    category_sync.sync()
    at("mac")
    skills.place("beta", ("工作", "檢查"))
    for _ in range(2):  # 還沒選之前，同步幾次都一樣
        category_sync.sync()
        assert category_sync.status()["apart"] == [{"skill": "beta", "here": "檢查", "there": "外面的"}] and skills.category_of("beta") == ("工作", "檢查")
    category_sync.choose("beta", use)
    category_sync.sync()
    assert category_sync.status()["apart"] == [] and skills.category_of("beta") == after
    at("windows")
    category_sync.sync()
    assert skills.category_of("beta") == after and category_sync.status()["apart"] == []
    with pytest.raises(ValueError):
        category_sync.choose("beta", use)


def test_moving_it_again_is_also_a_choice(at):
    at("windows")
    category_sync.sync()
    skills.place("beta", ("其他", "外面的"))
    category_sync.sync()
    at("mac")
    skills.place("beta", ("工作", "檢查"))
    category_sync.sync()
    skills.place("beta", ("新的", "第三個地方"))
    category_sync.moved(["beta"])
    category_sync.sync()
    at("windows")
    category_sync.sync()
    assert skills.category_of("beta") == ("新的", "第三個地方") and category_sync.status()["apart"] == []


def test_a_new_backup_place_or_a_missing_copy_removes_nothing(at, tmp_path, monkeypatch):
    work = tmp_path / "work"
    git("clone", "-q", tmp_path / "characters.git", work)
    git("-C", work, "rm", "-rq", "shared")
    git("-C", work, "commit", "-qm", "刪掉")
    git("-C", work, "push", "-q", "origin", "main")
    category_sync.sync()
    assert skills.categories() == START
    other = tmp_path / "other.git"
    git("init", "-q", "--bare", "-b", "main", other)
    monkeypatch.setattr(github, "place", lambda: {"owner": "t", "global": str(other), "characters": str(other)})
    category_sync.sync()
    assert skills.categories() == START and json.loads(git("--git-dir", other, "show", "main:shared/skill-categories.json")) == START


def test_an_older_backup_kept_one_copy_per_computer(at, tmp_path):
    work = tmp_path / "work"
    git("clone", "-q", tmp_path / "characters.git", work)
    (work / "settings/mac").mkdir(parents=True)
    git("-C", work, "mv", "shared/skill-categories.json", "settings/mac/skill-categories.json")
    git("-C", work, "commit", "-qm", "舊版的樣子")
    git("-C", work, "push", "-q", "origin", "main")
    at("new")
    vault.restore()
    assert skills.categories() == START


def test_restoring_settings_never_brings_back_an_old_arrangement(at):
    vault.backup()
    skills.place("beta", ("工作", "檢查"))
    vault.restore(settings_too=True)
    assert skills.category_of("beta") == ("工作", "檢查")
    vault.backup()  # 按備份也會送出去
    at("windows")
    vault.restore()
    assert skills.category_of("beta") == ("工作", "檢查")


def test_a_failed_push_is_tried_again_without_losing_either_side(at, monkeypatch):
    at("windows")
    category_sync.sync()
    skills.place("beta", ("工作", "檢查"))
    push = vault._push
    monkeypatch.setattr(vault, "_push", lambda *a: (vault._align(vault.folder()), "連不上")[1])
    with pytest.raises(BackupError, match="連不上"):
        category_sync.sync()
    monkeypatch.setattr(vault, "_push", push)
    at("mac")
    skills.place("gamma", ("其他", "外面的"))
    category_sync.sync()
    at("windows")
    category_sync.sync()
    assert skills.category_of("beta") == ("工作", "檢查") and skills.category_of("gamma") == ("其他", "外面的") and category_sync.status()["apart"] == []


def stuck(seconds):
    """git 寫到一半當機留下的鎖定檔。"""
    path = vault.folder() / ".git" / "index.lock"
    path.touch()
    os.utime(path, (time.time() - seconds,) * 2)
    return path


def on_github(tmp_path):
    return json.loads(git("--git-dir", tmp_path / "characters.git", "show", "main:shared/skill-categories.json"))


def test_a_git_failure_is_reported_and_the_change_is_sent_next_time(at, tmp_path, monkeypatch):
    skills.place("beta", ("工作", "檢查"))
    lock = stuck(seconds=60)
    with pytest.raises(BackupError, match="自動清掉"):
        category_sync.sync()
    lock.unlink()
    real, failed = state.run_limited, []

    def run(args, timeout, env=None):  # add 失敗一次
        if "add" in args and not failed:
            failed.append(1)
            return subprocess.CompletedProcess(args, 128, "", "fatal")
        return real(args, timeout, env)

    monkeypatch.setattr(state, "run_limited", run)
    with pytest.raises(BackupError):
        category_sync.sync()
    category_sync.sync()
    assert on_github(tmp_path)["工作"]["檢查"] == ["gamma", "beta"] and skills.category_of("beta") == ("工作", "檢查") and news() is None


def test_what_was_recorded_while_git_was_stuck_is_not_trusted(at):
    skills.place("beta", ("工作", "檢查"))
    path = state.state_dir() / category_sync.FILE
    data = json.loads(path.read_text(encoding="utf-8"))  # 以前的版本：其實沒推上去，卻記成兩邊一致
    path.write_text(json.dumps({**data, "data": skills.categories()}), encoding="utf-8")
    lock = stuck(seconds=3600)
    category_sync.sync()
    assert not lock.exists() and skills.category_of("beta") == ("工作", "檢查") and news() is None
    assert category_sync.status()["apart"] == [{"skill": "beta", "here": "檢查", "there": "寫程式"}]


@pytest.mark.parametrize("skill, where, shown", [("speak", ("語音助教", "控制與說話"), "控制與說話"), ("beta", None, "未分類")])
def test_a_doubtful_record_never_undoes_a_change(at, skill, where, shown):
    skills.place(skill, ("我的", "常用"))
    category_sync.sync()
    skills.place(skill, where)  # 放回預設的位置，或改成未分類
    stuck(seconds=3600)
    category_sync.sync()
    assert skills.category_of(skill) == (where or ("未分類", "")) and news() is None
    assert category_sync.status()["apart"] == [{"skill": skill, "here": shown, "there": "常用"}]
    category_sync.choose(skill, "here")
    category_sync.sync()
    assert skills.category_of(skill) == (where or ("未分類", "")) and category_sync.status()["apart"] == []


@pytest.mark.parametrize("change", ["換一個 skill", "整理分類"])
def test_a_new_computer_only_sends_what_the_user_changed(at, tmp_path, change):
    moved = {"我的": {"工具": [name for names in skills.DEFAULT_CATEGORIES["語音助教"].values() for name in names]}, **START}
    skills.write_categories(moved)
    category_sync.sync()
    at("windows")  # 還沒同步過，畫面上是預設的分類
    if change == "換一個 skill":
        skills.place("epsilon", ("新的", "剛裝的"))
    else:
        skills.save_categories([*skills.editable_categories(), {"name": "新的", "subs": [{"name": "剛裝的", "skills": []}]}])
    category_sync.sync()
    after = {**moved, "新的": {"剛裝的": ["epsilon"] if change == "換一個 skill" else []}}
    assert category_sync.status()["apart"] == [] and skills.categories() == after and on_github(tmp_path) == after
    at("mac")
    category_sync.sync()
    assert skills.categories() == after


def test_a_new_computer_keeps_built_in_skills_the_user_moved(at):
    skills.write_categories({**START, **skills.DEFAULT_CATEGORIES})
    category_sync.sync()
    at("windows")
    skills.place("speak", ("我的", "常用"))
    category_sync.sync()
    assert skills.category_of("speak") == ("我的", "常用") and category_sync.status()["apart"] == []


def test_two_open_questions_do_not_keep_sending_the_order_back_and_forth(at, tmp_path):
    at("windows")
    category_sync.sync()
    skills.place("alpha", ("其他", "外面的"))
    category_sync.sync()
    at("mac")
    skills.place("alpha", ("工作", "檢查"))
    category_sync.sync()
    skills.place("beta", ("其他", "外面的"))
    category_sync.sync()
    at("windows")
    skills.place("beta", ("工作", "檢查"))
    commits = lambda: git("--git-dir", tmp_path / "characters.git", "rev-list", "--count", "main")
    category_sync.sync()
    before = commits()
    for computer in ("mac", "windows") * 2:
        at(computer)
        category_sync.sync()
        assert len(category_sync.status()["apart"]) == 1
    assert commits() == before


def test_a_choice_that_could_not_be_saved_can_be_made_again(at, monkeypatch):
    at("windows")
    category_sync.sync()
    skills.place("beta", ("其他", "外面的"))
    category_sync.sync()
    at("mac")
    skills.place("beta", ("工作", "檢查"))
    category_sync.sync()

    def locked(data):
        raise PermissionError(13, "Access is denied")

    with monkeypatch.context() as patch, pytest.raises(PermissionError):
        patch.setattr(skills, "write_categories", locked)
        category_sync.choose("beta", "there")
    category_sync.sync()
    assert [item["skill"] for item in category_sync.status()["apart"]] == ["beta"]
    category_sync.choose("beta", "there")
    category_sync.sync()
    assert skills.category_of("beta") == ("其他", "外面的")


def test_waiting_for_a_backup_is_explained_without_file_names(at, monkeypatch):
    monkeypatch.setattr(vault, "LOCK_WAIT", 0)
    with vault._lock(), pytest.raises(BackupError, match="正在備份或還原") as told:
        category_sync.sync()
    assert "lock" not in str(told.value)


def test_arranging_does_not_undo_what_arrived_meanwhile(at):
    before = skills.editable_categories()
    skills.place("beta", ("工作", "檢查"))  # 開著整理視窗時，另一台的修改同步進來
    edited = json.loads(json.dumps(before))
    edited[1]["name"] = "別的"
    changed = skills.save_categories(edited, before)
    assert skills.categories() == {"工作": {"寫程式": ["alpha"], "檢查": ["gamma", "beta"]}, "別的": {"外面的": ["delta"]}} and changed == ["delta"]


# ---- 在背景做 ----

def test_the_background_check_connects_only_when_there_is_something_to_do(at, tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(category_sync, "start", lambda every=0: started.append(1))

    def connects():
        started.clear()
        category_sync.check()
        return started == [1]

    at("mac")
    category_sync.sync()
    assert not connects()
    skills.put("alpha", ("其他", "外面的"))
    assert connects()
    category_sync.sync()
    assert not connects()
    with monkeypatch.context() as patch:
        patch.setattr(vault, "_push", lambda *a: "連不上")
        skills.put("alpha", ("工作", "寫程式"))
        with pytest.raises(BackupError):
            category_sync.sync()
        skills.put("alpha", ("其他", "外面的"))
    assert connects()  # 改回原本的樣子，但上次沒做成：另一台有沒有改過還不知道
    category_sync.sync()
    assert not connects()
    monkeypatch.setattr(github, "place", lambda: {"owner": "t", "global": "x", "characters": "x"})  # 換了備份的地方
    assert connects()


def test_the_background_check_is_quiet_when_nobody_sorted_anything(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(github, "place", lambda: {"owner": "t", "global": "x", "characters": "x"})
    monkeypatch.setattr(category_sync, "start", lambda every=0: pytest.fail("不用連網路"))
    category_sync.check()


def test_the_page_never_waits_and_changes_made_meanwhile_are_not_missed(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(category_sync, "_job", {"running": False, "again": False, "tried": 0.0, "problem": ""})
    ran = []

    def slow():
        ran.append(1)
        time.sleep(.2)
        if len(ran) == 2:
            raise BackupError("連不上 GitHub")

    monkeypatch.setattr(category_sync, "sync", slow)
    category_sync.start()
    assert ran == [] and category_sync.status()["on"] is False  # 還沒選備份的位置
    monkeypatch.setattr(github, "place", lambda: {"owner": "t", "global": "x", "characters": "x"})
    category_sync.start()
    assert category_sync.status()["running"]
    category_sync.start(every=60)  # 打開頁面：已經在做了
    category_sync.start()  # 又改了一次
    for _ in range(100):
        if not category_sync.status()["running"]:
            break
        time.sleep(.02)
    assert len(ran) == 2 and category_sync.status()["problem"] == "連不上 GitHub"
    category_sync.start(every=60)
    assert len(ran) == 2  # 剛試過
    category_sync._job["tried"] -= category_sync.RETRY + 1  # 失敗的不用等滿 60 秒
    category_sync.start(every=60)
    for _ in range(100):
        if not category_sync.status()["running"]:
            break
        time.sleep(.02)
    assert len(ran) == 3 and category_sync.status()["problem"] == ""
    category_sync._job["tried"] -= category_sync.RETRY + 1
    category_sync.start(every=60)
    assert len(ran) == 3  # 成功的還是 60 秒
    features.set_enabled("backup", False)
    assert category_sync.status()["on"] is False


def test_the_buttons_on_the_page(at):
    at("windows")
    category_sync.sync()
    assert dashboard.act("/api/skills/seen", {})[0] == 200 and news() is None
    assert dashboard.act("/api/skills/choose", {"skill": "beta", "use": "here"})[0] == 400
    tree = skills.editable_categories()
    assert dashboard.act("/api/skills/categories", {"categories": tree, "before": tree})[0] == 200 and skills.categories() == START
