"""建模流程：每一步接得起來、停在該停的地方、服務重開能接著做。外部的東西（Claude、切圖網站、綁定工具）都用假的。"""

import json
import socket
import struct
import subprocess
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path

import pytest

from assistant_speaker_for_c import dashboard, github, state, voices

import numpy as np
from PIL import Image, ImageDraw

from assistant_speaker_for_c.modeling import ask, ask_api, build, characters, finished, mouth, projects, prompts, psd, rig, secret, seethrough, style, vault

REAL = {"describe": prompts.describe, "check": prompts.check, "check_second": prompts.check_second, "cut": seethrough.cut}  # 下面會換成假的

@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(state, "notify", lambda *a: None)
    monkeypatch.setattr(prompts, "describe", lambda *a: {"appearance": "金色長髮", "adjust": "披風放後面", "background": "淺藍色", "name": "小金"})
    monkeypatch.setattr(prompts, "check", lambda image: {"mouth_open": True, "problems": [], "fix": ""})
    monkeypatch.setattr(prompts, "check_second", lambda first, second: {"eyes_closed": True, "mouth_closed": True, "same": True})
    monkeypatch.setattr(seethrough, "cut", lambda image, check: b"8BPS")
    monkeypatch.setattr(projects, "AGAIN", 0.01)
    monkeypatch.setattr(projects, "_image_step", lambda kind, source, target, *rest: target.write_bytes(b"x") and "")

    def make(source, folder, say=None, blush=True):
        (folder / "character.p2lrt").write_bytes(b"model")
        return folder / "character.p2lrt"

    monkeypatch.setattr(rig, "build", make)


@pytest.fixture
def picture(tmp_path):
    path = tmp_path / "圖 1.png"
    Image.new("RGB", (640, 800), "gray").save(path)
    return str(path)


def only():
    return projects.listing()[0]


def test_two_drops_make_a_character(picture):
    project = projects.create(picture)
    assert "以角色參考圖為準" in only()["prompt"]  # Claude 還沒寫好之前就有固定的可以用
    projects.run(project)
    now = only()
    assert now["step"] == "ready" and now["custom"] and "金色長髮" in now["prompt"] and "淺藍色" in now["prompt"] and now["name"] == "小金"
    projects.draw(project, picture)
    projects.run(project)
    assert only()["step"] == "done"
    assert [(c["id"], c["name"]) for c in characters.listing()] == [(project, "小金")]


def test_without_claude_the_fixed_prompt_and_the_picture_still_work(picture, monkeypatch):
    def silent(*a):
        raise ask.AskError("額度用完了")

    monkeypatch.setattr(prompts, "describe", silent)
    monkeypatch.setattr(prompts, "check", silent)
    project = projects.create(picture, "阿金", "身高 170")
    projects.run(project)
    assert only()["step"] == "ready" and not only()["custom"] and "身高 170" in only()["prompt"] and "額度用完了" in only()["message"]
    projects.draw(project, picture)
    projects.run(project)
    assert only()["step"] == "done"


def test_a_bad_picture_stops_with_the_reason_unless_the_person_insists(picture, monkeypatch):
    monkeypatch.setattr(prompts, "check", lambda image: {"mouth_open": False, "problems": ["側臉"], "fix": "請改成正面"})
    project = projects.create(picture)
    projects.draw(project, picture)
    projects.run(project)
    assert (only()["step"], only()["problems"], only()["fix"]) == ("rejected", ["側臉"], "請改成正面")
    projects.draw(project, "", anyway=True)
    projects.run(project)
    assert only()["step"] == "done"


def test_a_picture_that_cannot_be_cut_asks_for_another_one_and_never_cuts_it_again(picture, monkeypatch):
    def step(kind, source, target, *rest):
        if kind == "repair":
            raise projects.Unusable("嘴巴")
        return target.write_bytes(b"x") and ""

    monkeypatch.setattr(projects, "_image_step", step)
    project = projects.create(picture)
    projects.draw(project, picture)
    projects.run(project)
    assert only()["step"] == "rejected" and "嘴巴" in only()["message"] and only()["fix"] and not only()["insist"]
    with pytest.raises(ValueError):
        projects.draw(project, "", anyway=True)
    projects.draw(project, picture)
    assert only()["insist"] and only()["step"] == "checking"


@pytest.fixture
def steps(monkeypatch):
    """記下影像處理和切圖各跑了什麼。"""
    done = []

    def step(kind, source, target, *rest):
        done.append((kind, *map(str, rest)))
        target.write_bytes(b"x")
        return ""

    monkeypatch.setattr(projects, "_image_step", step)
    monkeypatch.setattr(seethrough, "cut", lambda image, check: done.append(("cut",)) or b"8BPS")
    return done


def test_the_second_picture_can_come_early_or_after_the_character_is_done(picture, steps):
    early, late = projects.create(picture, "早"), projects.create(picture, "晚")
    with pytest.raises(ValueError):
        projects.add_second(early, picture)  # 還沒有第一張
    projects.draw(early, picture)
    projects.add_second(early, picture)
    assert projects._read(early)["step"] == "checking"  # 不打斷正在做的
    projects.run(early)
    assert [step[0] for step in steps] == ["prepare", "cut", "repair"] and steps[-1][-1] == "eyes,mouth"

    projects.draw(late, picture)
    projects.run(late)
    assert "second.png" not in " ".join(steps[-1]) and not projects.second_of(late)["added"]
    characters.save(late, {"description": "很冷淡"})
    steps.clear()
    projects.add_second(late, picture)
    projects.run(late)
    assert [step[0] for step in steps] == ["repair"]  # 不用再切一次圖
    assert projects.second_of(late)["added"] and projects._read(late)["step"] == "done"
    assert {c["id"]: c["description"] for c in characters.listing()}[late] == "很冷淡"
    projects.draw(late, picture)  # 換了第一張，原本的第二張就不能用了
    assert not projects.second_of(late) and not (projects.root() / late / "second.png").exists()


