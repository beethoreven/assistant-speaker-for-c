"""建模的流程。使用者只做兩件事：給參考圖、把 ChatGPT 生好的圖放回來；其他由背景執行緒一路做完。

生好的圖有兩張：第一張睜眼、張嘴，一定要有；第二張是同一張閉眼、閉嘴，可以不給。第二張不用切圖，
什麼時候放進來都可以，做好之後才補的話，從修圖那一步重做。用不上時照樣做完，只是眨眼和閉嘴由程式推算。

每個角色一個資料夾（狀態資料夾的 modeling/<代號>/），進度寫在 project.json。儀表板服務重開後會從沒做完的那一步接著做。
只有切圖例外：次數很少，所以一定是使用者放進圖或按了按鈕才切。額度用完、切到一半中斷都停著，不會自己再切。
"""

from __future__ import annotations

import contextlib
import json
import re
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from assistant_speaker_for_c import state
from assistant_speaker_for_c.modeling import characters, finished, pictures, prompts, rig, seethrough, style
from assistant_speaker_for_c.modeling.ask import AskError

# 由背景執行緒做的步驟，照順序
WORKING = ("writing", "checking", "cutting", "repairing", "rigging")
SAY = {"writing": "Claude 正在看圖寫提示詞", "checking": "Claude 正在檢查這張圖", "cutting": "正在切成圖層，大約一兩分鐘",
       "repairing": "正在用原圖修正圖層", "rigging": "正在綁定動作，大約一分鐘"}
KEEP_SECONDS = 30 * 24 * 3600  # 停著沒動多久就刪掉
AGAIN = 5  # 存檔失敗、出了沒想到的錯，隔幾秒再來
LOOK_AGAIN = 60  # 沒事做的時候，隔幾秒再看一次：可能有角色的進度檔剛才剛好讀不到
PUBLIC = ("id", "name", "step", "message", "problems", "fix", "retry_at", "updated")
UNUSED = "沒有用上"  # 第二張圖不能用時，說明都以這幾個字結尾
REDRAW = "請重新畫一張：臉和身體完全正對鏡頭，整張臉都露出來，沒有頭髮、手、面具、口罩或道具擋住；嘴巴自然張開，看得到口腔內部和上排牙齒。其他全部保持不變。"

_lock = threading.RLock()
_wake = threading.Event()
_started = False
_turn = ""  # 背景執行緒每次從頭開始都換一個，使用者按下動作時記在角色上。停在切圖、又跟現在的不一樣，就是上次切到一半中斷的
_unsaved: set[str] = set()  # 做好了但存不進去、正在重試的角色


class Stale(Exception):
    """做到一半，使用者換了圖或刪掉了；結果不要。"""


class Unusable(Exception):
    """切好了，但缺了一定要有的部分。同一張再試也一樣，要換一張圖。"""


def root() -> Path:
    return state.state_dir() / "modeling"


def _path(project: str) -> Path:
    if not re.fullmatch(r"[a-z0-9-]{1,40}", project):
        raise ValueError("找不到這個角色。")
    return root() / project


def _read(project: str) -> dict:
    try:
        with _lock:  # 讀到一半時 Windows 刪不掉它，等切圖的時候又一直在讀
            return json.loads(state.read_text(_path(project) / "project.json"))
    except (FileNotFoundError, ValueError) as error:
        raise ValueError("找不到這個角色。") from error


def _update(project: str, **changes) -> dict:
    with _lock:
        data = _read(project)
        data.update(changes, updated=time.time())
        state.write_atomic(_path(project) / "project.json", json.dumps(data, ensure_ascii=False, indent=1))
    return data


def _all() -> list[dict]:
    found = []
    for path in root().glob("[!.]*/project.json"):  # 「.」開頭的是還原到一半留下的，不算一個角色
        try:
            found.append(json.loads(state.read_text(path)))
        except (OSError, ValueError):  # 別的程式正占著、寫壞了：跳過這一個，不影響其他的
            pass
    return sorted(found, key=lambda data: data["created"], reverse=True)


