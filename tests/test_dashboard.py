"""儀表板：狀態 API、動作、與擋掉外部網站的安全檢查。"""

import json
import os
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from assistant_arthur import dashboard, features


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def request(url, data=None, headers=None):
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None, headers=headers or {})
    try:
        with urllib.request.urlopen(req) as res:
            return res.status, json.loads(res.read() or b"{}") if "api" in url else res.read()
    except urllib.error.HTTPError as error:
        return error.code, None


POST = {"Content-Type": "application/json", "X-Arthur": "1"}


def test_page_and_state(server):
    assert request(server + "/")[0] == 200
    status, data = request(server + "/api/state")
    assert status == 200 and {f["key"] for f in data["features"]} >= {"langcheck", "global_backup"}


def test_toggle_feature(server):
    status, _ = request(server + "/api/feature", {"key": "step_announce", "on": True}, POST)
    assert status == 200 and features.enabled("step_announce")


def test_child_switch_is_locked_while_parent_is_off(server):
    features.set_enabled("step_announce", True)
    request(server + "/api/feature", {"key": "speak", "on": False}, POST)
    child = lambda: {f["key"]: f for f in request(server + "/api/state")[1]["features"]}["step_announce"]
    assert child()["on"] is False and child()["locked"] == "朗讀" and child()["tab"] == "interaction"
    assert request(server + "/api/feature", {"key": "step_announce", "on": True}, POST)[0] == 409
    request(server + "/api/feature", {"key": "speak", "on": True}, POST)
    assert child()["on"] is True and child()["locked"] == ""  # 原本的設定恢復


def test_what_a_switch_hides_is_not_sent(server, tmp_path):
    folder = tmp_path / "state" / "assistant-arthur" / "handoffs" / "demo-1"
    folder.mkdir(parents=True)
    (folder / "todo.md").write_text("- 一件事\n", encoding="utf-8")
    assert request(server + "/api/state")[1]["todos"]
    request(server + "/api/feature", {"key": "handoff", "on": False}, POST)
    data = request(server + "/api/state")[1]
    assert data["todos"] == [] and next(f for f in data["features"] if f["key"] == "handoff")["skills"] == ["handoff", "work-journal"]


def test_categories_and_reset_time_are_checked(server):
    assert request(server + "/api/skills/categories", {"categories": [{"name": "我的", "subs": []}]}, POST)[0] == 200
    assert request(server + "/api/skills")[1]["editable"] == [{"name": "我的", "subs": []}]
    assert request(server + "/api/skills/categories", {"categories": ["壞的"]}, POST)[0] == 400
    assert request(server + "/api/skills/category", {"skill": "../x", "group": "a", "sub": "b"}, POST)[0] == 400
    assert request(server + "/api/usage/reset", {"weekday": 5, "time": "08:00"}, POST)[0] == 200
    assert request(server + "/api/usage/reset", {"weekday": "x"}, POST)[0] == 400