@pytest.mark.parametrize("found, used, said", [
    ({"eyes_closed": True, "mouth_closed": False, "same": True}, "eyes", "嘴巴沒有閉好"),
    ({"eyes_closed": False, "mouth_closed": False, "same": True}, "", "眼睛和嘴巴沒有閉好"),
    ({"eyes_closed": True, "mouth_closed": True, "same": False}, "", "差太多"),
])
def test_a_second_picture_that_does_not_fit_never_stops_the_work(picture, steps, monkeypatch, found, used, said):
    monkeypatch.setattr(prompts, "check_second", lambda first, second: found)
    project = projects.create(picture)
    projects.draw(project, picture)
    projects.add_second(project, picture)
    projects.run(project)
    second = projects.second_of(project)
    assert projects._read(project)["step"] == "done" and said in second["note"] and second["added"] == bool(used)
    assert (steps[-1][-1] == used) if used else (len(steps[-1]) == 3)


def test_a_second_picture_that_cannot_be_lined_up_is_explained(picture, monkeypatch):
    from assistant_speaker_for_c.modeling import closed

    monkeypatch.setattr(projects, "_image_step", lambda kind, source, target, *rest: target.write_bytes(b"x") and f"補回脖子、{closed.DIFFERENT}")
    project = projects.create(picture)
    projects.draw(project, picture)
    projects.add_second(project, picture)
    projects.run(project)
    assert projects.second_of(project) == {"prompt": prompts.SECOND, "added": False, "note": closed.DIFFERENT}


def test_a_picture_can_be_replaced_while_it_is_being_repaired(tmp_path, monkeypatch):
    """修圖要好一陣子，這時候換一張第二張圖不能失敗。Windows 上檔案開著就換不掉。"""
    from assistant_speaker_for_c.modeling import repair

    made = Image.new("RGBA", (8, 8), "red")

    class Slow:
        size, log = 8, []

        def __init__(self, *arguments):
            self.held = arguments  # 真的修圖時也一直拿著這些圖

        def run(self):
            for name in ("square.png", "second.png"):
                made.save(tmp_path / "new.png")
                (tmp_path / "new.png").replace(tmp_path / name)
            return [("face", made)]

    monkeypatch.setattr(repair, "Repair", Slow)
    for name in ("square.png", "second.png"):
        made.save(tmp_path / name)
    psd.write(tmp_path / "cut.psd", [("face", made)], 8)
    build.repair(tmp_path / "square.png", tmp_path / "cut.psd", tmp_path / "done.psd", "yes", str(tmp_path / "second.png"), "eyes")
    assert (tmp_path / "done.psd").exists()


def test_a_finished_character_can_be_made_again_without_cutting(picture, steps):
    project = projects.create(picture)
    projects.draw(project, picture)
    projects.add_second(project, picture)
    projects.run(project)
    characters.save(project, {"name": "改過的名字", "style": {"smile": 0.2}})
    before = list(steps)
    projects.retry(project)
    assert projects._read(project)["step"] == "repairing"
    projects.run(project)
    again = steps[len(before):]
    assert projects._read(project)["step"] == "done" and [name for name, *_ in again] == [name for name, *_ in before if name in ("repair", "rig")]
    assert projects.second_of(project)["added"]  # 第二張圖照樣用上
    kept = characters.listing()[0]
    assert kept["name"] == "改過的名字" and kept["style"]["smile"] == 0.2
    (projects._path(project) / "cut.psd").unlink()
    with pytest.raises(ValueError, match="沒辦法重做"):
        projects.retry(project)
    assert projects._read(project)["step"] == "done"


def test_the_result_stays_until_the_user_has_seen_it(picture, monkeypatch):
    def makes(notes, model):
        monkeypatch.setattr(projects, "_image_step", lambda kind, source, target, *rest: target.write_bytes(b"x") and (notes if kind == "repair" else ""))
        monkeypatch.setattr(rig, "build", lambda psd, folder, **_: (folder / "character.p2lrt").write_bytes(model) and folder / "character.p2lrt")

    told = []
    monkeypatch.setattr(state, "notify", lambda title, text: told.append(text))
    makes("補回睫毛 r、補回睫毛 l", b"1")
    project = projects.create(picture)
    projects.draw(project, picture)
    projects.run(project)
    assert "放進「我的角色」" in only()["finished"]["title"] and only()["finished"]["changes"] == []
    characters.save(project, {"name": "改過的名字"})
    makes("補回睫毛 r、補回睫毛 l、從原圖補回 face（959 像素）、從原圖補回 face（904 像素）、嘴巴去掉多切的皮膚", b"2")
    projects.retry(project)
    assert only()["finished"] is None  # 又開始做，上一次的就不用留了
    projects.run(project)
    assert "這次多修正了" in only()["finished"]["title"] and only()["finished"]["changes"] == ["補回臉缺掉的地方", "嘴巴去掉多切的皮膚"]
    assert told[-1] == "「改過的名字」重做好了，已經換成新的樣子。"
    assert only()["finished"]  # 看了、更新了都還在，按了才不見
    assert dashboard.act("/api/modeling/seen", {"id": project})[0] == 200 and only()["finished"] is None and only()["step"] == "done"
    projects.retry(project)
    projects.run(project)
    assert "一模一樣" in only()["finished"]["title"] and only()["finished"]["changes"] == []
    state.remove_tree(characters.folder(project))
    assert only()["finished"] is None  # 角色刪掉了


def test_a_redo_that_failed_first_is_still_compared_with_the_original(picture, monkeypatch):
    project = projects.create(picture)
    projects.draw(project, picture)
    projects.run(project)
    works = rig.build
    monkeypatch.setattr(rig, "build", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("綁定壞了")))
    projects.retry(project)
    projects.run(project)
    assert only()["step"] == "failed" and only()["finished"] is None
    monkeypatch.setattr(rig, "build", works)
    projects.retry(project)
    projects.run(project)
    assert "一模一樣" in only()["finished"]["title"]


def test_repair_notes_are_told_in_plain_words():
    notes = "handwear-r 移到衣服前面、handwear-l 移到衣服前面、補回胸前長髮 r（12 像素）、從原圖補回 back hair（9 像素）、從原圖補回 topwear r（9 像素）、加上 eye_close-r、加上 mouth_close、第二張圖上找不到 eye_close-l、不用修"
    assert finished.plain(notes) == ["手移到衣服前面", "補回胸前的長髮", "補回後面的頭髮缺掉的地方", "補回衣服缺掉的地方", "眨眼改用第二張圖的眼睛", "閉嘴改用第二張圖的嘴巴", "第二張圖上找不到閉著的眼睛"]
    assert finished.plain("不用修") == finished.plain("") == []