def listing() -> list[dict]:
    result = []
    for data in _all():
        folder = _path(data["id"])
        picture = next((folder / name for name in ("drawn.png", "reference.jpg") if (folder / name).exists()), None)
        if data["id"] in _unsaved:
            data["message"] = "進度存不進去，可能是磁碟滿了。清出空間後會自己接著做"
        result.append({**{key: data.get(key) for key in PUBLIC}, "picture": str(picture or ""), "prompt": _prompt(data), "custom": bool(data.get("appearance")),
                       "recovered": data["step"] == "waiting" and (data.get("retry_at") or 0) <= time.time(),
                       "insist": data.get("insist", True), "second": _second(data), "finished": data.get("finished") if characters.folder(data["id"]).exists() else None, "expires": None if data["step"] in (*WORKING, "done") else data["updated"] + KEEP_SECONDS})
    return result


def _prompt(data: dict) -> str:
    """每次重新組，換了畫風規格馬上反映出來。"""
    return prompts.build(**{key: data.get(key, "") for key in ("name", "appearance", "adjust", "background", "details", "wish")})


def _second(data: dict) -> dict:
    return {"prompt": prompts.SECOND, "added": bool(data.get("second")), "note": data.get("second_note", "")}


def second_of(character: str) -> dict | None:
    """做好的角色還能不能補第二張圖。別人給的、過程檔案已經不在的不行。"""
    try:
        return _second(_read(character)) if (_path(character) / "cut.psd").exists() else None
    except ValueError:
        return None


# ---- 使用者做的事 ----

def create(picture: str, name: str = "", details: str = "") -> str:
    project = f"{time.strftime('%Y%m%d')}-{uuid.uuid4().hex[:6]}"
    folder = _path(project)
    folder.mkdir(parents=True)
    try:
        style.copy_picture(picture, folder / "reference.jpg", "jpeg")
    except ValueError:
        shutil.rmtree(folder)
        raise
    data = {"id": project, "name": name.strip()[:30], "details": details.strip()[:6000], "step": "writing", "message": SAY["writing"], "problems": [], "fix": "", "retry_at": None, "revision": 1, "mouth": "unknown", "created": time.time()}
    state.write_atomic(folder / "project.json", json.dumps({**data, "updated": time.time()}, ensure_ascii=False, indent=1))
    _wake.set()
    return project


def rewrite(project: str, wish: str = "") -> None:
    """請 Claude 重寫提示詞；wish 是使用者另外的要求。"""
    _next(project, "writing", wish=wish.strip()[:1000])


def pack(project: str) -> dict:
    """要給 ChatGPT 的東西一次準備好：提示詞，和要一起拖進去的檔案（角色參考圖、畫風規格）。"""
    data = _update(project)  # 算是有在動，重新計算保留的時間
    files = style.pack(_path(project) / "給 ChatGPT", data["name"], _path(project) / "reference.jpg")
    return {"prompt": _prompt(data), "files": [str(path) for path in files]}


def draw(project: str, picture: str, anyway: bool = False) -> None:
    """放進 ChatGPT 生好的圖，之後一路自動做完。anyway：檢查說有問題，使用者還是要用這張。"""
    if anyway:
        with _lock:
            data = _read(project)
            if data["step"] != "rejected":  # 同一下按了兩次，第一下已經在做：再切一次會多用一次額度
                return
            if not data.get("insist", True):
                raise ValueError("這張圖切不出需要的部分，要換一張。")
            _next(project, "cutting", problems=[], fix="")
        return
    fresh = _path(project) / "drawn.new.png"
    _read(project)
    style.copy_picture(picture, fresh, "png")
    with _lock:
        state.move(fresh, _path(project) / "drawn.png")
        for name in ("square.png", "cut.psd", "second.png"):  # 第二張是跟著原本那張畫的
            with contextlib.suppress(PermissionError):  # Windows 上正被開著就刪不掉。圖已經換了，一樣要從頭做，切圖之前會再刪一次
                (_path(project) / name).unlink(missing_ok=True)
        _next(project, "checking", problems=[], fix="", mouth="unknown", insist=True, second="", second_note="")


