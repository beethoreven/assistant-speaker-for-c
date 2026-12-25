"""助教阿蛇的本機儀表板：一個只聽 127.0.0.1 的小網頁伺服器，把總開關、備份、朗讀、待辦、今天的交接紀錄集中在一頁。

用法：python -m assistant_arthur.dashboard [--port 47321]
  平常由 launchd（com.assistant-arthur.dashboard）在登入時啟動、掛了自動重啟；網頁版用 /arthur dashboard web 打開

資料全部讀寫既有的狀態檔（features.json、runs.json、voice.json、rate、pause、handoffs/…），跟 /arthur、/speak、handoffctl 看到的是同一份。

安全：
- 只綁 127.0.0.1，外面的電腦連不到。
- 檢查 Host 標頭只能是 127.0.0.1 或 localhost，擋掉 DNS rebinding（惡意網站把自己的網域指到 127.0.0.1）。
- 會改東西的請求一律 POST，必須帶 JSON 與自訂標頭 X-Arthur；別的網站的網頁要送這種請求，瀏覽器會先問伺服器（CORS 預檢），
  我們不回應預檢，所以送不出來。
- /api/ 底下的一律要帶權杖（見 token）：同一台電腦的別的帳號也連得到這個埠。反過來，占著這個埠的也可能是別的帳號，
  所以 App 和指令送出任何東西之前，先用 /hello 確認對方是自己的服務。
- 權杖每次啟動都換。別的帳號占得到這個埠的時候，這個服務一定已經停了；他那時候拿到的，等服務再啟動就沒有用。
- 網頁版另外用一個隨機的埠，也是每次啟動都換（見 web_page）。瀏覽器照「網址加埠」分辨網站，埠固定的話，
  別的帳號占到它的時候留在瀏覽器裡的東西，之後還會在。固定的埠上只有一頁說明，沒有任何內容。
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http import HTTPStatus
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from assistant_arthur import state

LOG_LIMIT = 200_000


def _keep_log() -> None:
    """輸出和沒接住的錯誤都留在狀態資料夾的 dashboard.log，太大就從頭寫。
    Mac 由 launchd 接到這個檔；Windows 用 pythonw 執行，沒有主控台，要自己接，不然啟動失敗時查不出原因。"""
    path = state.state_dir() / "dashboard.log"
    try:
        if _stamp(path)[1] > LOG_LIMIT:
            os.truncate(path, 0)
        if sys.stdout is None:
            sys.stdout = sys.stderr = open(path, "a", encoding="utf-8", buffering=1)
            print(f"== {time.strftime('%Y-%m-%d %H:%M:%S')} dashboard")
    except OSError:  # 記不下來也要照常啟動
        pass


def _stamp(path: Path) -> tuple[int, int, int]:
    """檔案的時間、大小和編號，用來看有沒有變；沒有這個檔就都是 0。換過檔編號就不同：連寫兩次時，時間和大小可能都一樣。"""
    try:
        found = path.stat()
        return found.st_mtime_ns, found.st_size, found.st_ino
    except OSError:
        return 0, 0, 0


if __name__ == "__main__":  # 要在載入其他模組之前：套件不對、檔案被防毒收走時，載入就會失敗
    _keep_log()

from assistant_arthur import backup, category_sync, credential_guard, features, full_restore, github, handoff, skills, speech, token_report, tokenctl, updates, voices
from assistant_arthur.modeling import ask_api, characters, projects, prompts, rig, seethrough, share, style, vault
from assistant_arthur.modeling.ask import AskError

PORT = 47321
LABEL = "com.assistant-arthur.dashboard"
STATIC = Path(__file__).resolve().parent / "dashboard_static"
REPO = Path(__file__).resolve().parent.parent

_backup_lock = threading.Lock()
_backup_job: dict = {"running": False, "what": "", "started": None, "result": "", "finished": None}


# ---- 讀狀態 ----


def _read(path: Path, limit: int | None = None) -> str:
    try:
        text = state.read_text(path)
    except (FileNotFoundError, UnicodeDecodeError):
        return ""
    return text[-limit:] if limit else text


def _log_error(work: str, error: Exception) -> None:
    """記下哪個工作壞了；是檔案的問題就連檔名一起記。"""
    file = getattr(error, "filename", None)
    state.log_error(f"{work}（{file}）" if file else work, error)


_remembered: dict[str, tuple] = {}


def _if_changed(name: str, key, work):
    """key 跟上次一樣就用上次的結果：畫面每幾秒問一次，檔案沒有變就不用重讀。key 要在讀之前取，讀到一半又變了，下一次才會重讀。"""
    seen, value = _remembered.get(name, (None, None))
    if seen != key:
        value = work()
        _remembered[name] = key, value
    return value


def _events(max_lines: int = 200) -> list[dict]:
    lines = _read(state.state_dir() / "events.jsonl", 200_000).splitlines()[-max_lines:]
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def speech_state() -> dict:
    events = _if_changed("events", _stamp(state.state_dir() / "events.jsonl"), _events)
    starts = [e for e in events if e.get("event") == "speak_start"]
    last = starts[-1] if starts else None
    ended = bool(last) and any(e.get("event") == "speak_end" and e.get("time", 0) >= last.get("time", 0) for e in events)
    speaking = bool(last) and not ended and speech.is_speaking()
    text = ""
    if last:
        text = last.get("text") or _read(Path(last.get("text_file", "")))
    failed = [e for e in events if last and e.get("event") == "speak_error" and e.get("time", 0) >= last.get("time", 0)]
    return {
        "speaking": speaking,
        "text": text,
        "engine": last.get("engine") if last else None,
        "heard": "系統內建聲音" if failed else voices.label(last.get("engine"), last.get("voice", "")) if last else "",
        "problem": " ".join(dict.fromkeys(map(_voice_problem, failed))),  # 分段念的，每一段都會記一次
        "voice": voices.saved().id,
        "voices": _voice_rows(voices.menu()),
        "sample": voices.custom_sample(),
        "can_manage": True,  # 網頁檔改了就生效、伺服器要重新啟動才會換新：沒有這個欄位就不顯示「管理聲音」
        "time": last.get("time") if last else None,
        "rate": state.speech_rate(),
        "pause": state.pause_ms(),
        "sessions": state.speaking_sessions(),
    }


def _voice_rows(listed: list) -> list[dict]:
    return [{"id": v.id, "name": v.name, "note": v.note, "group": v.group, "source": voices.SOURCES[v.source].NAME} for v in listed]


_voice_job: dict = {"running": False, "name": "", "error": ""}  # 正在下載的聲音
_voice_job_lock = threading.Lock()


def _install_voice(voice) -> None:
    error = ""
    try:
        voices.add(voice)
    except Exception as problem:  # 背景執行緒的錯誤要回報到畫面，不然會一直顯示下載中或默默沒反應
        state.log_error("dashboard-voice-install", problem)
        error = f"{voice.name}沒有加入：{problem}"
    with _voice_job_lock:
        _voice_job.update(running=False, error=error)


def add_voice(voice) -> tuple[int, dict]:
    """加進選單；要先下載檔案的放到背景做，畫面用 /api/voices 的 job 看進度。"""
    if not voices.download_size(voice):
        voices.add(voice)
        return 200, {"ok": True}
    with _voice_job_lock:
        if _voice_job["running"]:
            return 409, {"error": f"正在下載{_voice_job['name']}，完成後再加。"}
        _voice_job.update(running=True, name=voice.name, error="")
    threading.Thread(target=_install_voice, args=(voice,), daemon=True).start()
    return 200, {"ok": True, "installing": True}


def voice_job() -> dict | None:
    """正在下載，或上一次下載的聲音；從來沒有下載過就是 None。"""
    with _voice_job_lock:
        return dict(_voice_job) if _voice_job["name"] else None


def voice_choices() -> dict:
    """「管理聲音」用：選單上的，和可以加的。會連到微軟，打開那個畫面才讀；下載本機聲音時，畫面會重讀它看進度。"""
    offered, note = voices.offered()
    rows = [{**row, "download": voices.download_size(v)} for row, v in zip(_voice_rows(offered), offered)]
    return {"voices": _voice_rows(voices.menu()), "offered": rows, "note": note, "job": dict(_voice_job)}


def _voice_problem(event: dict) -> str:
    if event.get("note"):
        return event["note"]
    who = voices.label(event.get("source"), event.get("voice", ""))
    then = "所以沒有念出來" if event.get("preview") else "剩下的改用系統內建聲音念"
    return f"{who}產生失敗，{then}。錯誤訊息：{event.get('error', '')}"


_projects_cache: dict = {"key": None, "value": []}


def _project_times(base: Path) -> list[dict]:
    """各專案備份的內容上次變更（提交）的時間。畫面每幾秒輪詢一次，不能每次都開 git：
    每次備份做完都會寫這兩個紀錄檔，檔案變了才重算。"""
    folder = backup.project_dir()
    root = base / folder
    if not root.is_dir():
        return []
    key = (str(base), *(_stamp(state.state_dir() / name) for name in ("backup-last.txt", backup.PROJECT_TIMES)))
    if _projects_cache["key"] == key:
        return _projects_cache["value"]
    log = state.run_hidden(  # 一次讀完所有專案：新的在前，每個專案第一次出現的就是最近一次
        ["git", "-C", str(base), "-c", "core.quotepath=off", "log", "--format=@%ct", "--name-only", "--", folder],
        capture_output=True, text=True,
    ).stdout
    times: dict[str, int] = {}
    at = 0
    for line in log.splitlines():
        if line.startswith("@"):
            at = int(line[1:])
        elif line.startswith(folder + "/"):
            times.setdefault(line[len(folder) + 1:].split("/", 1)[0], at)
    projects = [{"name": p.name, "time": times.get(p.name)} for p in sorted(root.iterdir()) if p.is_dir()]
    _projects_cache.update(key=key, value=projects)
    return projects


_schedule_cache = {"at": 0.0, "value": False}
SCHEDULE_CHECK_SECONDS = 3600


def _scheduled() -> bool:
    """備份排程裝了沒。Windows 上要開一次 PowerShell 才知道，而且幾乎不會變，一小時問一次就好。"""
    if not _schedule_cache["at"] or time.monotonic() - _schedule_cache["at"] > SCHEDULE_CHECK_SECONDS:
        _schedule_cache.update(value=backup.schedule_installed(), at=time.monotonic())
    return _schedule_cache["value"]


def backup_state() -> dict:
    last = _read(state.state_dir() / "backup-last.txt").strip()
    base = backup.output_root()  # 備份在專用的工作區裡做（見 backup.workspace），沒有才是 repo 本身
    skipped_text = _read(base / backup.backup_dir() / "SKIPPED.md")
    skipped = [line[2:] for line in skipped_text.splitlines() if line.startswith("- ")]
    done = backup.project_backup_times()
    # time 是上次備份成功的時間（沒有變更也算），changed 是內容上次變更的時間；沒有紀錄的舊備份才用提交時間
    projects = [
        {"name": p["name"], "time": done.get(p["name"]) or p["time"], "changed": p["time"]}
        for p in _project_times(base)
    ]
    with _backup_lock:
        job = dict(_backup_job)
    return {
        "last": last,
        "ok": bool(last) and "失敗" not in last and "略過" not in last,
        "skipped": skipped,
        "projects": projects,
        "scheduled": features.enabled("global_backup") and _scheduled(),  # 開關關著時，時間到了也不會備份
        "job": job,
    }


def handoff_state() -> dict:
    """待辦和今天的工作。交接紀錄會累積到好幾百份，有檔案變了才重讀。"""
    return _if_changed("handoffs", (time.strftime("%Y-%m-%d"), _handoff_stamps()), lambda: {"todos": todo_state(), "today": today_state()})


def _handoff_stamps() -> list[tuple]:
    """每一份交接紀錄和待辦清單的位置、時間、大小。Windows 列資料夾時就有這些，不用逐個去問，比 _stamp 快很多。"""
    found, root = [], state.state_dir() / "handoffs"
    for folder in os.scandir(root) if root.is_dir() else ():
        try:
            for file in os.scandir(folder) if folder.is_dir() else ():
                if file.name.endswith(".md"):
                    about = file.stat()
                    found.append((file.path, about.st_mtime_ns, about.st_size))
        except OSError:  # 剛好被清掉，或沒有權限看：不能讓整個畫面都讀不到，當成有變就好
            found.append((folder.path, time.time_ns(), 0))
    return found


def todo_state() -> list[dict]:
    root = state.state_dir() / "handoffs"
    groups = []
    for path in sorted(root.glob("*/todo.md")):
        items = [line[2:].strip() for line in _read(path).splitlines() if line.startswith("- ")]
        if items:
            groups.append({"folder": path.parent.name, "project": path.parent.name.rsplit("-", 1)[0], "items": items})
    return groups


def today_state() -> list[dict]:
    day = time.strftime("%Y-%m-%d")
    out = []
    for name, path in handoff.day_records(day):
        if changed := _stamp(path)[0]:  # 剛好被清掉的不列
            out.append({"project": name, "time": changed / 1e9, "summary": _section(_read(path), "我做了什麼")[:280]})
    return out


def _section(text: str, title: str) -> str:
    """交接紀錄裡最後一段「我做了什麼」，給今天的工作當摘要。"""
    parts = re.split(r"(?m)^#*\s*" + re.escape(title) + r"[。:：]?\s*$", text)
    if len(parts) < 2:
        return ""
    body = re.split(r"(?m)^(?:#+ |我沒做什麼|需要你做什麼)", parts[-1])[0]
    return re.sub(r"\s+", " ", body).strip()


def errors_state() -> list[str]:
    lines = _read(state.state_dir() / "error.log", 20_000).splitlines()
    cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400))
    return [line for line in lines if line[:10] >= cutoff][-10:]


def usage_state(period: str) -> dict:
    """「用量」頁：打開才算，不跟著每幾秒的輪詢跑。跟 tokenctl 用同一把鎖，免得同時改快取。"""
    with state.FileLock("token.lock", wait=60):
        book = tokenctl.ledger()
        data = token_report.report(book, period, token_report.now())
        data["unlisted"] = sorted(tokenctl.unlisted())
        tokenctl.save_weeks(book)
        data["weeks"] = token_report.read_weeks(tokenctl.weeks_path())
        data["weekly_on"] = features.enabled("token_weekly")
        data["reset"] = token_report.week_reset(book, token_report.now())
    return data


CHORES_SECONDS = 6 * 3600


def _save_weeks() -> None:
    """沒打開「用量」頁也要存每週總結，不然對話紀錄過期就來不及了。"""
    if features.enabled("token_weekly"):
        with state.FileLock("token.lock", wait=60):
            tokenctl.save_weeks(tokenctl.ledger())


def _chores_loop() -> None:
    while True:
        for name, work in (
            ("dashboard-cleanup", state.cleanup),  # 過期的狀態檔
            ("update-check", updates.check),
            ("category-sync", category_sync.check),
            ("modeling-cleanup", projects.clean),
            ("dashboard-weekly", _save_weeks),
        ):
            try:
                work()
            except Exception as error:  # 這次失敗下次再試：執行緒停掉的話，全部都不會再做，畫面上也看不出來
                _log_error(name, error)
        time.sleep(CHORES_SECONDS)


def features_state() -> list[dict]:
    """每個開關的樣子。規則跟 features.enabled、locked_by 一樣，但是每個檔只讀一次，App 有沒有開著也只問一次。"""
    files = [_stamp(path) for path in (*(state.state_dir() / name for name in ("features.json", "runs.json")), Path.home() / ".claude" / "settings.json")]
    own, runs = _if_changed("features", files, lambda: (
        {f.key: features.switched_on(f.key) for f in features.FEATURES if f.key != "avatar"},
        {f.key: features.last_run(f.key) for f in features.FEATURES},
    ))
    on, rows = {**own, "avatar": features.switched_on("avatar")}, []
    for f in features.FEATURES:  # 上一層都排在前面
        locked = features.BY_KEY[f.parent].name if f.parent and not on[f.parent] else ""
        on[f.key] = on[f.key] and not locked
        rows.append({"key": f.key, "name": f.name, "what": f.what, "where": f.where, "on": on[f.key], "last_run": runs[f.key],
                     "tab": f.tab, "parent": f.parent, "locked": locked, "skills": list(f.skills),
                     # 金鑰檔防護：暫時開放到什麼時候，沒有開放是 0。關掉和開放只有使用者能做，不經過這個服務
                     "open_until": credential_guard.open_until() if f.key == features.GUARD and on[f.key] else 0})
    return rows


def full_state() -> dict:
    switches, codebase = features_state(), state.codebase_dir()
    on = {row["key"] for row in switches if row["on"]}
    return {
        "features": switches,
        "speech": speech_state(),
        "voice_job": voice_job(),
        "backup": backup_state(),
        **(handoff_state() if "handoff" in on else {"todos": [], "today": []}),
        "errors": errors_state(),
        "update": updates.newer(),
        "codebase": {"path": str(codebase), "exists": codebase.is_dir()},
        "now": time.time(),
    }


# ---- 動作 ----


def _run_backup(what: str, names: list[str]) -> None:
    try:
        lines = []
        if what == "global":
            lines.append("全域：" + backup.run())
        for name in names:
            path = backup.project_path(name)
            lines.append(backup.project_backup(path) if path.is_dir() else f"{name}：找不到這個專案資料夾。")
        result = "\n".join(lines)
    except Exception as error:  # 背景執行緒的錯誤要回報到畫面，不然按了沒反應
        state.log_error("dashboard-backup", error)
        result = f"備份時發生錯誤：{error}"
    with _backup_lock:
        _backup_job.update(running=False, result=result, finished=time.time())


def start_backup(what: str, names: list[str]) -> tuple[bool, str]:
    names = [n for n in dict.fromkeys(n.strip() for n in names) if n and not n.startswith(".") and re.fullmatch(r"[A-Za-z0-9._\-]+", n)]
    if what != "global" and not names:
        return False, "沒有要備份的專案名稱。"
    with _backup_lock:
        if _backup_job["running"]:
            return False, "已經有一個備份在跑了。"
        _backup_job.update(running=True, what="全域" if what == "global" else "、".join(names),
                           started=time.time(), result="", finished=None)
    threading.Thread(target=_run_backup, args=(what, names), daemon=True).start()
    return True, "開始備份。"


# ---- 建模 ----

_install_job: dict = {"running": False, "error": ""}
_vault_job: dict = {"running": False, "ok": True, "result": ""}
_vault_lock = threading.Lock()


def modeling_state() -> dict:
    return {
        "supported": rig.supported(), "installed": rig.installed(), "installing": _install_job["running"], "install_error": _install_job["error"],
        "key": ask_api.has_key(), "token": seethrough.has_token(), "page": seethrough.PAGE, "style": style.current(),
        "projects": projects.listing(), "characters": [{**item, "second": projects.second_of(item["id"])} for item in characters.listing()], "backup": {**_vault_job, **vault.status()},
    }


def _install_rig() -> None:
    try:
        rig.install()
        _install_job.update(running=False, error="")
    except Exception as error:  # 背景執行緒的錯誤要回報到畫面，不然按了沒反應
        state.log_error("rig-install", error)
        _install_job.update(running=False, error=str(error) or "安裝失敗")


def _run_vault(work) -> None:
    try:
        _vault_job.update(ok=True, result=work())
    except PermissionError as error:  # Windows：檔案正被別的程式開著（例如防毒在掃描）就換不掉，換到一半的下次會接著換
        state.log_error("character-backup", error)
        _vault_job.update(ok=False, result="有檔案正被別的程式使用，沒有全部做完。等一下再按一次。")
    except Exception as error:  # 背景執行緒的錯誤要回報到畫面，不然按了沒反應
        state.log_error("character-backup", error)
        _vault_job.update(ok=False, result=str(error) or "備份失敗")
    finally:
        _vault_job["running"] = False


def act_modeling(path: str, body: dict) -> tuple[int, dict]:
    def text(key: str) -> str:
        return str(body.get(key) or "")

    try:
        if path == "/api/modeling/new":
            return 200, {"ok": True, "id": projects.create(text("picture"), text("name"), text("details"))}
        if path == "/api/modeling/pack":
            return 200, {"ok": True, **projects.pack(text("id"))}
        if path == "/api/modeling/rewrite":
            projects.rewrite(text("id"), text("wish"))
        elif path == "/api/modeling/draw":
            projects.draw(text("id"), text("picture"), body.get("anyway") is True)
        elif path == "/api/modeling/second":
            projects.add_second(text("id"), text("picture"))
        elif path == "/api/modeling/psd":
            projects.use_psd(text("id"), text("picture"))
        elif path == "/api/modeling/retry":
            projects.retry(text("id"))
        elif path == "/api/modeling/seen":
            projects.seen(text("id"))
        elif path == "/api/modeling/remove":
            projects.remove(text("id"))
        elif path == "/api/modeling/style":
            style.put(text("file"))
        elif path == "/api/modeling/style/remove":
            style.remove_picture(text("name"))
        elif path == "/api/modeling/key":
            ask_api.set_key(text("key"))
        elif path == "/api/modeling/token":
            seethrough.set_token(text("token"))
        elif path in ("/api/modeling/backup", "/api/modeling/restore", "/api/modeling/choose"):
            if _vault_job["running"]:
                return 409, {"error": "上一次的備份或還原還在進行，做完再試一次。"}
            _vault_job.update(running=True, result="")
            key, use, settings = text("id"), text("use"), body.get("settings") is True
            work = {"backup": vault.backup, "restore": lambda: vault.restore(settings_too=settings), "choose": lambda: vault.choose(key, use)}[path.rsplit("/", 1)[1]]
            threading.Thread(target=_run_vault, args=(work,), daemon=True).start()
        elif path == "/api/modeling/install":
            if not _install_job["running"]:
                _install_job.update(running=True, error="")
                threading.Thread(target=_install_rig, daemon=True).start()
        elif path == "/api/characters/save":
            characters.save(text("id"), body)
        elif path == "/api/characters/import":
            return 200, {"ok": True, **share.bring_in(text("file"))}
        elif path == "/api/characters/tune":
            faces = [str(face) for face in body.get("faces") or []][:40]
            found = prompts.tune(text("description")[:1000], faces)
            replace = {item["face"]: item["use"] for item in found["replace"] if item["face"] in faces and item["use"] in faces}
            return 200, {"ok": True, "style": found["style"], "replace": replace, "summary": found["summary"]}
        else:
            return 404, {"error": "沒有這個動作。"}
    except (ValueError, AskError) as error:
        return 400, {"error": str(error)}
    except PermissionError as error:  # Windows：檔案正被別的程式開著（例如防毒在掃描）就換不掉
        _log_error(f"dashboard {path}", error)
        return 409, {"error": "有檔案正被別的程式使用，沒有做完。等一下再試一次。"}
    return 200, {"ok": True}


def act_place(path: str, body: dict) -> tuple[int, dict]:
    """備份位置，和從備份一次拿回全部。"""
    if path == "/api/restore":
        replace, wanted = [str(key) for key in body.get("replace") or []], str(body.get("from") or "")
        with _vault_lock:
            if _vault_job["running"]:
                return 409, {"error": "正在備份或還原，等它做完再按一次。"}
            _vault_job.update(running=True, result="")
        threading.Thread(target=_run_vault, args=(lambda: full_restore.run(body.get("settings") is True, replace, wanted),), daemon=True).start()
        return 200, {"ok": True}
    try:
        if path == "/api/github/login":
            github.login()
        elif path == "/api/github/git":
            github.install_git()
        elif path == "/api/github/connect":
            return 200, {"ok": True, **backup.choose_place()}
        else:
            return 404, {"error": "沒有這個動作。"}
    except github.GitHubError as error:
        return 400, {"error": str(error)}
    return 200, {"ok": True}


def act(path: str, body: dict) -> tuple[int, dict]:
    if path == "/api/restore" or path.startswith("/api/github/"):
        return act_place(path, body)
    if path.startswith(("/api/modeling/", "/api/characters/")):
        return act_modeling(path, body)
    if path == "/api/feature":
        key = body.get("key")
        if key not in features.BY_KEY or not isinstance(body.get("on"), bool):
            return 400, {"error": "沒有這個功能。"}
        if body["on"] and (reason := features.blocked(key)):
            return 409, {"error": reason}
        try:
            features.set_enabled(key, body["on"])
        except ValueError as error:  # 只有使用者能關的，或 Claude Code 的設定檔改不了
            return 409, {"error": str(error)}
        return 200, {"ok": True}
    if path == "/api/codebase":
        folder = Path(str(body.get("path") or ""))
        if not folder.is_absolute() or not folder.is_dir() or folder == Path(folder.anchor):
            return 400, {"error": "要選一個已經存在的資料夾。"}
        state.write_atomic(state.codebase_file(), f"{folder}\n")
        return 200, {"ok": True}
    if path == "/api/web":
        return 200, {"url": web_page()}
    if path == "/api/backup":
        ok, message = start_backup(str(body.get("what", "")), list(body.get("names") or []))
        return (200 if ok else 409), {"ok": ok, "message": message}
    if path == "/api/speak/session":  # 跟在那個對話裡輸入 /speak on、/speak off 一樣
        session = str(body.get("session", ""))
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", session) or not isinstance(body.get("on"), bool):
            return 400, {"error": "沒有這個對話。"}
        state.set_speak_mode(session, "on" if body["on"] else "off")
        return 200, {"ok": True}
    if path == "/api/speak/stop":
        return 200, {"ok": speech.stop()}
    if path == "/api/speak/voice/add":
        voice = next((v for v in voices.offered()[0] if v.id == body.get("voice")), None)
        if not voice:
            return 400, {"error": "沒有這個聲音可以加。"}
        return add_voice(voice)
    if path == "/api/speak/voice/remove":
        voice = voices.find(str(body.get("voice", "")))
        if not voice:
            return 400, {"error": "選單上沒有這個聲音。"}
        try:
            return 200, {"ok": True, "voice": voices.remove(voice).id}
        except ValueError as error:
            return 409, {"error": str(error)}
    if path in ("/api/speak/voice", "/api/speak/preview"):
        name = str(body.get("voice", ""))
        voice = voices.find(name) if path == "/api/speak/voice" else voices.known(name)  # 還沒加入的也能先試聽
        if not voice:
            return 400, {"error": "沒有這個聲音。"}
        if path == "/api/speak/voice":
            voices.set_voice(voice)
            return 200, {"ok": True, "voice": voice.id}
        source = voices.SOURCES[voice.source]
        if not source.load_config():
            return 409, {"error": source.MISSING}
        if isinstance(text := body.get("text"), str):  # 使用者編輯過的試聽內容，念之前先記住；空的就恢復範例
            if len(text) > voices.SAMPLE_LIMIT:
                return 400, {"error": f"試聽內容最多 {voices.SAMPLE_LIMIT} 字，現在是 {len(text)} 字。"}
            voices.set_sample(text)
        if not speech.speak_async(voices.sample(voice), preview=voice.id):
            return 400, {"error": "這段內容沒有可以念的文字。"}
        return 200, {"ok": True}
    if path == "/api/speak/rate":
        rate = state.normalize_rate(str(body.get("rate", "")))
        if not rate:
            return 400, {"error": "語速要在 -50% 到 +100% 之間。"}
        state.set_speech_rate(rate)
        return 200, {"ok": True, "rate": rate}
    if path == "/api/speak/pause":
        pause = state.normalize_pause(str(body.get("pause", "")))
        if pause is None:
            return 400, {"error": "停頓要在 0 到 2000 毫秒之間。"}
        state.set_pause_ms(pause)
        return 200, {"ok": True, "pause": pause}
    if path.startswith("/api/skills/"):
        try:
            if path == "/api/skills/category":
                skills.set_category(str(body.get("skill", "")), str(body.get("group") or ""), str(body.get("sub") or ""))
                category_sync.moved([str(body.get("skill", ""))])
            elif path == "/api/skills/categories":
                category_sync.moved(skills.save_categories(body["categories"], body.get("before")))
            elif path == "/api/skills/choose":
                category_sync.choose(str(body.get("skill", "")), str(body.get("use", "")))
            elif path == "/api/skills/seen":
                category_sync.seen()
            else:
                return 404, {"error": "沒有這個動作。"}
        except (KeyError, TypeError):
            return 400, {"error": "分類的格式不對。"}
        except ValueError as error:
            return 400, {"error": str(error)}
        return 200, {"ok": True}
    if path == "/api/usage/reset":
        try:
            token_report.set_week_reset(int(body.get("weekday", -1)), str(body.get("time", "")), token_report.now())
        except (TypeError, ValueError) as error:
            return 400, {"error": str(error)}
        return 200, {"ok": True}
    if path == "/api/usage/add":
        with state.FileLock("token.lock", wait=60):
            added = tokenctl.add_unlisted(str(body.get("name", "")))
        return (200, {"ok": True, "folder": added}) if added else (400, {"error": "找不到這個資料夾。"})
    if path == "/api/todo/done":
        folder = str(body.get("folder", ""))
        index = body.get("index")
        lists = {todo.parent.name: todo for todo in (state.state_dir() / "handoffs").glob("*/todo.md")}
        if folder not in lists or not isinstance(index, int):  # 只跟列出來的名稱比：拿送來的字組成路徑去看，可能會連到網路上的資料夾
            return 400, {"error": "找不到這個待辦。"}
        if not handoff.finish_todo_at(lists[folder], index, str(body.get("text", ""))):
            return 409, {"error": "待辦清單已經變了，請重新整理。"}
        return 200, {"ok": True}
    return 404, {"error": "沒有這個動作。"}


# ---- 認得自己人 ----

TOKEN_FILE = "service_token"
_token = {"value": "", "written": (0, 0, 0)}
_token_lock = threading.Lock()
# 現在的 App 會自己重新讀權杖；一直看到這句的是不會帶權杖的舊版，重開也沒用
NO_TOKEN = f"背景服務認不出這是誰送的。網頁版：在 Claude Code 輸入 /arthur dashboard web 重新打開。App：一直看到這句的話，到 https://github.com/{updates.REPO}/releases/latest 下載最新版。"


def token() -> str:
    """這個服務的權杖，只有服務自己叫；別的程式用 saved_token()。第一次有人來問才產生，寫進只有本人讀得到的檔案，每次啟動都不同（見檔案開頭）。
    檔案不見了、被換掉就寫回去：App 讀不到，會以為這是別人的服務。寫不進去就這一次不回答，下一次再試：剛登入時防毒可能正占著它。"""
    path = state.state_dir() / TOKEN_FILE
    with _token_lock:
        if not _token["value"] or _token["written"] != _stamp(path):
            value = _token["value"] or secrets.token_urlsafe(32)
            state.write_atomic(path, value)  # 暫存檔一建立就是 0600，換過去也是
            _token.update(value=value, written=_stamp(path))
        return _token["value"]


def saved_token() -> str:
    """服務寫下的權杖，給指令和 hook 用。還沒有就是空的。"""
    return _read(state.state_dir() / TOKEN_FILE).strip()


def proof(challenge: str, key: str) -> str:
    """拿對方送來的亂數和權杖算出結果，不用送出權杖就能證明是自己人。App 的 Service.cs、Service.swift 用同一個算法。"""
    return hmac.new(key.encode(), challenge.encode(), hashlib.sha256).hexdigest()


def stranger(port: int) -> str:
    """送出權杖或任何內容之前，先確認占著這個埠的是自己的服務。是就回傳空的，不是就回傳給人看的原因。"""
    challenge = secrets.token_hex(32)
    request = urllib.request.Request(f"http://127.0.0.1:{port}/hello", headers={"X-Arthur-Challenge": challenge})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10) as reply:
            answer = json.loads(reply.read())["proof"]
    except urllib.error.HTTPError:
        return f"背景服務是舊版，請重新啟動它。重新啟動之後還是這樣，就是 {port} 這個埠被另一個帳號或別的程式用了。"
    except (OSError, HTTPException) as error:
        return f"背景服務沒有回應。（{error}）"
    except (ValueError, KeyError, TypeError):
        answer = ""
    key = saved_token()  # 自己的服務回答之前就會寫好，所以現在才讀；沒有的話，在回答的一定是別人
    if key and hmac.compare_digest(str(answer).encode(), proof(challenge, key).encode()):
        return ""
    return f"{port} 這個埠被這台電腦上另一個帳號的助教阿蛇用了，連不到你自己的背景服務。登出那個帳號，半分鐘內就會接上。"


def ask(path: str, body: dict, port: int) -> dict:
    """指令請背景服務做一件事，回傳它的回答。不是自己的服務、沒有回應、沒做成都拋 RuntimeError，內容是給人看的。"""
    if problem := stranger(port):
        raise RuntimeError(problem)
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "X-Arthur": "1", "X-Arthur-Token": saved_token()})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=30) as reply:
            return json.loads(reply.read())
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"背景服務沒有做這件事（回應 {error.code}）。如果剛更新過，請重新啟動它。") from error
    except (OSError, HTTPException, ValueError) as error:
        raise RuntimeError(f"背景服務沒有回應。（{error}）") from error


# ---- HTTP ----

LONGEST = 100_000  # 送來的內容最多幾個位元組


class Server(ThreadingHTTPServer):
    """每條連線要用掉一個執行緒，而同一台電腦的別的帳號也連得進來：同時最多接 MOST 條，多的直接關掉。"""

    MOST = 64

    def __init__(self, *arguments):
        self._room = threading.BoundedSemaphore(self.MOST)
        super().__init__(*arguments)

    def process_request(self, request, client_address):
        if not self._room.acquire(blocking=False):
            return self.shutdown_request(request)
        try:
            super().process_request(request, client_address)
        except BaseException:  # 執行緒開不起來
            self._room.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._room.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "assistant-arthur"
    timeout = 15  # 秒。送到一半就停住的連線不能一直占著
    files = {"/": ("closed.html", "text/html; charset=utf-8"),  # 不用權杖就拿得到的，裡面不能有任何內容
             "/style.css": ("style.css", "text/css; charset=utf-8"),
             "/favicon.png": ("favicon.png", "image/png"),
             "/favicon.ico": ("favicon.png", "image/png")}

    def log_message(self, *args) -> None:  # 不要每個請求都印出來
        pass

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        return host in ("127.0.0.1", "localhost")

    def _own_page(self) -> bool:
        """瀏覽器會標明請求是哪個網站發的；別的網站讀不到回應，但也不該讓它觸發計算。直接開網址是 none。"""
        return (self.headers.get("Sec-Fetch-Site") or "none") in ("same-origin", "none")

    def _has_token(self) -> bool:
        return hmac.compare_digest((self.headers.get("X-Arthur-Token") or "").encode(), token().encode())

    def _send(self, status: int, body: bytes, ctype: str, **headers: str) -> None:
        # 標頭和內容要一次送出去：會檢查本機連線的防毒，遇到分兩次送的會變慢，偶爾還會在中間斷線
        out, self.wfile = self.wfile, io.BytesIO()
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            head = self.wfile.getvalue()
        finally:
            self.wfile = out
        try:
            self.wfile.write(head + body)
        except ConnectionError:  # 還沒送完分頁就關了，不是伺服器的錯
            self.close_connection = True

    def _json(self, status: int, data: dict) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _file(self, content: bytes, ctype: str, to: str, kind: str, **headers: str) -> None:
        """要存成檔案的內容。給了位置（to）就直接存到那裡，不從網路送回去：有些防毒會檢查本機的 HTTP，大的回應會少最後一段。"""
        if not to:
            return self._send(200, content, ctype, **headers)
        path = Path(to)
        if not path.is_absolute() or path.suffix.lower() != kind:
            return self._json(400, {"error": f"檔名要用 {kind} 結尾。"})
        try:
            state.write_atomic(path, content)
        except OSError as error:
            return self._json(400, {"error": f"存不進這個位置（{error.strerror or error}）。"})
        self._json(200, {"ok": True})

    def do_GET(self) -> None:
        if not self._host_ok():
            return self._json(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/") and not self._own_page():
            return self._json(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
        try:
            if path == "/hello":  # 對方還沒確認這裡是自己的服務，不會先帶權杖來
                return self._json(200, {"proof": proof(self.headers.get("X-Arthur-Challenge") or "", token())})
            if path.startswith("/api/") and not self._has_token():
                return self._json(HTTPStatus.FORBIDDEN, {"error": NO_TOKEN})
            self._get(path)
        except Exception as error:  # 不接的話連線會直接斷掉，畫面只說得出「沒有回應」，也沒有紀錄
            _log_error(f"dashboard {path}", error)
            self._json(500, {"error": str(error) or repr(error)})

    def _get(self, path: str) -> None:
        if path == "/api/skills":  # 每次都重新讀 skill 資料夾，資訊永遠是最新的
            category_sync.start(every=60)  # 打開這頁就看另一台有沒有改；在背景做，這裡不等
            return self._json(200, {"skills": skills.list_skills(), "categories": skills.category_tree(), "editable": skills.editable_categories(), "sync": category_sync.status()})
        if path == "/api/backup/check":  # 打開儀表板時檢查一次，不跟著輪詢跑
            started = time.monotonic()
            root = backup.output_root() / backup.project_dir()
            names = sorted(p.name for p in root.iterdir() if p.is_dir()) if root.is_dir() else []
            found = [backup.project_changes(name) for name in names]
            return self._json(200, {"projects": found, "seconds": round(time.monotonic() - started, 2)})
        if path == "/api/modeling":
            return self._json(200, modeling_state())
        if path == "/api/github":
            return self._json(200, github.status())
        if path == "/api/github/job":
            return self._json(200, github.job())
        if path == "/api/restore":  # 只列出會改到什麼，不寫入
            try:
                return self._json(200, full_restore.preview(parse_qs(self.path.partition("?")[2]).get("from", [""])[0]))
            except (backup.BackupError, OSError, ValueError) as error:
                state.log_error("restore-preview", error)
                return self._json(502, {"error": str(error)})
        if path == "/api/usage":
            period = parse_qs(self.path.partition("?")[2]).get("period", ["week"])[0]
            return self._json(200, usage_state(period))
        if path == "/api/voices":
            return self._json(200, voice_choices())
        if path == "/api/state":
            return self._json(200, full_state())
        if path in self.files:
            name, ctype = self.files[path]
            return self._send(200, (STATIC / name).read_bytes(), ctype)
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        length = self.headers.get("Content-Length") or "0"
        if not re.fullmatch(r"[0-9]{1,9}", length) or int(length) > LONGEST:  # 還不知道是誰送的：負數會變成一直收，收到斷線為止
            self.close_connection = True
            return self._json(400, {"error": "bad request"})
        sent = self.rfile.read(int(length))  # 要擋的也先收完再回答：沒收完就關掉連線，對方常常只看到斷線
        if not self._host_ok() or self.headers.get("X-Arthur") != "1" or "json" not in (self.headers.get("Content-Type") or ""):
            return self._json(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
        if not self._has_token():
            return self._json(HTTPStatus.FORBIDDEN, {"error": NO_TOKEN})
        try:
            body = json.loads(sent or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._json(400, {"error": "bad request"})
        if self.path.split("?", 1)[0] == "/api/skills/package":
            try:
                content, filename, skipped, personal = skills.package([str(n) for n in body.get("names") or []])
            except ValueError as error:
                return self._json(400, {"error": str(error)})
            except Exception as error:
                state.log_error("dashboard-package", error)
                return self._json(500, {"error": str(error)})
            said = [f"有 {len(skipped)} 個檔案沒有放進去"] * bool(skipped) + [f"有 {len(personal)} 個檔案含有信箱、電腦位址這類個人資訊"] * bool(personal)
            if said:  # 通知要開 PowerShell，不能讓下載等它
                threading.Thread(target=state.notify, args=("助教阿蛇：skill 安裝包", "；".join(said) + "。傳給別人之前，先看安裝包裡的「安裝說明.md」。"), daemon=True).start()
            return self._file(content, "application/zip", str(body.get("file") or ""), ".zip", Content_Disposition=f'attachment; filename="{filename}"')
        if self.path.split("?", 1)[0] == "/api/characters/export":
            try:
                content = share.export(str(body.get("id") or ""))
            except ValueError as error:
                return self._json(400, {"error": str(error)})
            except Exception as error:
                _log_error("character-export", error)
                return self._json(500, {"error": str(error)})
            return self._file(content, "application/octet-stream", str(body.get("file") or ""), share.EXTENSION)
        try:
            status, data = act(self.path.split("?", 1)[0], body)
        except Exception as error:
            _log_error(f"dashboard {self.path.split('?', 1)[0]}", error)
            status, data = 500, {"error": str(error)}
        self._json(status, data)


# ---- 網頁版 ----


class Page(Handler):
    """網頁版的埠：內容跟 App 看到的一樣，只多了網頁本身。"""

    files = {**Handler.files, "/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8")}


_page = {"port": 0}
_page_lock = threading.Lock()


def web_page() -> str:
    """網頁版的網址，權杖放在 # 後面。第一次有人要打開才開始聽，埠由系統給，跟著這個服務一起結束；為什麼不能固定，見檔案開頭。"""
    with _page_lock:
        if not _page["port"]:
            server = Server(("127.0.0.1", 0), Page)
            threading.Thread(target=server.serve_forever, daemon=True, name="web-page").start()
            _page["port"] = server.server_address[1]
    return f"http://127.0.0.1:{_page['port']}/#token={token()}"