def test_only_characters_made_here_can_get_a_second_picture():
    assert projects.second_of("gold") is None and projects.second_of("Aa_1") is None


def test_out_of_quota_waits_and_continues_or_takes_a_psd(picture, monkeypatch, tmp_path):
    def busy(image, check):
        raise seethrough.Busy(time.time() + 3600, anonymous=True)

    monkeypatch.setattr(seethrough, "cut", busy)
    project = projects.create(picture)
    projects.draw(project, picture)
    projects.run(project)
    assert only()["step"] == "waiting" and only()["retry_at"] > time.time() + 3000 and "沒有認出" not in only()["message"]
    seethrough.set_token("hf_" + "a" * 30)
    projects.retry(project)
    projects.run(project)
    assert "沒有認出你的 token" in only()["message"]
    with pytest.raises(ValueError):
        projects.use_psd(project, picture)  # 不是 PSD
    own = tmp_path / "自己切的.psd"
    own.write_bytes(b"8BPS...")
    projects.use_psd(project, str(own))
    projects.run(project)
    assert only()["step"] == "done"


def test_cutting_never_starts_by_itself(picture, monkeypatch):
    """額度恢復了也不自己切；服務重開時，切到一半的也停下來等使用者按。"""
    calls = []

    def busy(image, check):
        calls.append(1)
        raise seethrough.Busy(time.time() - 1)  # 恢復時間已經過了

    monkeypatch.setattr(seethrough, "cut", busy)
    waiting, broken = projects.create(picture, "甲"), projects.create(picture, "乙")
    projects.draw(waiting, picture)
    projects.run(waiting)
    projects._next(broken, "cutting")
    rounds = []

    def rest(*a):
        rounds.append(1)
        if len(rounds) == 3:
            raise SystemExit

    monkeypatch.setattr(projects._wake, "wait", rest)
    with pytest.raises(SystemExit):
        projects._loop()
    now = {item["name"]: item for item in projects.listing()}
    assert len(calls) == 1 and now["甲"]["step"] == "waiting" and now["甲"]["recovered"]
    assert now["乙"]["step"] == "failed" and "中斷" in now["乙"]["message"]


def until(ready, seconds=10):
    end = time.time() + seconds
    while not ready():
        assert time.time() < end, "等太久了"
        time.sleep(0.01)


@pytest.fixture
def worker(monkeypatch):
    """真的開背景執行緒，跑完這個測試就停下來。"""
    class Over(BaseException):
        pass

    threads, real = [], projects._all

    def begin():
        threads.append(threading.Thread(target=projects._work, daemon=True))
        threads[0].start()
        return threads[0]

    yield begin

    def over():
        raise Over

    projects._all = over
    projects._wake.set()
    monkeypatch.setattr(threading, "excepthook", lambda _: None)
    for thread in threads:
        thread.join(10)
    assert not any(thread.is_alive() for thread in threads)
    projects._all = real


@pytest.mark.parametrize("full", ["project.json", "cut.psd"])
def test_a_full_disk_waits_and_never_cuts_twice(picture, steps, monkeypatch, worker, full):
    """切好之後存不進去：只重試存檔，不重切。有空間之後接著做完，其他角色也照常做。"""
    write, room = state.write_atomic, threading.Event()

    def limited(path, content):
        if ("cut",) in steps and path.name == full and not room.is_set():
            raise OSError(28, "No space left on device")
        write(path, content)

    monkeypatch.setattr(state, "write_atomic", limited)
    project = projects.create(picture, "甲")
    projects.draw(project, picture)
    thread = worker()
    until(lambda: "存不進去" in only()["message"])
    time.sleep(0.1)
    assert steps.count(("cut",)) == 1 and thread.is_alive() and only()["step"] == "cutting"
    room.set()
    until(lambda: only()["step"] == "done")
    assert steps.count(("cut",)) == 1 and "存不進去" not in only()["message"]
    other = projects.create(picture, "乙")
    until(lambda: projects._read(other)["step"] == "ready")


def test_a_picture_that_was_cut_before_the_restart_is_not_cut_again(picture, steps, worker):
    """圖切好、也存了，只是服務重開之前進度沒存到。"""
    project = projects.create(picture)
    projects.draw(project, picture)
    projects._next(project, "cutting")
    (projects._path(project) / "cut.psd").write_bytes(b"8BPS")
    worker()
    until(lambda: only()["step"] == "done")
    assert ("cut",) not in steps


def test_the_worker_survives_a_file_that_cannot_be_read(picture, steps, monkeypatch, worker):
    """讀不到的那一個先跳過；上次切到一半的，讀得到之後也是停下來，不自己切。"""
    monkeypatch.setattr(projects, "LOOK_AGAIN", 0.05)
    broken, fine = projects.create(picture, "甲"), projects.create(picture, "乙")
    projects._next(broken, "cutting")
    read, held = state.read_text, threading.Event()
    held.set()

    def locked(path, *wait):
        if held.is_set() and path.parent.name == broken:
            raise PermissionError(13, "檔案正被使用")
        return read(path, *wait)

    monkeypatch.setattr(state, "read_text", locked)
    thread = worker()
    until(lambda: projects._read(fine)["step"] == "ready")
    assert [item["name"] for item in projects.listing()] == ["乙"]
    held.clear()
    until(lambda: projects._read(broken)["step"] == "failed")
    assert "中斷" in projects._read(broken)["message"] and ("cut",) not in steps
    projects.retry(broken)  # 使用者按了才切
    (projects._path(broken) / "drawn.png").write_bytes(b"x")
    until(lambda: projects._read(broken)["step"] == "done")
    assert steps.count(("cut",)) == 1 and thread.is_alive()


def test_the_worker_starts_over_after_an_unexpected_error(picture, steps, monkeypatch, worker):
    project = projects.create(picture)
    projects.draw(project, picture)
    run, broken = projects.run, []

    def once(name):
        if not broken:
            broken.append(name)
            projects._next(name, "cutting")
            raise KeyError("沒想到的錯")
        run(name)

    monkeypatch.setattr(projects, "run", once)
    worker()
    until(lambda: only()["step"] == "failed")
    assert "中斷" in only()["message"] and ("cut",) not in steps  # 不知道切了沒有，所以等使用者按
    projects.retry(project)
    until(lambda: only()["step"] == "done")
    assert steps.count(("cut",)) == 1