def add_second(project: str, picture: str) -> None:
    """放進第二張圖（閉眼、閉嘴）。已經切好圖的話馬上重做後面的步驟，還沒的話等切好一起用。"""
    folder = _path(project)
    _read(project)
    if not (folder / "drawn.png").exists():
        raise ValueError("要先放第一張（睜眼、張嘴的），再放這一張。")
    style.copy_picture(picture, folder / "second.new.png", "png")
    with _lock:
        state.move(folder / "second.new.png", folder / "second.png")
        fresh = {"second": "new", "second_note": ""}
        if (folder / "cut.psd").exists() and _read(project)["step"] not in ("checking", "cutting", "rejected"):
            _next(project, "repairing", **fresh)
        else:
            _update(project, **fresh)


def use_psd(project: str, source: str) -> None:
    """使用者自己到網站切好的 PSD：次數用完又不想等的時候用。"""
    path = Path(source).expanduser()
    content = path.read_bytes() if path.is_file() else b""
    if not content.startswith(b"8BPS"):
        raise ValueError("這不是 PSD 檔。")
    if not (_path(project) / "drawn.png").exists():
        raise ValueError("要先放進生好的圖。")
    with _lock:
        state.write_atomic(_path(project) / "cut.psd", content)
        _next(project, "repairing")


def retry(project: str) -> None:
    """從做壞的那一步再試一次。做好的從切好的圖重做：修圖的程式更新之後，之前做的角色要重做才會變好，不用再切一次。"""
    with _lock:
        data = _read(project)
        if data["step"] in WORKING:  # 同一下按了兩次，第一下已經在做：再切一次會多用一次額度
            return
        if data["step"] == "done":
            if not (_path(project) / "cut.psd").exists():
                raise ValueError("切好的圖已經不在了，沒辦法重做。")
            return _next(project, "repairing")
        _next(project, data.get("failed_at") or ("cutting" if data["step"] == "waiting" else data["step"]))


def seen(project: str) -> None:
    """使用者看過做完的訊息了，不用再顯示。"""
    _update(project, finished=None)


def remove(project: str) -> None:
    with _lock:
        _read(project)
        (_path(project) / "project.json").unlink()  # 沒有進度檔就不算一個角色。正在用的檔案 Windows 刪不掉，留給 clean
        state.remove_tree(_path(project))


def clean() -> None:
    """停著太久沒動的刪掉。正在做的、做好的不算。"""
    with _lock:
        for item in listing():
            if item["expires"] and item["expires"] < time.time():
                remove(item["id"])
        for folder in root().glob("*"):
            if not (folder / "project.json").exists() and folder.stat().st_mtime < time.time() - 24 * 3600:
                state.remove_tree(folder)


def _next(project: str, step: str, **changes) -> None:
    if step not in WORKING:
        raise ValueError("這一步不能重來。")
    with _lock:
        data = _read(project)
        if data["step"] == "done":
            changes["before"] = finished.before(project, data.get("notes", ""))
        _update(project, step=step, message=SAY[step], retry_at=None, failed_at=None, finished=None, turn=_turn, revision=data["revision"] + 1, **changes)
    _wake.set()


# ---- 背景執行緒 ----

def start() -> None:
    """由儀表板服務啟動，只會有一條。"""
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_work, daemon=True, name="modeling").start()


def _work() -> None:
    """出錯也不能結束：只有這一條，停掉之後每個角色都會卡在「正在…」。"""
    while True:
        try:
            _loop()
        except Exception as error:
            state.log_error("modeling", error)
        time.sleep(AGAIN)