PORT_RETRY_SECONDS = 30


def _listen(port: int) -> Server:
    """埠被占用（例如另一個帳號的服務）就記一次原因，等它空出來。不能直接結束：
    Mac 的 launchd 會一直重開，把同樣的錯誤一直寫進紀錄檔；Windows 要到下次登入才會再啟動。"""
    noted = False
    while True:
        try:
            return Server(("127.0.0.1", port), Handler)
        except OSError as error:
            if not noted:
                state.log_error(f"dashboard：{port} 這個埠不能用，可能被別的程式占用，空出來就會接著啟動", error)
                print(f"{port} 這個埠不能用，可能被別的程式占用；每 {PORT_RETRY_SECONDS} 秒再試一次。（{error}）", flush=True)
                noted = True
        time.sleep(PORT_RETRY_SECONDS)


def serve(port: int = PORT) -> None:
    os.environ.pop("CLAUDECODE", None)  # 從 Claude 的對話裡手動開的也是背景服務：不拿掉的話，avatar._open 會一直回頭請自己打開 App
    # Windows 的 SO_REUSEADDR 會讓第二個儀表板也綁得上同一個 port 而不報錯（兩個都在跑、請求亂分）
    ThreadingHTTPServer.allow_reuse_address = not state.IS_WINDOWS
    server = _listen(port)
    print(f"儀表板：http://127.0.0.1:{port}/", flush=True)
    threading.Thread(target=_chores_loop, daemon=True).start()
    projects.start()
    server.serve_forever()