@pytest.mark.parametrize("before", ["waiting", "failed", "rejected"])
def test_pressing_twice_cuts_only_once(picture, monkeypatch, before):
    """第二下在切圖的時候才進來，像是畫面還沒更新。"""
    cuts, answers = [], {"waiting": seethrough.Busy(time.time()), "failed": RuntimeError("切圖失敗")}

    def press():
        projects.draw(project, "", anyway=True) if before == "rejected" else projects.retry(project)

    def cut(image, check):
        cuts.append(1)
        if len(cuts) == 1 and before in answers:
            raise answers[before]
        if len(cuts) < 5:
            press()
        return b"8BPS"

    monkeypatch.setattr(seethrough, "cut", cut)
    if before == "rejected":
        monkeypatch.setattr(prompts, "check", lambda image: {"mouth_open": False, "problems": ["側臉"], "fix": "請改成正面"})
    project = projects.create(picture)
    projects.draw(project, picture)
    projects.run(project)
    assert only()["step"] == before
    cuts[1:] = []
    press()
    press()
    projects.run(project)
    assert only()["step"] == "done" and len(cuts) == (1 if before == "rejected" else 2)
    projects.draw(project, "", anyway=True)  # 已經做好了，晚到的那一下不算
    assert only()["step"] == "done"


def test_a_picture_replaced_while_cutting_never_mixes_with_the_old_one(picture, tmp_path, monkeypatch):
    """切圖途中換了新圖：舊圖切好的不能留下來，不然新圖會配到舊的圖層。"""
    cuts = []

    def cut(image, check):
        cuts.append(1)
        if len(cuts) > 1:
            raise seethrough.Busy(time.time() + 3600)
        check()  # 還是同一張圖，繼續等
        projects.draw(project, picture)
        with pytest.raises(projects.Stale):
            check()  # 換過圖了，不用再等
        return b"8BPS old"

    monkeypatch.setattr(seethrough, "cut", cut)
    project = projects.create(picture)
    projects.draw(project, picture)
    projects.run(project)
    assert only()["step"] == "waiting" and not (projects._path(project) / "cut.psd").exists()


def test_a_picture_replaced_just_before_cutting_is_not_sent(picture, steps, monkeypatch):
    """準備切圖的時候換了圖：舊的不用再送去切，做到一半的也不能留給新圖用。"""
    step, checks = projects._image_step, []

    def replaced(kind, source, target, *rest):
        if not steps:
            projects.draw(project, picture)
        return step(kind, source, target, *rest)

    monkeypatch.setattr(projects, "_image_step", replaced)
    monkeypatch.setattr(prompts, "check", lambda image: checks.append(1) or {"mouth_open": True, "problems": ["側臉"] * (len(checks) - 1), "fix": ""})
    project = projects.create(picture)
    projects.draw(project, picture)
    projects.run(project)
    assert only()["step"] == "rejected" and steps == [("prepare",)] and not (projects._path(project) / "square.png").exists()


def test_replacing_a_picture_while_a_file_is_held_by_another_program(picture, tmp_path, monkeypatch):
    """圖換不掉：切好的圖層要留著，不然得多切一次。圖換了、舊的圖層刪不掉：照樣從頭做，不能拿舊的來用。"""
    cuts = []
    monkeypatch.setattr(seethrough, "cut", lambda image, check: cuts.append(1) or b"8BPS")
    project = projects.create(picture)
    projects.draw(project, picture)
    projects.run(project)
    folder, move, unlink = projects._path(project), state.move, Path.unlink
    old, new = (folder / "drawn.png").read_bytes(), tmp_path / "新圖.png"
    Image.new("RGB", (640, 800), "red").save(new)

    def held(work, name):
        def attempt(path, *rest, **kind):
            if name in (path.name, *(getattr(other, "name", "") for other in rest)):
                raise PermissionError(13, "檔案正被使用")
            return work(path, *rest, **kind)
        return attempt

    with monkeypatch.context() as patch:
        patch.setattr(state, "move", held(move, "drawn.png"))
        with pytest.raises(PermissionError):
            projects.draw(project, str(new))
    assert (folder / "drawn.png").read_bytes() == old and (folder / "cut.psd").exists() and only()["step"] == "done"

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", held(unlink, "cut.psd"))
        projects.draw(project, str(new))
    assert (folder / "drawn.png").read_bytes() != old and only()["step"] == "checking"
    projects.run(project)
    assert len(cuts) == 2 and only()["step"] == "done"


def test_a_character_can_be_deleted_while_its_progress_is_being_read(picture, monkeypatch):
    """等切圖的時候一直在讀進度檔。Windows 上讀到一半的檔案刪不掉，所以要等讀完再刪。"""
    project, reading = projects.create(picture), threading.Event()

    def slow(path, *wait):
        with open(path, encoding="utf-8") as file:
            if not reading.is_set():  # 只有第一次讀得慢
                reading.set()
                time.sleep(0.5)
            return file.read()

    monkeypatch.setattr(state, "read_text", slow)
    reader = threading.Thread(target=projects._read, args=[project])
    reader.start()
    reading.wait(10)
    projects.remove(project)
    reader.join()
    assert not (projects._path(project) / "project.json").exists()


def test_a_half_restored_folder_is_not_a_character(picture):
    folder = projects._path(projects.create(picture))
    folder.rename(folder.with_name(f".{folder.name}.new"))
    assert projects.listing() == []  # 算進去的話，背景執行緒會一直找它，停不下來


def test_a_new_picture_removes_what_was_made_from_the_old_one(picture):
    project = projects.create(picture)
    projects.draw(project, picture)
    projects.run(project)
    folder = projects._path(project)
    assert (folder / "square.png").exists() and (folder / "cut.psd").exists()
    projects.draw(project, picture)
    assert not (folder / "square.png").exists() and not (folder / "cut.psd").exists()