def _loop() -> None:
    global _turn
    _turn = uuid.uuid4().hex
    while True:
        _wake.clear()
        for data in reversed(_all()):  # 先來的先做
            if data["step"] == "cutting" and data.get("turn") != _turn:
                ready = (_path(data["id"]) / "cut.psd").exists()  # 已經切好，只是進度沒存到
                _save(data, _go("repairing") if ready else {
                    "step": "failed", "failed_at": "cutting", "message": "切圖做到一半被中斷了。要再切一次的話，按「再試一次」，會用掉一次額度"})
            if data["step"] in WORKING:
                run(data["id"])
        if not any(data["step"] in WORKING for data in _all()):
            _wake.wait(LOOK_AGAIN)


def run(project: str) -> None:
    """從目前的步驟一路做到完成，或停在需要使用者、需要等的地方。"""
    while True:
        try:
            data = _read(project)
        except ValueError:
            return  # 已經刪掉了
        step = data["step"]
        if step not in WORKING:
            return
        try:
            changes = STEPS[step](data, _path(project))
        except Stale:
            continue
        except seethrough.Busy as busy:
            lost = "切圖網站沒有認出你的 token。" if busy.anonymous and seethrough.has_token() else ""
            changes = {"step": "waiting", "retry_at": busy.retry_at, "message": f"{lost}{busy}"}
        except Unusable as missing:
            changes = {"step": "rejected", "insist": False, "message": f"切圖之後找不到{missing}，這張圖做不出來", "problems": [], "fix": REDRAW}
        except Exception as error:
            state.log_error(f"modeling {project} {step}", error)
            changes = {"step": "failed", "failed_at": step, "message": str(error) or "發生錯誤"}
        _save(data, changes)


def _save(data: dict, changes: dict) -> None:
    try:
        _keep(data, lambda: _update(data["id"], **changes))
    except Stale:
        pass


def _keep(data: dict, save: Callable[[], object]) -> None:
    """存下做好的東西；使用者換了圖或刪掉了就不存（Stale）。

    存不進去（磁碟滿了、檔案正被占著）就隔幾秒再存，直到存進去。不能當成這一步失敗：重切一次圖會多用一次額度。"""
    project = data["id"]
    try:
        while True:
            try:
                with _lock:
                    if not _same(data):
                        raise Stale
                    save()
                    return
            except OSError as error:
                if project not in _unsaved:
                    state.log_error(f"modeling {project} 存檔", error)
                _unsaved.add(project)
            time.sleep(AGAIN)
    finally:
        _unsaved.discard(project)


def _same(data: dict) -> bool:
    """這段時間使用者沒有換圖、沒有刪掉。"""
    try:
        return _read(data["id"])["revision"] == data["revision"]
    except ValueError:
        return False


def _go(step: str, **changes) -> dict:
    return {"step": step, "message": SAY.get(step, ""), **changes}


def _write(data: dict, folder: Path) -> dict:
    try:
        found = prompts.describe(folder / "reference.jpg", data["name"], data.get("details", ""), data.get("wish", ""))
    except AskError as error:  # 固定的提示詞一樣能用
        return {"step": "ready", "message": f"Claude 沒有回答，先用固定的提示詞。（{error}）"}
    return {"step": "ready", "message": "", "name": data["name"] or found["name"][:30], **{key: found[key] for key in ("appearance", "adjust", "background")}}


def _check(data: dict, folder: Path) -> dict:
    try:
        found = prompts.check(folder / "drawn.png")
    except AskError:  # 問不到就直接做，最多是成品不理想
        return _go("cutting")
    mouth = "yes" if found["mouth_open"] else "no"
    problems = [text for text in found["problems"] if text.strip()]
    if problems:
        return {"step": "rejected", "message": "這張圖做出來會有問題", "problems": problems, "fix": found["fix"], "mouth": mouth, "insist": True}
    return _go("cutting", mouth=mouth)


