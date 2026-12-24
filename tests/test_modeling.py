"""建模流程：每一步接得起來、停在該停的地方、服務重開能接著做。外部的東西（Claude、切圖網站、綁定工具）都用假的。"""

import json
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from assistant_arthur import dashboard, state, voices

import numpy as np
from PIL import Image, ImageDraw

from assistant_arthur.modeling import ask, ask_api, build, characters, finished, mouth, projects, prompts, psd, rig, secret, seethrough, style, vault

REAL = {"describe": prompts.describe, "check": prompts.check, "check_second": prompts.check_second}  # 下面會換成假的

@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(state, "notify", lambda *a: None)
    monkeypatch.setattr(prompts, "describe", lambda *a: {"appearance": "金色長髮", "adjust": "披風放後面", "background": "淺藍色", "name": "小金"})
    monkeypatch.setattr(prompts, "check", lambda image: {"mouth_open": True, "problems": [], "fix": ""})
    monkeypatch.setattr(prompts, "check_second", lambda first, second: {"eyes_closed": True, "mouth_closed": True, "same": True})
    monkeypatch.setattr(seethrough, "cut", lambda image, target: target.write_bytes(b"8BPS"))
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
    monkeypatch.setattr(seethrough, "cut", lambda image, target: done.append(("cut",)) or target.write_bytes(b"8BPS"))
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
    from assistant_arthur.modeling import closed

    monkeypatch.setattr(projects, "_image_step", lambda kind, source, target, *rest: target.write_bytes(b"x") and f"補回脖子、{closed.DIFFERENT}")
    project = projects.create(picture)
    projects.draw(project, picture)
    projects.add_second(project, picture)
    projects.run(project)
    assert projects.second_of(project) == {"prompt": prompts.SECOND, "added": False, "note": closed.DIFFERENT}


def test_a_picture_can_be_replaced_while_it_is_being_repaired(tmp_path, monkeypatch):
    """修圖要好一陣子，這時候換一張第二張圖不能失敗。Windows 上檔案開著就換不掉。"""
    from assistant_arthur.modeling import repair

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
    def busy(image, target):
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

    def busy(image, target):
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
    (REPLY, True),  # Avast 改過的：標頭說分段，內容沒有分段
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


def only_mine(name):
    """別的使用者讀不到。Windows 沒有這種權限位元，靠的是家目錄本身只有自己能讀。"""
    return state.IS_WINDOWS or secret.file(name).stat().st_mode & 0o777 == 0o600


def test_the_token_is_kept_private_and_checked(monkeypatch):
    with pytest.raises(ValueError):
        seethrough.set_token("亂貼的東西")
    seethrough.set_token("hf_" + "a" * 30)
    assert seethrough.has_token() and only_mine("huggingface")
    sent = []
    monkeypatch.setattr(seethrough.urllib.request, "urlopen", lambda request, timeout: sent.append(dict(request.header_items())))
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
    for gone in (gold, style.folder(), vault.folder()):  # 換了一台電腦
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
    assert [part["type"] for part in seen[0][1]["messages"][0]["content"]] == ["image", "text"] and "不要披風" in seen[0][1]["messages"][0]["content"][1]["text"]
    assert [part["type"] for part in seen[2][1]["messages"][0]["content"]] == ["image", "image", "text"]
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


def test_a_closed_mouth_is_replaced_by_an_open_one():
    lips = Image.new("RGBA", (400, 400))
    ImageDraw.Draw(lips).ellipse((180, 200, 220, 212), fill=(190, 140, 130, 255))
    assert not mouth.is_open(lips)
    opened = mouth.opened(lips)
    assert mouth.is_open(opened) and abs(sum(opened.getbbox()[::2]) / 2 - 200) < 3


def test_a_blush_is_added_on_the_cheeks_only():
    from assistant_arthur.modeling import repair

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