def test_a_character_replaced_or_deleted_while_rigging_is_not_added(picture, monkeypatch):
    works = rig.build

    def make(change):
        def build(*a, **k):
            made = works(*a, **k)
            monkeypatch.setattr(rig, "build", works)
            change()
            return made
        return build

    project = projects.create(picture)
    projects.draw(project, picture)
    seen = []
    monkeypatch.setattr(prompts, "check", lambda image: seen.append(len(characters.listing())) or {"mouth_open": True, "problems": [], "fix": ""})
    monkeypatch.setattr(rig, "build", make(lambda: projects.draw(project, picture)))
    projects.run(project)
    assert seen == [0, 0] and only()["step"] == "done"  # 第二張開始檢查時，舊圖做的還沒進清單

    gone = projects.create(picture)
    projects.draw(gone, picture)
    monkeypatch.setattr(rig, "build", make(lambda: (projects._path(gone) / "project.json").unlink()))
    projects.run(gone)
    assert [item["id"] for item in characters.listing()] == [project]


def test_what_is_left_alone_for_thirty_days_is_deleted(picture):
    names = {}
    for name, step, days in (("放著的", "waiting", 31), ("剛動過的", "waiting", 29), ("做好的", "done", 99), ("正在做的", "rigging", 99)):
        names[name] = project = projects.create(picture, name)
        path = projects._path(project) / "project.json"
        path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "step": step, "updated": time.time() - days * 86400}), encoding="utf-8")
    projects.pack(names["剛動過的"])
    projects.clean()
    left = {item["name"]: item["expires"] for item in projects.listing()}
    assert set(left) == {"剛動過的", "做好的", "正在做的"} and left["做好的"] is None and left["剛動過的"] > time.time() + 29 * 86400


REPLY = b'{"id":1,"result":{"structuredContent":{"ok":true,"data":{"state":"s"}}}}'


@pytest.mark.parametrize("body, ok", [
    (REPLY, True),  # 防毒軟體改過的：標頭說分段，內容沒有分段
    (b"event: message\ndata: " + REPLY + b"\n\n", True),  # 同樣被改過，用事件的格式回答
    (b"", False),  # 同樣被改過，本來就沒有內容
    (b"".join(b"%x\r\n%s\r\n" % (len(part), part) for part in (REPLY[:29], REPLY[29:], b"")), True),  # 真的分段
], ids=["rewritten", "event", "empty", "chunked"])
def test_rig_replies_are_understood_even_when_an_antivirus_rewrote_them(body, ok):
    server = socket.create_server(("127.0.0.1", 0))

    def answer():
        with server, server.accept()[0] as client:
            request = b""
            while b"workspace_overview" not in request:
                request += client.recv(65536)
            client.sendall(b"HTTP/1.1 200 OK\r\ntransfer-encoding: chunked\r\nmcp-session-id: 7\r\n\r\n" + body)

    threading.Thread(target=answer, daemon=True).start()
    tool = object.__new__(rig._Tool)
    tool.port, tool.headers, tool.session = server.getsockname()[1], {"Connection": "close"}, {}
    assert tool.ask("workspace_overview")["ok"] is ok
    assert tool.session == {"Mcp-Session-Id": "7"}


def test_a_failure_can_be_retried_from_the_same_step(picture, monkeypatch):
    good = rig.build
    monkeypatch.setattr(rig, "build", lambda *a, **k: (_ for _ in ()).throw(rig.RigError("綁定工具沒有啟動。")))
    project = projects.create(picture)
    projects.draw(project, picture)
    projects.run(project)
    assert (only()["step"], only()["message"]) == ("failed", "綁定工具沒有啟動。")
    monkeypatch.setattr(rig, "build", good)
    projects.retry(project)
    assert only()["step"] == "rigging"  # 不用重新切圖，免得浪費次數
    projects.run(project)
    assert only()["step"] == "done"


def test_a_new_picture_replaces_the_one_being_worked_on(picture, monkeypatch):
    project = projects.create(picture)
    calls = []

    def swap(image):
        calls.append(1)
        if len(calls) == 1:
            projects.draw(project, picture)  # 做到一半又換了一張
        return {"mouth_open": True, "problems": [], "fix": ""}

    monkeypatch.setattr(prompts, "check", swap)
    projects.draw(project, picture)
    projects.run(project)
    assert len(calls) == 2 and only()["step"] == "done"


def test_only_pictures_and_known_projects(picture, tmp_path):
    text = tmp_path / "a.txt"
    text.write_text("x")
    with pytest.raises(ValueError):
        projects.create(str(text))
    assert projects.listing() == []
    for bad in ("../x", "nope"):
        with pytest.raises(ValueError):
            projects.draw(bad, picture)


def test_personality_and_voice_keep_what_was_tuned_by_hand(picture):
    path = characters.folder("gold")
    path.mkdir(parents=True)
    (path / "character.p2lrt").write_bytes(b"x")
    (path / "profile.json").write_text(json.dumps({"name": "金髮", "limits": {"ParamMouthForm": [-1, -0.2]}}), encoding="utf-8")
    male = voices.find("雲哲")
    characters.save("gold", {"style": {"smile": 9, "energy": 0.5}, "replace": {"微笑": "認可", "生氣": "生氣"}, "voice": male.id})
    saved = characters.listing()[0]
    assert saved["style"] == {"smile": 1.0, "energy": 0.5, "eyes": 1.0, "mouth": 0.0} and saved["replace"] == {"微笑": "認可"}
    assert saved["voice"] == male.id and voices.saved() != male  # 還不是目前的人物，不動現在的聲音
    assert json.loads((path / "profile.json").read_text(encoding="utf-8"))["limits"] == {"ParamMouthForm": [-1, -0.2]}
    voices.select_character("gold")
    assert voices.saved() == male


@pytest.mark.parametrize("wrong", [{"style": {"smile": "很多", "energy": 0.5}}, {"style": {"smile": None, "energy": 0.5}, "replace": ["微笑"]}, {"style": {"smile": 10 ** 400, "energy": 0.5}, "replace": "微笑"}])
def test_one_broken_profile_does_not_hide_the_others(wrong):
    for name, about in (("bad", {"name": "壞的", **wrong}), ("gold", {"name": "金髮"})):
        path = characters.folder(name)
        path.mkdir(parents=True)
        (path / "character.p2lrt").write_bytes(b"x")
        (path / "profile.json").write_text(json.dumps(about), encoding="utf-8")
    bad, gold = characters.listing()
    assert (bad["name"], gold["name"]) == ("壞的", "金髮") and bad["replace"] == {}
    assert bad["style"] == {"smile": 1.0, "energy": 0.5, "eyes": 1.0, "mouth": 0.0}  # 讀不懂的用預設，其他照舊