def _cut(data: dict, folder: Path) -> dict:
    def check() -> None:
        try:
            if not _same(data):
                raise Stale  # 不用再等了
        except OSError:  # 剛好讀不到，不能因為這樣就放棄正在切的
            pass

    (folder / "cut.psd").unlink(missing_ok=True)  # 之後看到這個檔，就知道是這一次切好的
    _square(data, folder)
    done = seethrough.cut((folder / "square.png").read_bytes(), check)
    _keep(data, lambda: state.write_atomic(folder / "cut.psd", done))
    return _go("repairing")


def _square(data: dict, folder: Path) -> None:
    """裁成切圖用的正方形。做到一半換了圖，做出來的是舊圖的，不能留著、也不用再送去切。"""
    _image_step("prepare", folder / "drawn.png", folder / "square.png")
    if not _same(data):
        (folder / "square.png").unlink(missing_ok=True)
        raise Stale


def _repair(data: dict, folder: Path) -> dict:
    if not (folder / "square.png").exists():
        _square(data, folder)
    use, said = data.get("second", ""), data.get("second_note", "")
    if use == "new":
        use, said = _look_at_second(folder)
    second = (folder / "second.png", use) if use else ()
    notes = _image_step("repair", folder / "square.png", folder / "cut.psd", folder / "character.psd", data.get("mouth", "unknown"), *second)
    if failed := next((note for note in notes.split("、") if note.endswith(UNUSED)), ""):
        use, said = "", failed
    return _go("rigging", notes=notes, second=use, second_note=said)


def _look_at_second(folder: Path) -> tuple[str, str]:
    """第二張圖有哪些部分真的閉著、可以用，以及要告訴使用者的話。"""
    try:
        found = prompts.check_second(folder / "drawn.png", folder / "second.png")
    except AskError:  # 問不到就直接用，對不起來的話修圖那一步會發現
        return "eyes,mouth", ""
    if not found["same"]:
        return "", f"第二張圖的角色或位置跟第一張差太多，{UNUSED}"
    parts = {"eyes": ("眼睛", found["eyes_closed"]), "mouth": ("嘴巴", found["mouth_closed"])}
    use = ",".join(key for key, (_, shut) in parts.items() if shut)
    opened = "和".join(said for said, shut in parts.values() if not shut)
    return use, f"第二張圖的{opened}沒有閉好，{'這部分' if use else ''}{UNUSED}" if opened else ""


def _rig(data: dict, folder: Path) -> dict:
    names = folder / "character.layers"
    blush = names.exists() and "blush" in names.read_text(encoding="utf-8").splitlines()
    model = rig.build(folder / "character.psd", folder, blush=blush)
    portrait = folder / "portrait.jpg"
    pictures.convert(folder / "square.png", portrait, "jpeg", 600)
    with _lock:
        if not _same(data):
            raise Stale
        characters.add(data["id"], data["name"], model, portrait)
    said = finished.tell(data["id"], data.get("notes", ""), data.get("before"))
    name = next((item["name"] for item in characters.listing() if item["id"] == data["id"]), data["name"])  # 做好之後可能改過名字
    state.notify("語音助教：建模", f"「{name}」{said['title'].split('。')[0]}。")
    return {"step": "done", "message": "做好了", "finished": said, "before": None}


STEPS = {"writing": _write, "checking": _check, "cutting": _cut, "repairing": _repair, "rigging": _rig}


def _image_step(*arguments) -> str:
    done = pictures.process(*arguments)
    if done.returncode == pictures.MISSING:
        raise Unusable(done.stderr.strip())
    if done.returncode != 0:
        raise RuntimeError(done.stderr.strip().splitlines()[-1] if done.stderr.strip() else "影像處理失敗。")
    return done.stdout.strip()