# ---- 登入時自動啟動（Mac：launchd；Windows：工作排程器） ----

WINDOWS_TASK = "assistant-arthur\\dashboard"


def windows_args(port: int = PORT) -> list[str]:
    return ["-m", "assistant_arthur.dashboard", "--port", str(port)]


def open_browser(port: int) -> str:
    """用瀏覽器打開網頁版，回傳沒有打開的原因。權杖放在網址的 # 後面，不會送到伺服器；
    也不能直接叫系統打開那個網址，別的帳號看得到程式的參數。所以寫成一個只有本人讀得到的檔案，由它轉過去。"""
    try:
        url = ask("/api/web", {}, port)["url"]
    except RuntimeError as problem:
        return str(problem)
    page = state.state_dir() / "open_dashboard.html"
    state.write_atomic(page, f'''<!DOCTYPE html>
<html lang="zh-Hant-TW"><meta charset="utf-8"><title>助教阿蛇 儀表板</title>
<meta http-equiv="refresh" content="0;url={url}">
''')
    if state.IS_WINDOWS:
        os.startfile(page)
    else:
        subprocess.run(["open", str(page)])
    return ""


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def install_service(port: int = PORT) -> str:
    if state.IS_WINDOWS:
        from assistant_arthur import winsched

        return winsched.install(
            WINDOWS_TASK, windows_args(port), at_logon=True, keep_running=True,
            done="儀表板已設定為登入時自動啟動（工作排程器），現在也已啟動。在 Claude Code 輸入 /arthur dashboard 打開。",
            restart=True,
        )
    python = state.venv_python()
    log = state.state_dir() / "dashboard.log"
    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key>
  <array><string>{python}</string><string>-m</string><string>assistant_arthur.dashboard</string><string>--port</string><string>{port}</string></array>
  <key>WorkingDirectory</key><string>{REPO}</string>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>{log}</string>
  <key>StandardErrorPath</key><string>{log}</string>
</dict>
</plist>
"""
    path = plist_path()
    if problem := state.load_agent(path, plist):
        return f"儀表板服務載入失敗：{problem}"
    return "儀表板已設定為登入時自動啟動。在 Claude Code 輸入 /arthur dashboard 打開。"


def main(argv: list[str]) -> int:
    port = int(argv[argv.index("--port") + 1]) if "--port" in argv else PORT
    if argv and argv[0] == "install-service":
        result = install_service(port)
        print(result)
        return 1 if "失敗" in result else 0
    if argv and argv[0] == "open":
        problem = open_browser(port)
        print(problem or "已在瀏覽器打開儀表板。")
        return 1 if problem else 0
    serve(port)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