def test_quota_message_tells_when_to_try_again():
    def said(**message):
        return "data: " + json.dumps(message)

    error = "You have exceeded your ZeroGPU quota (180s requested vs. 117s left). Try again in 2:30:00. Authenticate with a Hugging Face token"
    with pytest.raises(seethrough.Busy) as busy:
        seethrough._result([said(msg="estimation"), "", said(msg="process_completed", output={"error": error})])
    assert 8900 < busy.value.retry_at - time.time() < 9200 and busy.value.anonymous
    own = "You have exceeded your free ZeroGPU quota (120s requested vs. 80s left). Try again in 1:00:00. Subscribe to Hugging Face PRO"
    with pytest.raises(seethrough.Busy) as busy:
        seethrough._result([said(msg="process_completed", output={"error": own})])
    assert not busy.value.anonymous and "你的 Hugging Face 帳號" in str(busy.value) and "剩 80 秒，切一次要先有 120 秒" in str(busy.value)
    with pytest.raises(RuntimeError, match="再試一次"):
        seethrough._result([said(msg="process_completed", success=False, output={})])
    done = said(msg="process_completed", success=True, output={"data": [{"url": "https://a/b.psd"}, []]})
    assert seethrough._result([said(msg="heartbeat"), done]) == "https://a/b.psd"


@pytest.fixture
def site(monkeypatch):
    """假的切圖網站。answers：路徑開頭 → 怎麼回答；seen 記下收到的路徑和 token。"""
    monkeypatch.setattr(seethrough, "_token", lambda: "fake")
    answers, seen = {}, []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def do_GET(self):
            self.rfile.read(int(self.headers["content-length"] or 0))
            seen.append((self.server.server_port, self.path, self.headers["X-HF-Authorization"]))
            next(answer for start, answer in answers.items() if self.path.startswith(start))(self)

        do_POST = do_GET

        def log_message(self, *a):
            pass

    servers = [ThreadingHTTPServer(("127.0.0.1", 0), Handler) for _ in range(2)]
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    here, other = (f"http://127.0.0.1:{server.server_port}" for server in servers)
    monkeypatch.setattr(seethrough, "HOST", here)
    monkeypatch.setattr(seethrough, "_open", lambda path, *a, _real=seethrough._open, **k: _real(path.removeprefix(here), *a, **k))
    yield answers, seen, other
    for server in servers:
        server.shutdown()
        server.server_close()


def replies(body=b"", code=200, to=""):
    def answer(handler):
        handler.send_response(code)
        if to:
            handler.send_header("Location", to)
        handler.end_headers()
        handler.wfile.write(body)
    return answer


def queue(answers, stream):
    answers.update({"/gradio_api/upload": replies(b'["a.png"]'), "/config": replies(b'{"dependencies": [{"id": 3, "api_name": "inference"}]}'),
                    "/gradio_api/queue/join": replies(b"{}"), "/gradio_api/queue/data": stream})


def finished_at(url):
    return b"data: " + json.dumps({"msg": "process_completed", "output": {"data": [{"url": url}]}}).encode() + b"\n\n"


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_the_token_never_follows_a_redirect_to_another_site(site, code):
    answers, seen, other = site
    answers.update({"/away": replies(code=code, to=f"{other}/taken"), "/near": replies(code=code, to="/file"), "/file": replies(b"8BPS"), "/taken": replies(b"8BPS")})
    with pytest.raises(RuntimeError, match="別的網址"):
        seethrough._open("/away")
    assert [path for _, path, _ in seen] == ["/away"]
    with seethrough._open("/near") as response:  # 同一個網站裡轉到別的位置照舊
        assert response.read() == b"8BPS"
    assert seen[-1][1:] == ("/file", "Bearer fake")


def test_a_queue_that_never_moves_is_given_up(site, monkeypatch, picture):
    answers, seen, _ = site

    def stuck(handler):
        replies()(handler)
        try:
            while True:
                handler.wfile.write(b'data: {"msg": "heartbeat"}\n\n')
                time.sleep(0.02)
        except OSError:
            pass

    queue(answers, stuck)
    monkeypatch.setattr(seethrough, "LIMIT", 0.2)
    monkeypatch.setattr(seethrough, "cut", REAL["cut"])
    project = projects.create(picture)
    projects.draw(project, picture)
    projects.run(project)
    assert only()["step"] == "failed" and "還沒切好" in only()["message"] and "再試一次" in only()["message"]
    joined = [path for _, path, _ in seen].count("/gradio_api/queue/join")
    projects.run(project)
    assert joined == 1 == [path for _, path, _ in seen].count("/gradio_api/queue/join")  # 不會自己再切

    monkeypatch.setattr(seethrough, "LIMIT", 60)
    projects.retry(project)
    threading.Timer(0.3, projects.remove, [project]).start()
    started = time.monotonic()
    projects.run(project)  # 刪掉就不用再等
    assert projects.listing() == [] and time.monotonic() - started < 30


def test_a_picture_that_is_cut_just_in_time_is_kept(site, monkeypatch):
    answers, _, _ = site
    queue(answers, replies(finished_at(seethrough.HOST + "/a.psd")))
    answers["/a.psd"] = replies(b"8BPS cut")
    monkeypatch.setattr(seethrough, "LIMIT", 0)
    assert REAL["cut"](b"png", lambda: None) == b"8BPS cut"


def only_mine(name):
    """別的使用者讀不到。Windows 沒有這種權限位元，靠的是家目錄本身只有自己能讀。"""
    return state.IS_WINDOWS or secret.file(name).stat().st_mode & 0o777 == 0o600