def test_the_service_never_asks_itself_to_open_the_app(monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")  # 從 Claude 的對話裡手動開服務時會有
    monkeypatch.setattr(dashboard, "_chores_loop", lambda: None)
    monkeypatch.setattr(dashboard.projects, "start", lambda: None)
    monkeypatch.setattr(ThreadingHTTPServer, "serve_forever", ThreadingHTTPServer.server_close)
    dashboard.serve(0)
    assert "CLAUDECODE" not in os.environ


def test_rejects_post_without_header(server):
    status, _ = request(server + "/api/feature", {"key": "langcheck", "on": False}, {"Content-Type": "application/json"})
    assert status == 403 and features.enabled("langcheck")


def test_rejects_foreign_host(server):
    status, _ = request(server + "/api/state", headers={"Host": "evil.example"})
    assert status == 403


def test_a_conversation_can_be_read_aloud_from_here(server):
    assert request(server + "/api/speak/session", {"session": "../x", "on": True}, POST)[0] == 400
    assert request(server + "/api/speak/session", {"session": "s1", "on": True}, POST)[0] == 200
    assert request(server + "/api/state")[1]["speech"]["sessions"] == ["s1"]
    request(server + "/api/speak/session", {"session": "s1", "on": False}, POST)
    assert request(server + "/api/state")[1]["speech"]["sessions"] == []


def test_rate_validation(server):
    assert request(server + "/api/speak/rate", {"rate": "+500%"}, POST)[0] == 400
    assert request(server + "/api/speak/rate", {"rate": "+20%"}, POST)[1]["rate"] == "+20%"


def test_choose_and_preview_voice(server, monkeypatch):
    spoken = []
    monkeypatch.setattr(dashboard.speech, "speak_async", lambda text, preview="": spoken.append((text, preview)) or True)
    speech = lambda: request(server + "/api/state")[1]["speech"]
    listed = speech()["voices"]
    assert speech()["voice"] == "zh-TW-HsiaoYuNeural" and [v["name"] for v in listed[:3]] == ["曉雨", "曉臻", "雲哲"]
    assert listed[0]["group"] == "台灣聲音" and all(v["group"] for v in listed)
    assert request(server + "/api/speak/voice", {"voice": "zh-TW-YunJheNeural"}, POST)[0] == 200
    assert speech()["voice"] == "zh-TW-YunJheNeural"
    assert request(server + "/api/speak/voice", {"voice": "x' onload='"}, POST)[0] == 400

    chen = {"voice": "zh-TW-HsiaoChenNeural"}
    assert request(server + "/api/speak/preview", chen, POST)[0] == 409 and not spoken  # 沒有金鑰要說，不能改念別的聲音
    monkeypatch.setattr(dashboard.voices.azure_tts, "load_config", lambda: {"AZURE_SPEECH_KEY": "k"})
    assert request(server + "/api/speak/preview", chen, POST)[0] == 200
    assert "曉臻" in spoken[0][0] and spoken[0][1] == chen["voice"]
    assert speech()["voice"] == "zh-TW-YunJheNeural"  # 試聽不會換掉選好的聲音


def test_preview_text_can_be_edited(server, monkeypatch):
    spoken = []
    monkeypatch.setattr(dashboard.speech, "speak_async", lambda text, preview="": spoken.append(text) or bool(text.strip("-")))
    monkeypatch.setattr(dashboard.voices.azure_tts, "load_config", lambda: {"AZURE_SPEECH_KEY": "k"})
    preview = lambda **more: request(server + "/api/speak/preview", {"voice": "zh-TW-YunJheNeural", **more}, POST)[0]
    assert preview(text=" 歡迎收看這一集。\n") == 200 and preview() == 200
    assert spoken == ["歡迎收看這一集。"] * 2  # 寫過的會記住
    assert request(server + "/api/state")[1]["speech"]["sample"] == "歡迎收看這一集。"
    assert preview(text="字" * 5001) == 400 and preview(text="---") == 400 and len(spoken) == 3
    assert preview(text="") == 200 and "我是雲哲" in spoken[-1]


def test_adding_a_local_voice_downloads_in_the_background(server, monkeypatch):
    prime, go = dashboard.voices.prime_tts, threading.Event()
    monkeypatch.setattr(dashboard.voices, "_available", lambda: [{"id": v.id, "taiwanese": True} for v in dashboard.voices.VOICES])

    def install():
        go.wait(5)
        raise RuntimeError("network down")

    monkeypatch.setattr(prime, "install", install)
    choices = lambda: request(server + "/api/voices")[1]
    assert [(v["name"], bool(v["download"])) for v in choices()["offered"]] == [("欣然", True), ("安辰", True), ("博文", True)]
    assert request(server + "/api/speak/preview", {"voice": "prime:xinran"}, POST)[0] == 409  # 還沒下載不能試聽
    assert request(server + "/api/speak/voice/add", {"voice": "prime:xinran"}, POST)[1]["installing"]
    assert choices()["job"]["running"] and request(server + "/api/speak/voice/add", {"voice": "prime:bowen"}, POST)[0] == 409
    go.set()
    for _ in range(100):
        if not (job := choices()["job"])["running"]:
            break
        time.sleep(0.02)
    assert "network down" in job["error"] and "欣然" not in [v["name"] for v in choices()["voices"]]


def test_add_and_remove_voices(server, monkeypatch):
    monkeypatch.setattr(dashboard.voices, "LOCAL", ())
    monkeypatch.setattr(dashboard.voices, "_available", lambda: [{"id": v.id, "taiwanese": True} for v in dashboard.voices.VOICES])
    choices = lambda: request(server + "/api/voices")[1]
    zhe = {"voice": "zh-TW-YunJheNeural"}
    assert choices()["offered"] == [] and choices()["note"] == ""
    request(server + "/api/speak/voice", zhe, POST)
    assert request(server + "/api/speak/voice/remove", zhe, POST)[1]["voice"] == "zh-TW-HsiaoYuNeural"
    assert request(server + "/api/speak/voice/remove", zhe, POST)[0] == 400
    assert [v["name"] for v in choices()["offered"]] == ["雲哲"]
    speech = request(server + "/api/state")[1]["speech"]
    assert "雲哲" not in [v["name"] for v in speech["voices"]] and speech["voice"] == "zh-TW-HsiaoYuNeural"
    assert request(server + "/api/speak/voice", zhe, POST)[0] == 400
    assert request(server + "/api/speak/preview", zhe, POST)[0] == 409  # 找得到，只是測試沒有金鑰
    assert request(server + "/api/speak/preview", {"voice": "x' y='"}, POST)[0] == 400
    assert request(server + "/api/speak/voice/add", zhe, POST)[0] == 200 and choices()["offered"] == []


def test_voice_problem_is_shown(server):
    dashboard.state.emit("speak_start", engine="azure", voice="zh-TW-YunJheNeural", text="試聽")
    assert dashboard.speech_state()["heard"] == "微軟神經語音・雲哲" and not dashboard.speech_state()["problem"]
    dashboard.state.emit("speak_error", source="azure", voice="zh-TW-YunJheNeural", error="HTTP Error 429", preview=True)
    assert "雲哲產生失敗，所以沒有念出來" in dashboard.speech_state()["problem"]
    dashboard.state.emit("speak_start", engine="say", text="下一次")
    assert dashboard.speech_state()["heard"] == "系統內建聲音" and not dashboard.speech_state()["problem"]


def test_backup_rejects_bad_names():
    ok, message = dashboard.start_backup("projects", ["..", "../x", ".hidden"])
    assert not ok and "沒有要備份" in message


def test_todo_done(server, tmp_path):
    folder = tmp_path / "state" / "assistant-arthur" / "handoffs" / "demo-1234"
    folder.mkdir(parents=True)
    (folder / "todo.md").write_text("- 第一項\n- 第二項\n", encoding="utf-8")
    assert request(server + "/api/todo/done", {"folder": "demo-1234", "index": 0, "text": "不對的"}, POST)[0] == 409
    assert request(server + "/api/todo/done", {"folder": "demo-1234", "index": 0, "text": "第一項"}, POST)[0] == 200
    assert (folder / "todo.md").read_text(encoding="utf-8") == "- 第二項\n"
    assert request(server + "/api/todo/done", {"folder": "../x", "index": 0, "text": "a"}, POST)[0] == 400


def test_usage_page_data(server, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    status, data = request(server + "/api/usage?period=month")
    assert status == 200 and data["period"] == "month" and data["sessions"] == [] and data["unlisted"] == []
    assert request(server + "/api/usage/add", {"name": "../x"}, POST)[0] == 400


def test_other_sites_cannot_embed_or_trigger(server):
    with urllib.request.urlopen(server + "/") as res:
        assert "frame-ancestors 'none'" in res.headers["Content-Security-Policy"]
    assert request(server + "/api/state", headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert request(server + "/api/state", headers={"Sec-Fetch-Site": "same-origin"})[0] == 200


def test_closed_tab_is_not_an_error(server, monkeypatch):
    """計算到一半關掉分頁：不能記成伺服器錯誤，不然儀表板會紅一整天。"""
    import socket
    import struct
    import time

    waiting, go = threading.Event(), threading.Event()
    real = dashboard.full_state

    def slow():
        waiting.set()
        go.wait(5)
        return real() | {"padding": "x" * 5_000_000}

    monkeypatch.setattr(dashboard, "full_state", slow)
    host, port = server.removeprefix("http://").split(":")
    client = socket.create_connection((host, int(port)))
    client.sendall(f"GET /api/state HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
    assert waiting.wait(5)
    client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh" if dashboard.state.IS_WINDOWS else "ii", 1, 0))
    client.close()
    go.set()
    time.sleep(0.5)
    assert not (dashboard.state.state_dir() / "error.log").exists()


def test_speaking_needs_a_living_process(server):
    import os
    import subprocess
    import sys

    folder = dashboard.state.state_dir()
    dashboard.state.emit("speak_start", text="念到一半")
    (folder / "speaking.pid").write_text(str(os.getpid()), encoding="utf-8")
    assert dashboard.speech_state()["speaking"]
    gone = subprocess.Popen([sys.executable, "-c", ""])
    gone.wait()
    (folder / "speaking.pid").write_text(str(gone.pid), encoding="utf-8")  # 被強制結束，沒留下結束事件
    assert not dashboard.speech_state()["speaking"]


def test_polling_starts_no_processes(server, tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / dashboard.backup.PROJECT_DIR / "demo").mkdir(parents=True)
    monkeypatch.setattr(dashboard.backup, "output_root", lambda: repo)
    monkeypatch.setattr(dashboard, "_projects_cache", {"key": None, "value": []})
    monkeypatch.setattr(dashboard, "_schedule_cache", {"at": 0.0, "value": False})
    started = []
    asked = []
    done = type("Done", (), {"stdout": f"@1700000000\n\n{dashboard.backup.PROJECT_DIR}/demo/CLAUDE.md\n"})()
    monkeypatch.setattr(dashboard.state, "run_hidden", lambda args, **kw: started.append(args) or done)
    monkeypatch.setattr(dashboard.backup, "schedule_installed", lambda: asked.append(1) or True)
    first = dashboard.backup_state()
    assert first["projects"] == [{"name": "demo", "time": 1700000000, "changed": 1700000000}] and first["scheduled"]
    for _ in range(3):
        dashboard.backup_state()
    assert len(started) == 1 and len(asked) == 1
    dashboard.backup._record("沒有變更")  # 備份做完會寫紀錄檔，這時才重算
    dashboard.backup_state()
    assert len(started) == 2


def test_project_time_is_the_last_success(monkeypatch):
    """後來提交了但沒推上去，不能算成剛剛才備份。"""
    monkeypatch.setattr(dashboard, "_project_times", lambda base: [{"name": "demo", "time": 2000}])
    monkeypatch.setattr(dashboard.backup, "project_backup_times", lambda: {"demo": 1000})
    assert dashboard.backup_state()["projects"][0]["time"] == 1000