def test_the_token_is_kept_private_and_checked(monkeypatch):
    with pytest.raises(ValueError):
        seethrough.set_token("亂貼的東西")
    seethrough.set_token("hf_" + "a" * 30)
    assert seethrough.has_token() and only_mine("huggingface")
    sent = []
    monkeypatch.setattr(seethrough._site, "open", lambda request, timeout: sent.append(dict(request.header_items())))
    seethrough._open("/config")
    # 只能放在這個欄位：Hugging Face 會在轉給切圖程式之前拿掉它
    assert [name.lower() for name, value in sent[0].items() if "hf_" in value] == ["x-hf-authorization"]
    seethrough.set_token("")
    assert not seethrough.has_token()


DNA = "# 原畫風 — Style DNA v1.1\n\n只定義畫法。\n"


def test_the_drawing_style_is_kept_word_for_word_and_goes_with_every_character(picture, tmp_path):
    first = projects.create(picture, "小/金?")
    assert "畫風也跟這張圖一樣" in only()["prompt"]
    document = tmp_path / "DNA-003.md"
    document.write_text(DNA, encoding="utf-8")
    style.put(str(document))
    style.put(picture)
    assert style.current()["title"] == "原畫風 — Style DNA v1.1" and len(style.current()["pictures"]) == 1
    packed = projects.pack(first)  # 已經開始做的角色也馬上套用
    names = [Path(path).name for path in packed["files"]]
    assert names == ["小-金--角色參考圖.jpg", "DNA-003.md", "畫風示範-1.jpg"] and all(f"「{name}」" in packed["prompt"] for name in names)
    assert open(packed["files"][1], encoding="utf-8").read() == DNA
    document.write_text(DNA + "v1.2", encoding="utf-8")
    style.put(str(document))
    assert style.document().read_text(encoding="utf-8").endswith("v1.2")
    assert (style.folder() / "old" / "DNA-003.md").read_text(encoding="utf-8") == DNA
    style.remove_picture("1.jpg")
    assert style.current()["pictures"] == [] and len(projects.pack(first)["files"]) == 2
    (tmp_path / "壞.md").write_bytes(b"\xff\xfe\x00")
    with pytest.raises(ValueError):
        style.put(str(tmp_path / "壞.md"))


@pytest.fixture
def claude(monkeypatch):
    """假的 Claude 服務：收下請求，照設定回答。官方套件照樣真的送出去。"""
    seen = []
    answer = {"status": 200, "stop_reason": "end_turn", "text": '{"ok": true}', "error": ""}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.headers["authorization"].removeprefix("Bearer "), json.loads(self.rfile.read(int(self.headers["content-length"])))))
            body = {"type": "error", "error": {"type": "invalid_request_error", "message": answer["error"]}} if answer["status"] != 200 else {
                "id": "msg_1", "type": "message", "role": "assistant", "model": "m", "stop_reason": answer["stop_reason"], "stop_sequence": None,
                "content": [{"type": "text", "text": answer["text"]}], "usage": {"input_tokens": 1, "output_tokens": 1}}
            data = json.dumps(body).encode()
            self.send_response(answer["status"])
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    yield seen, answer
    server.shutdown()
    server.server_close()


KEY = "sk-ant-usr01-" + "x" * 40  # 個人金鑰的開頭；不要限定開頭，種類會變


def test_the_api_key_is_tried_before_it_is_kept(claude):
    seen, answer = claude
    for wrong in ("太短", "這是一段不小心貼到的中文說明文字，不是金鑰，應該要擋下來"):
        with pytest.raises(ValueError, match="不像"):
            ask_api.set_key(wrong)
    assert not seen
    answer.update(status=400, error="This API key is not scoped to a workspace, so this request must include the anthropic-workspace-id header")
    with pytest.raises(ask.AskError, match="工作區"):
        ask_api.set_key(KEY)
    answer.update(status=400, error="Your credit balance is too low to access the Anthropic API.")
    with pytest.raises(ask.AskError, match="沒有額度"):
        ask_api.set_key(KEY)
    answer.update(status=401)
    with pytest.raises(ask.AskError, match="不認得"):
        ask_api.set_key(KEY)
    assert not ask_api.has_key()
    answer.update(status=200)
    ask_api.set_key(f" {KEY[:30]}\n{KEY[30:]} ")
    assert ask_api.has_key() and seen[-1][0] == KEY and only_mine("anthropic")
    ask_api.set_key("")
    assert not ask_api.has_key()


def git(*arguments):
    subprocess.run(["git", *map(str, arguments)], check=True, capture_output=True)


def test_characters_are_backed_up_and_come_back(tmp_path, monkeypatch):
    remote = tmp_path / "characters.git"
    git("init", "-q", "--bare", "-b", "main", remote)
    monkeypatch.setattr(vault, "address", lambda: str(remote))
    monkeypatch.setattr(vault, "_require_private", lambda url: None)
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "t")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "t@example.com")
    gold = characters.folder("gold")
    gold.mkdir(parents=True)
    (gold / "character.p2lrt").write_bytes(b"model")
    voice = voices.find("雲哲")
    characters.save("gold", {"name": "金髮", "voice": voice.id})
    document = tmp_path / "DNA-003.md"
    document.write_text(DNA, encoding="utf-8")
    style.put(str(document))
    assert vault.status() == {"pending": ["金髮", "畫風 DNA", "設定"], "missing": [], "newer": [], "apart": [], "time": None}
    assert "金髮、畫風 DNA、設定" in vault.backup()
    assert vault.status()["pending"] == [] and vault.status()["time"] and "沒有新的變更" in vault.backup()

    characters.save("gold", {"style": {"smile": 0.2}})
    assert vault.status()["pending"] == ["金髮"]
    remote.rename(tmp_path / "away")  # 連不上：要說失敗，而且繼續顯示還沒備份
    with pytest.raises(vault.BackupError):
        vault.backup()
    assert vault.status()["pending"] == ["金髮"]
    (tmp_path / "away").rename(remote)
    hook = remote / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    with pytest.raises(vault.BackupError, match="推不上"):  # 連得上但推不進去也一樣
        vault.backup()
    assert vault.status()["pending"] == ["金髮"]
    hook.unlink()
    vault.backup()

    characters.save("gold", {"name": "改過的"})
    assert "都有了" in vault.restore() and characters.listing()[0]["name"] == "改過的"  # 這台有的不會被蓋掉
    for gone in (gold, style.folder(), github.clone()):  # 換了一台電腦
        state.remove_tree(gone)
    assert "金髮、畫風 DNA" in vault.restore()
    back = characters.listing()[0]
    assert (back["name"], back["style"]["smile"], back["voice"]) == ("金髮", 0.2, voice.id) and not (gold / "voice.txt").exists()
    assert style.document().read_text(encoding="utf-8") == DNA and vault.status()["pending"] == []


def test_a_backup_and_a_restore_never_run_together(monkeypatch):
    # 回答「已經開始」的話，App 會把進行中那一次的結果當成這一次的
    monkeypatch.setitem(dashboard._vault_job, "running", True)
    for path in ("/api/modeling/backup", "/api/modeling/restore"):
        code, said = dashboard.act(path, {"settings": True})
        assert code == 409 and "做完再試一次" in said["error"]


def closed(schema):
    """每一層物件都寫明欄位、不准多：少了這個，API 會直接退回。"""
    if schema.get("type") == "object":
        assert schema["additionalProperties"] is False and set(schema["required"]) == set(schema["properties"])
        return all(closed(part) for part in schema["properties"].values())
    return closed(schema["items"]) if "items" in schema else True


def test_questions_go_through_the_api_with_a_strict_format(claude, picture):
    seen, answer = claude
    with pytest.raises(ask.AskError, match="還沒設定"):  # 沒有 key 就停，不會自己改用登入的方案
        REAL["check"](Path(picture))
    assert not seen
    secret.save("anthropic", "ANTHROPIC_API_KEY", KEY)
    REAL["describe"](Path(picture), "小金", "", "不要披風")
    assert REAL["check"](Path(picture)) == {"ok": True}
    REAL["check_second"](Path(picture), Path(picture))
    prompts.tune("冷淡", ["平常", "微笑"])
    for key, body in seen:
        assert key == KEY and body["model"] == ask_api.MODEL and closed(body["output_config"]["format"]["schema"])
    asked = [body["messages"][0]["content"] for number, (_, body) in enumerate(seen) if not number or body != seen[number - 1][1]]  # 電腦很忙時套件會重送一次，同一句只算一次
    assert [part["type"] for part in asked[0]] == ["image", "text"] and "不要披風" in asked[0][1]["text"]
    assert [part["type"] for part in asked[2]] == ["image", "image", "text"]
    for broken in ("不是 JSON", ""):
        answer["text"] = broken
        with pytest.raises(ask.AskError, match="讀不出來"):
            prompts.tune("冷淡", ["平常"])
    answer.update(status=400, error="output_config.format: bad schema")
    with pytest.raises(ask.AskError, match="bad schema"):  # 原因要看得到，不能只說晚點再試
        prompts.tune("冷淡", ["平常"])
    answer.update(status=200, stop_reason="refusal")
    with pytest.raises(ask.AskError, match="refusal"):
        prompts.tune("冷淡", ["平常"])


def test_psd_survives_a_round_trip(tmp_path):
    layer = Image.new("RGBA", (64, 64))
    ImageDraw.Draw(layer).ellipse((10, 20, 40, 50), fill=(200, 30, 60, 255))
    psd.write(tmp_path / "a.psd", [("front hair", layer), ("空的", Image.new("RGBA", (64, 64)))], 64)
    ((name, back),) = psd.read(tmp_path / "a.psd")
    assert name == "front hair" and np.array_equal(np.asarray(back), np.asarray(layer))


@pytest.mark.parametrize("wide, tall, layers", [(psd.SIDE + 1, 8, 1), (8, psd.SIDE + 1, 1), (8000, 8000, 9)])
def test_a_psd_that_would_fill_the_memory_is_refused(tmp_path, wide, tall, layers):
    """檔案只有幾十個位元組，照它寫的大小開圖卻要好幾 GB。"""
    (tmp_path / "a.psd").write_bytes(struct.pack(">4sH6xHIIHH", b"8BPS", 1, 4, tall, wide, 8, 3) + bytes(8) + struct.pack(">IIh", 100, 100, layers))
    with pytest.raises(ValueError, match="太大"):
        psd.read(tmp_path / "a.psd")


def test_a_layer_never_unpacks_into_more_than_it_says():
    assert psd._plane(struct.pack(">H", 2) + zlib.compress(bytes(range(16))), 4, 4).shape == (4, 4)
    with pytest.raises(ValueError):
        psd._plane(struct.pack(">H", 2) + zlib.compress(bytes(1_000_000)), 4, 4)


def test_a_closed_mouth_is_replaced_by_an_open_one():
    lips = Image.new("RGBA", (400, 400))
    ImageDraw.Draw(lips).ellipse((180, 200, 220, 212), fill=(190, 140, 130, 255))
    assert not mouth.is_open(lips)
    opened = mouth.opened(lips)
    assert mouth.is_open(opened) and abs(sum(opened.getbbox()[::2]) / 2 - 200) < 3


def test_a_blush_is_added_on_the_cheeks_only():
    from assistant_speaker_for_c.modeling import repair

    def part(*box):
        layer = Image.new("RGBA", (400, 400))
        ImageDraw.Draw(layer).ellipse(box, fill=(240, 220, 210, 255))
        return layer

    layers = [("face", part(100, 60, 300, 330)), ("eyewhite-r", part(130, 160, 175, 185)), ("eyewhite-l", part(225, 160, 270, 185)), ("mouth", part(185, 270, 215, 282))]
    made = repair.with_blush(layers)
    assert [name for name, _ in made] == ["face", "blush", "eyewhite-r", "eyewhite-l", "mouth"]
    alpha = np.asarray(made[1][1].getchannel("A"))
    level = int(alpha[:, 145].argmax())
    assert alpha[level, 145] > 100 and alpha[level, 255] > 100 and alpha[level, 200] < 30 and alpha[90, 200] == 0 and 185 < level < 270
    assert repair.with_blush(made) == made  # 已經有的不再加
    assert repair.with_blush(layers[:1]) == layers[:1]


def test_pictures_are_made_square_without_a_visible_seam(tmp_path):
    Image.new("RGB", (600, 900), (120, 130, 140)).save(tmp_path / "a.png")
    build.prepare(tmp_path / "a.png", tmp_path / "b.png")
    made = Image.open(tmp_path / "b.png")
    assert made.size == (build.SIZE, build.SIZE) and made.getextrema() == ((120, 120), (130, 130), (140, 140))
