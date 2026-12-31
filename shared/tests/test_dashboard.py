"""背景服務：狀態 API、動作、與擋掉外部網站的安全檢查。"""

import json
import os
import queue
import re
import socket
import socketserver
import subprocess
import sys
import threading
import time
import types
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from assistant_speaker_for_c import consolectl, avatar, dashboard, features, settings_backup, state


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    httpd = dashboard.Server(("127.0.0.1", 0), dashboard.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def request(url, data=None, headers=None):
    headers = {"X-Assistant-Speaker-For-C-Token": dashboard.token(), **(headers or {})}
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None, headers=headers)
    try:
        with urllib.request.urlopen(req) as res:
            return res.status, json.loads(res.read() or b"{}") if "api" in url else res.read()
    except urllib.error.HTTPError as error:
        return error.code, None


POST = {"Content-Type": "application/json", "X-Assistant-Speaker-For-C": "1"}


def test_state(server):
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
    folder = tmp_path / "state" / "assistant-speaker-for-c" / "handoffs" / "demo-1"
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


def test_the_service_never_asks_itself_to_open_the_app(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDECODE", "1")  # 從 Claude 的對話裡手動開服務時會有
    monkeypatch.setattr(dashboard, "_chores_loop", lambda: None)
    monkeypatch.setattr(dashboard.projects, "start", lambda: None)
    monkeypatch.setattr(ThreadingHTTPServer, "serve_forever", ThreadingHTTPServer.server_close)
    dashboard.serve(0)
    assert "CLAUDECODE" not in os.environ


def test_a_busy_port_is_waited_for_and_noted_once(tmp_path, monkeypatch):
    """直接結束的話，Mac 會一直重開、一直寫同樣的錯誤，Windows 要到下次登入才會再啟動。"""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.setattr(dashboard, "PORT_RETRY_SECONDS", 0.05)
    monkeypatch.setattr(dashboard, "_chores_loop", lambda: None)
    monkeypatch.setattr(dashboard.projects, "start", lambda: None)
    ready = threading.Event()
    monkeypatch.setattr(ThreadingHTTPServer, "serve_forever", lambda self: (self.server_close(), ready.set()))
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        service = threading.Thread(target=dashboard.serve, args=(port,), daemon=True)
        service.start()
        time.sleep(0.4)
        assert service.is_alive() and not ready.is_set()
    assert ready.wait(5)
    noted = (dashboard.state.state_dir() / "error.log").read_text(encoding="utf-8").splitlines()
    assert len(noted) == 1 and str(port) in noted[0]


def test_failing_to_start_without_a_console_leaves_a_log(tmp_path):
    """Windows 的服務沒有主控台；載入模組就失敗時，也要查得到原因。"""
    log = tmp_path / "state" / "assistant-speaker-for-c" / "dashboard.log"
    log.parent.mkdir(parents=True)
    log.write_text("以前的\n" * 100_000, encoding="utf-8")
    script = ("import runpy, sys; sys.stdout = sys.stderr = None; sys.modules['assistant_speaker_for_c.backup'] = None;"
              "runpy.run_module('assistant_speaker_for_c.dashboard', run_name='__main__')")
    done = subprocess.run([sys.executable, "-c", script], cwd=dashboard.REPO, env={**os.environ, "XDG_STATE_HOME": str(tmp_path / "state")}, timeout=60)
    said = log.read_text(encoding="utf-8")
    assert done.returncode == 1 and "assistant_speaker_for_c.backup" in said and "以前的" not in said  # 太大了就從頭寫


def test_one_broken_chore_does_not_stop_the_others(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    done = []

    def locked():
        raise PermissionError(13, "Permission denied", "features.json")

    class Rest(Exception):
        pass

    def rest(seconds):
        raise Rest

    monkeypatch.setattr(dashboard.state, "cleanup", lambda: done.append("cleanup"))
    monkeypatch.setattr(dashboard.updates, "check", lambda: done.append("updates"))
    monkeypatch.setattr(dashboard.category_sync, "check", locked)
    monkeypatch.setattr(dashboard.projects, "clean", lambda: done.append("projects"))
    monkeypatch.setattr(dashboard.tokenctl, "ledger", lambda: None)
    monkeypatch.setattr(dashboard.tokenctl, "save_weeks", lambda book: done.append("weeks"))
    monkeypatch.setattr(dashboard, "time", types.SimpleNamespace(sleep=rest))
    features.set_enabled("token_weekly", True)
    with pytest.raises(Rest):
        dashboard._chores_loop()
    assert done == ["cleanup", "updates", "projects", "weeks"]
    noted = (dashboard.state.state_dir() / "error.log").read_text(encoding="utf-8")
    assert "category-sync" in noted and "features.json" in noted  # 哪個工作、哪個檔


def test_a_page_that_breaks_says_why_and_the_others_still_work(server, monkeypatch):
    def broken():
        raise PermissionError(13, "Permission denied", "profile.json")

    monkeypatch.setattr(dashboard, "modeling_state", broken)
    with pytest.raises(urllib.error.HTTPError) as failed:
        urllib.request.urlopen(urllib.request.Request(server + "/api/modeling", headers={"X-Assistant-Speaker-For-C-Token": dashboard.token()}))
    assert failed.value.code == 500 and "profile.json" in json.loads(failed.value.read())["error"]
    noted = (dashboard.state.state_dir() / "error.log").read_text(encoding="utf-8")
    assert "/api/modeling" in noted and "profile.json" in noted
    monkeypatch.setattr(dashboard.share, "export", lambda character: {}["voice"])
    assert request(server + "/api/characters/export", {"id": "red"}, POST)[0] == 500
    assert request(server + "/api/state")[0] == 200


def test_rejects_post_without_header(server):
    status, _ = request(server + "/api/feature", {"key": "langcheck", "on": False}, {"Content-Type": "application/json"})
    assert status == 403 and features.enabled("langcheck")


def test_a_refused_request_is_told_so(server):
    """沒收完送來的內容就關掉連線的話，對方常常只看到斷線，不知道是被擋下來。"""
    with socket.create_connection(("127.0.0.1", int(server.rsplit(":", 1)[1]))) as client:
        client.sendall(b"POST /api/feature HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{")
        client.settimeout(0.3)
        with pytest.raises(TimeoutError):  # 還沒收完，先不回答
            client.recv(100)
        client.settimeout(5)
        client.sendall(b"}")
        assert b" 403 " in client.recv(100)


@pytest.mark.parametrize("skipped, personal, said", [([], [], ""), (["a", "b"], [], "有 2 個檔案沒有放進去"), ([], ["c"], "有 1 個檔案含有信箱")])
def test_a_skill_package_says_what_to_look_at(server, tmp_path, monkeypatch, skipped, personal, said):
    told = queue.Queue()
    monkeypatch.setattr(dashboard.skills, "package", lambda names: (b"zip", skipped, personal))
    monkeypatch.setattr(state, "notify", lambda title, message: told.put(message))
    status, _ = request(server + "/api/skills/package", {"names": ["mine"], "file": str(tmp_path / "skills.zip")}, POST)
    assert status == 200 and (tmp_path / "skills.zip").read_bytes() == b"zip"
    if said:
        assert told.get(timeout=5).startswith(said)
    assert told.empty()


def test_the_computer_to_restore_from_is_passed_on(server, monkeypatch):
    asked = queue.Queue()
    monkeypatch.setattr(dashboard.full_restore, "preview", lambda wanted: {"from": wanted})
    monkeypatch.setattr(dashboard.full_restore, "run", lambda *arguments: asked.put(arguments) or "好了")
    assert request(server + "/api/restore?from=a1")[1] == {"from": "a1"} and request(server + "/api/restore")[1] == {"from": ""}
    assert request(server + "/api/restore", {"settings": True, "replace": ["claude-md"], "from": "a1"}, POST)[0] == 200
    assert asked.get(timeout=5) == (True, ["claude-md"], "a1")


def test_the_service_waits_for_the_old_one_to_end(tmp_path, monkeypatch):
    """launchd 的舊服務還沒真的結束時，載入新的會失敗，等一下就好。"""
    ran, waited, fails = [], [], [2]

    def launchctl(args, **kw):
        ran.append(args[1])
        fails[0] -= args[1] == "bootstrap"
        return subprocess.CompletedProcess(args, int(args[1] == "bootstrap" and fails[0] >= 0), "", "Bootstrap failed: 5: Input/output error")

    monkeypatch.setattr(state.os, "getuid", lambda: 501, raising=False)
    monkeypatch.setattr(state.subprocess, "run", launchctl)
    monkeypatch.setattr(state.time, "sleep", waited.append)
    assert state.load_agent(tmp_path / "LaunchAgents" / "a.plist", "新的設定") == ""
    assert ran == ["bootout", "bootstrap", "bootstrap", "bootstrap"] and sum(waited) < 2
    assert (tmp_path / "LaunchAgents" / "a.plist").read_text(encoding="utf-8") == "新的設定"
    fails[0] = 99
    assert "Input/output error" in state.load_agent(tmp_path / "LaunchAgents" / "a.plist", "新的設定")


def test_rejects_foreign_host(server):
    status, _ = request(server + "/api/state", headers={"Host": "evil.example"})
    assert status == 403


GETS = ("state", "skills", "backup/check", "modeling", "github", "github/job", "restore", "usage", "voices", "none")
POSTS = ("feature", "backup", "skills/package", "characters/export", "modeling/key", "github/login", "restore", "none")


@pytest.mark.parametrize("given", ["", "wrong", "權杖".encode().decode("latin-1")])
def test_nothing_is_answered_or_done_without_the_token(server, monkeypatch, given):
    """同一台電腦的別的帳號也連得到這個埠。"""
    did = lambda *args, **more: pytest.fail("不該做")
    monkeypatch.setattr(dashboard.Handler, "_get", did)
    monkeypatch.setattr(dashboard, "act", did)
    ways = [{"X-Assistant-Speaker-For-C-Token": given}] + ([{}] if not given else [])
    for headers in ways:
        for method, paths, body, more in (("GET", GETS, None, {}), ("POST", POSTS, b"{}", POST)):
            for path in paths:
                with pytest.raises(urllib.error.HTTPError) as refused:
                    urllib.request.urlopen(urllib.request.Request(f"{server}/api/{path}", data=body, headers={**more, **headers}, method=method))
                said = json.loads(refused.value.read())["error"]
                assert refused.value.code == 403 and "認不出" in said, path
                assert "releases/latest" in said, path  # 不會帶權杖的舊版 App，重開幾次都一樣，要更新


def test_every_start_has_its_own_token_and_only_the_user_can_read_it(server):
    first = dashboard.token()
    path = dashboard.state.state_dir() / dashboard.TOKEN_FILE
    assert len(first) >= 40 and path.read_text(encoding="utf-8") == first
    assert dashboard.state.IS_WINDOWS or path.stat().st_mode & 0o777 == 0o600
    for change in (path.unlink, lambda: path.write_text("別的", encoding="utf-8")):  # 不見了、被換掉都要寫回去，不然 App 會以為這是別人的服務
        change()
        assert dashboard.token() == first and path.read_text(encoding="utf-8") == first
    dashboard._token.update(value="", written=(0, 0, 0))  # 重新啟動
    second = dashboard.token()
    assert second != first and path.read_text(encoding="utf-8") == second
    assert request(server + "/api/state", headers={"X-Assistant-Speaker-For-C-Token": first})[0] == 403  # 舊的拿到了也沒有用
    assert request(server + "/api/state")[0] == 200


def test_the_service_starts_even_when_the_token_cannot_be_read_yet(tmp_path, monkeypatch):
    """剛登入時，防毒可能正占著這個檔案。Windows 的服務自己結束的話，要到下次登入才會再啟動。"""
    def busy():
        raise PermissionError(13, "Permission denied", dashboard.TOKEN_FILE)

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.setattr(dashboard, "token", busy)
    monkeypatch.setattr(dashboard, "_chores_loop", lambda: None)
    monkeypatch.setattr(dashboard.projects, "start", lambda: None)
    started = []
    monkeypatch.setattr(ThreadingHTTPServer, "serve_forever", lambda self: (self.server_close(), started.append(1)))
    dashboard.serve(0)
    assert started


def test_the_token_is_never_logged_shown_or_backed_up(server, tmp_path, capfd):
    mine = dashboard.token()
    request(server + "/api/feature", {"key": "none", "on": True}, POST)
    request(server + "/api/characters/export", {"id": "red", "file": str(tmp_path / "none" / "a.asfcm")}, POST)
    said = json.dumps(request(server + "/api/state")[1]) + "".join(capfd.readouterr()) + json.dumps(settings_backup.settings())
    said += "".join(p.read_text(encoding="utf-8") for p in dashboard.state.state_dir().rglob("*.log"))
    features.set_enabled("records_backup", True)
    (dashboard.state.state_dir() / "open_dashboard.html").write_text(mine, encoding="utf-8")
    (tmp_path / "records").mkdir()
    settings_backup.save_records(tmp_path / "records")
    said += "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "records").rglob("*") if p.is_file())
    assert mine not in said


def test_both_apps_work_out_the_same_proof():
    """App 的 windows/tests/ServiceTests.cs 用同一組答案。"""
    assert dashboard.proof("123", "abc") == "6baa52ced5397ad26ab035a27718a076fbb7855b66b71858867254de7ee73766"


def test_both_apps_look_for_the_token_in_the_same_place():
    for file in ("mac/ui/Service.swift", "windows/app/ui/Service.cs"):
        assert f'"{dashboard.TOKEN_FILE}"' in (dashboard.REPO.parent / file).read_text(encoding="utf-8"), file


def test_the_service_proves_itself_without_giving_the_token_away(server):
    with urllib.request.urlopen(urllib.request.Request(server + "/hello", headers={"X-Assistant-Speaker-For-C-Challenge": "123"})) as reply:
        said = reply.read().decode()
    assert (dashboard.state.state_dir() / dashboard.TOKEN_FILE).exists()  # App 收到回答之後才去讀，沒有就當成別人的服務
    assert dashboard.stranger(int(server.rsplit(":", 1)[1])) == ""
    assert json.loads(said) == {"proof": dashboard.proof("123", dashboard.token())} and dashboard.token() not in said


def _other_service(answer):
    """占著埠的不是自己的服務；記下收到的每一個要求。"""
    seen = []

    class Other(dashboard.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, dict(self.headers)))
            self.send_response(answer[0])
            self.end_headers()
            self.wfile.write(answer[1])

        def do_POST(self):
            seen.append((self.path, dict(self.headers)))

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Other)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, seen


@pytest.mark.parametrize("answer, why", [((200, b'{"proof": "00"}'), "另一個帳號"), ((200, b"<html>"), "另一個帳號"), ((200, b"[]"), "另一個帳號"), ((404, b'{"error": "not found"}'), "舊版")])
def test_nothing_is_sent_to_someone_elses_service(tmp_path, monkeypatch, answer, why):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    httpd, seen = _other_service(answer)
    port = httpd.server_address[1]
    monkeypatch.setattr(dashboard, "PORT", port)
    try:
        assert why in dashboard.stranger(port)
        with pytest.raises(RuntimeError, match=why):
            dashboard.ask("/api/speak/stop", {}, port)
        assert avatar._ask_service_to_open() is False
        assert {path for path, _ in seen} == {"/hello"} and dashboard.token() not in str(seen)
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert "沒有回應" in dashboard.stranger(port)


def test_there_is_no_web_page_and_browsers_get_nothing(server):
    """瀏覽器一定會標明請求是哪個網站發的，App 和指令不會。帶著對的權杖也一樣不理。"""
    for path in ("/", "/index.html", "/app.js", "/style.css", "/favicon.ico"):
        assert request(server + path)[0] == 404, path
    assert request(server + "/api/web", {}, POST)[0] == 404
    for site in ("none", "same-origin", "same-site", "cross-site"):
        for path in ("/", "/hello", "/api/state"):
            with pytest.raises(urllib.error.HTTPError) as refused:
                urllib.request.urlopen(urllib.request.Request(server + path, headers={"Sec-Fetch-Site": site, "X-Assistant-Speaker-For-C-Token": dashboard.token()}))
            assert refused.value.code == 403 and "App" in json.loads(refused.value.read())["error"], (site, path)
            assert "frame-ancestors 'none'" in refused.value.headers["Content-Security-Policy"]
        assert request(server + "/api/speak/stop", {}, {**POST, "Sec-Fetch-Site": site})[0] == 403


def test_the_dashboard_command_opens_the_app_or_says_why(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(avatar, "app_path", lambda: tmp_path / "沒有裝")
    monkeypatch.setattr(avatar, "running", lambda: False)
    assert consolectl.main(["dashboard"]) == 1 and "releases/latest" in capsys.readouterr().out
    monkeypatch.setattr(avatar, "app_path", lambda: tmp_path)
    monkeypatch.setattr(avatar, "apply", lambda on: "桌面人物打開失敗：App 沒有回應。")
    assert consolectl.main(["dashboard"]) == 1 and "打開失敗" in capsys.readouterr().out
    asked, answers = [], [None, {"ok": True}]
    monkeypatch.setattr(avatar, "running", lambda: True)
    monkeypatch.setattr(avatar, "_ask", lambda command, wait: asked.append(command) or answers.pop(0))
    assert consolectl.main(["dashboard"]) == 1 and "沒有回應" in capsys.readouterr().out
    assert consolectl.main(["dashboard"]) == 0 and "已打開控制台" in capsys.readouterr().out
    assert asked == [{"cmd": "open", "window": "dashboard"}] * 2


def test_an_unknown_argument_does_not_start_the_service(monkeypatch, capsys):
    started = []
    monkeypatch.setattr(dashboard, "serve", started.append)
    assert dashboard.main(["open"]) == 1 and "用法" in capsys.readouterr().out and not started
    assert dashboard.main(["--port", "5"]) == 0 and dashboard.main([]) == 0 and started == [5, dashboard.PORT]


def _raw(server, sent, wait=10):
    """照原樣送出去，收到對方關掉連線為止。"""
    with socket.create_connection(("127.0.0.1", int(server.rsplit(":", 1)[1])), timeout=wait) as line:
        line.sendall(sent)
        said = b""
        while part := line.recv(4096):
            said += part
        return said


@pytest.mark.parametrize("length", ["-1", "+5", "1_0", "5 5", "0x5", "abc", "100001", "9" * 30])
def test_an_unreasonable_length_is_refused_without_waiting_for_the_content(server, length):
    """還不知道是誰送的，不能照他說的一直收。"""
    head = f"POST /api/feature HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nX-Assistant-Speaker-For-C: 1\r\nContent-Length: {length}\r\n\r\n"
    assert _raw(server, head.encode()).split(b" ")[1] == b"400"


def test_a_line_that_stops_halfway_is_closed(server, monkeypatch):
    monkeypatch.setattr(dashboard.Handler, "timeout", 0.3)
    for sent in (b"GET /", b"POST /api/feature HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 50\r\n\r\n{"):
        _raw(server, sent)  # 沒關掉的話，這裡會等到逾時


def test_only_so_many_lines_are_answered_at_once(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(dashboard.Server, "MOST", 2)
    httpd = dashboard.Server(("127.0.0.1", 0), dashboard.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        held = [socket.create_connection(httpd.server_address, timeout=10) for _ in range(3)]
        assert held[2].recv(1) == b""  # 滿了，多的馬上關掉
        for line in held:
            line.close()
        for _ in range(100):  # 空出來就接得到
            try:
                assert request(f"http://127.0.0.1:{httpd.server_address[1]}/hello")[0] == 200
                break
            except OSError:
                time.sleep(0.05)
        else:
            pytest.fail("放開之後還是連不上")
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_a_file_in_use_is_explained(server, monkeypatch):
    def busy(*args):
        raise PermissionError(13, "The process cannot access the file", "profile.json")

    monkeypatch.setattr(dashboard.characters, "save", busy)
    status, said = dashboard.act("/api/characters/save", {"id": "red"})
    assert status == 409 and "正被別的程式使用" in said["error"] and "profile.json" not in said["error"]
    assert "profile.json" in (dashboard.state.state_dir() / "error.log").read_text(encoding="utf-8")


def test_a_conversation_can_be_read_aloud_from_here(server):
    assert request(server + "/api/speak/session", {"session": "../x", "on": True}, POST)[0] == 400
    assert request(server + "/api/speak/session", {"session": "s1", "on": True}, POST)[0] == 200
    assert request(server + "/api/state")[1]["speech"]["sessions"] == ["s1"]
    request(server + "/api/speak/session", {"session": "s1", "on": False}, POST)
    assert request(server + "/api/state")[1]["speech"]["sessions"] == []


def test_turning_a_conversation_off_also_stops_what_it_is_saying(server, monkeypatch):
    stopped = []
    monkeypatch.setattr(dashboard.speech, "stop", lambda: stopped.append(True) or True)
    dashboard.state.emit("speak_start", session_id="s1", text="一")
    request(server + "/api/speak/session", {"session": "s2", "on": False}, POST)
    assert not stopped  # 念的是別的對話
    request(server + "/api/speak/session", {"session": "s1", "on": False}, POST)
    assert stopped and dashboard.state.speak_mode("s1") == "silent"


def test_rate_validation(server):
    assert request(server + "/api/speak/rate", {"rate": "+500%"}, POST)[0] == 400
    assert request(server + "/api/speak/rate", {"rate": "+20%"}, POST)[1]["rate"] == "+20%"


def test_an_answer_is_sent_in_one_piece(server, monkeypatch):
    """標頭和內容分兩次送的話，會檢查本機連線的防毒會讓它變慢、偶爾斷線。"""
    sent, write = [], socketserver._SocketWriter.write
    monkeypatch.setattr(socketserver._SocketWriter, "write", lambda self, data: sent.append(bytes(data)) or write(self, data))
    for path in ("/", "/api/state", "/api/nothing"):
        sent.clear()
        request(server + path)
        assert len(sent) == 1 and sent[0].startswith(b"HTTP/1.0 "), path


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


def test_the_state_tells_how_a_download_went(server, monkeypatch):
    """不是在「管理聲音」的畫面，也要知道下載好了沒、為什麼失敗。"""
    monkeypatch.setattr(dashboard, "_voice_job", {"running": False, "name": "", "error": ""})
    monkeypatch.setattr(dashboard.voices, "_available", lambda: [])
    go = threading.Semaphore(0)

    def install():
        go.acquire(timeout=5)
        raise RuntimeError("network down")

    monkeypatch.setattr(dashboard.voices.prime_tts, "install", install)
    job = lambda: request(server + "/api/state")[1]["voice_job"]
    assert job() is None  # 從來沒有下載過
    for _ in range(2):  # 失敗後再試一次：上一次的錯誤要清掉
        assert request(server + "/api/speak/voice/add", {"voice": "prime:xinran"}, POST)[0] == 200
        assert job() == {"running": True, "name": "欣然", "error": ""}
        go.release()
        for _ in range(100):
            if not (after := job())["running"]:
                break
            time.sleep(0.02)
        assert after["name"] == "欣然" and "network down" in after["error"] and set(after) == {"running", "name", "error"}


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
    folder = tmp_path / "state" / "assistant-speaker-for-c" / "handoffs" / "demo-1234"
    folder.mkdir(parents=True)
    (folder / "todo.md").write_text("- 第一項\n- 第二項\n", encoding="utf-8")
    assert request(server + "/api/todo/done", {"folder": "demo-1234", "index": 0, "text": "不對的"}, POST)[0] == 409
    assert request(server + "/api/todo/done", {"folder": "demo-1234", "index": 0, "text": "第一項"}, POST)[0] == 200
    assert (folder / "todo.md").read_text(encoding="utf-8") == "- 第二項\n"
    assert request(server + "/api/todo/done", {"folder": "../x", "index": 0, "text": "a"}, POST)[0] == 400


def test_todo_done_only_takes_a_folder_on_the_list(server, tmp_path, monkeypatch):
    """完整路徑（Windows 上也可能是網路上的）連看都不能去看。"""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "todo.md").write_text("# 標題\n- 第一項\n- 第二項\n", encoding="utf-8")
    looked, exists = [], Path.exists
    monkeypatch.setattr(Path, "exists", lambda self, **more: looked.append(self) or exists(self, **more))
    assert request(server + "/api/todo/done", {"folder": str(outside), "index": 0, "text": "第一項"}, POST)[0] == 400
    assert outside / "todo.md" not in looked
    assert (outside / "todo.md").read_text(encoding="utf-8") == "# 標題\n- 第一項\n- 第二項\n"


def test_usage_page_data(server, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    status, data = request(server + "/api/usage?period=month")
    assert status == 200 and data["period"] == "month" and data["sessions"] == [] and data["unlisted"] == []
    assert request(server + "/api/usage/add", {"name": "../x"}, POST)[0] == 400


def test_closed_tab_is_not_an_error(server, monkeypatch):
    """計算到一半關掉 App：不能記成伺服器錯誤，不然控制台會紅一整天。"""
    import struct

    waiting, go = threading.Event(), threading.Event()
    real = dashboard.full_state

    def slow():
        waiting.set()
        go.wait(5)
        return real() | {"padding": "x" * 5_000_000}

    monkeypatch.setattr(dashboard, "full_state", slow)
    host, port = server.removeprefix("http://").split(":")
    client = socket.create_connection((host, int(port)))
    client.sendall(f"GET /api/state HTTP/1.1\r\nHost: {host}\r\nX-Assistant-Speaker-For-C-Token: {dashboard.token()}\r\n\r\n".encode())
    assert waiting.wait(5)
    client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh" if dashboard.state.IS_WINDOWS else "ii", 1, 0))
    client.close()
    go.set()
    time.sleep(0.5)
    assert not (dashboard.state.state_dir() / "error.log").exists()


def test_speaking_needs_a_living_process(server):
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
    (repo / dashboard.backup.project_dir() / "demo").mkdir(parents=True)
    monkeypatch.setattr(dashboard.backup, "output_root", lambda: repo)
    monkeypatch.setattr(dashboard, "_projects_cache", {"key": None, "value": []})
    monkeypatch.setattr(dashboard, "_schedule_cache", {"at": 0.0, "value": False})
    started = []
    asked = []
    done = type("Done", (), {"stdout": f"@1700000000\n\n{dashboard.backup.project_dir()}/demo/CLAUDE.md\n"})()
    monkeypatch.setattr(dashboard.state, "run_hidden", lambda args, **kw: started.append(args) or done)
    monkeypatch.setattr(dashboard.backup, "schedule_installed", lambda: asked.append(1) or True)
    for key in ("backup", "global_backup"):
        features.set_enabled(key, True)
    first = dashboard.backup_state()
    assert first["projects"] == [{"name": "demo", "time": 1700000000, "changed": 1700000000}] and first["scheduled"]
    for _ in range(3):
        dashboard.backup_state()
    assert len(started) == 1 and len(asked) == 1
    dashboard.backup._record("沒有變更")  # 備份做完會寫紀錄檔，這時才重算
    dashboard.backup_state()
    assert len(started) == 2
    features.set_enabled("global_backup", False)  # 排程還在，但是時間到了也不會備份
    assert not dashboard.backup_state()["scheduled"]
    features.set_enabled("global_backup", True)
    assert dashboard.backup_state()["scheduled"] and len(asked) == 1


def test_both_apps_say_the_same_about_the_daily_backup():
    for file in ("mac/ui/Dashboard.swift", "windows/app/ui/Dashboard.cs"):
        text = (dashboard.REPO.parent / file).read_text(encoding="utf-8")
        for said in ("每天的自動備份沒有打開，要用的話到上面的「功能開關」打開「全域備份」。", "每天中午 12:00 自動備份，有變更才推上 GitHub。", "還沒設定每天的自動備份。"):
            assert said in text, file


def _record(folder, name, did):
    dashboard.state.write_atomic(folder / name, f"# 交接紀錄：demo\n\n## 我做了什麼\n\n{did}\n")


def test_polling_rereads_only_what_changed_and_shows_it_at_once(server, monkeypatch):
    folder = dashboard.state.state_dir() / "handoffs" / "demo-12345678"
    folder.mkdir(parents=True)
    today = time.strftime("%Y-%m-%d")
    _record(folder, f"{today}_s1.md", "第一件")
    (folder / "todo.md").write_text("- 甲\n", encoding="utf-8")
    dashboard.state.emit("speak_start", text="第一句")
    features.mark_run("speak")
    read, real, asked = [], dashboard.state.read_text, []
    monkeypatch.setattr(dashboard.state, "read_text", lambda path, **more: read.append(path.name) or real(path, **more))
    monkeypatch.setattr(avatar, "running", lambda: bool(asked.append(1)))

    def poll():
        read.clear()
        asked.clear()
        return dashboard.full_state()

    did = lambda: [item["summary"] for item in poll()["today"]]
    row = lambda key: next(f for f in poll()["features"] if f["key"] == key)
    assert did() == ["第一件"] and poll()["todos"][0]["items"] == ["甲"]
    poll()
    assert not [name for name in read if name.endswith(".md") and name != "SKIPPED.md"] and "events.jsonl" not in read
    assert read.count("features.json") <= 2 and "runs.json" not in read and len(asked) == 1

    _record(folder, f"{today}_s1.md", "第二件")  # 一樣長
    assert did() == ["第二件"]
    _record(folder, f"{today}_s2.md", "第三件")
    assert did() == ["第二件", "第三件"]
    (folder / f"{today}_s1.md").unlink()
    assert did() == ["第三件"]
    (folder / "todo.md").write_text("- 乙\n", encoding="utf-8")  # 直接改寫，資料夾的時間不會變
    assert poll()["todos"][0]["items"] == ["乙"]
    dashboard.state.emit("speak_start", text="第二句")
    assert poll()["speech"]["text"] == "第二句"
    before = row("speak")["last_run"]
    features.mark_run("speak")
    assert row("speak")["last_run"] > before
    features.set_enabled("langcheck", False)
    assert not row("langcheck")["on"]
    with monkeypatch.context() as tomorrow:
        tomorrow.setattr(dashboard.time, "strftime", lambda *args: "2999-01-01")
        assert did() == []


def test_a_file_replaced_within_the_same_moment_is_read_again(server):
    """一次回覆會連寫好幾次紀錄，時間和大小可能都一樣，換過檔也要看得出來。"""
    path = dashboard.state.state_dir() / "features.json"
    on = lambda: {f["key"] for f in dashboard.full_state()["features"] if f["on"]}
    for key, other in (("langcheck", "handoff"), ("handoff", "langcheck")):
        dashboard.state.write_atomic(path, json.dumps({key: True, other: False}))
        os.utime(path, ns=(1_700_000_000_000_000_000,) * 2)
        assert key in on() and other not in on()


def test_a_folder_that_cannot_be_listed_does_not_hide_the_rest(server, monkeypatch):
    root = dashboard.state.state_dir() / "handoffs"
    for name in ("a-1", "b-2", "c-3"):
        (root / name).mkdir(parents=True)
        (root / name / "todo.md").write_text(f"- {name}\n", encoding="utf-8")
    real = os.scandir

    def scandir(path):
        if Path(path).name == "b-2":
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    monkeypatch.setattr(dashboard.os, "scandir", scandir)
    seen = lambda: [item for group in request(server + "/api/state")[1]["todos"] for item in group["items"]]
    assert {"a-1", "c-3"} <= set(seen())
    for name in ("b-2", "c-3"):  # 列不出來的那個也不能停在舊的
        (root / name / "todo.md").write_text(f"- {name} 改過\n", encoding="utf-8")
        assert f"{name} 改過" in seen()


@pytest.mark.parametrize("app", [True, False])
@pytest.mark.parametrize("off", ["", "speak", "backup", "usage", "avatar_chat"])
def test_switches_are_shown_by_the_same_rules_as_everywhere(server, monkeypatch, app, off):
    monkeypatch.setattr(avatar, "running", lambda: app)
    features._write("features.json", {f.key: f.key != off for f in features.FEATURES} | {"handoff": "壞的"})
    features.mark_run("speak")
    for row in dashboard.full_state()["features"]:
        parent = features.locked_by(row["key"])
        assert (row["on"], row["locked"], row["last_run"]) == (features.enabled(row["key"]), parent.name if parent else "", features.last_run(row["key"]))


def test_a_file_being_replaced_is_read_again(server, monkeypatch):
    """Windows 上剛好在換檔的那一瞬間讀會失敗，不能因此變成「背景服務沒有回應」。"""
    folder = dashboard.state.state_dir() / "handoffs" / "demo-12345678"
    folder.mkdir(parents=True)
    (folder / "todo.md").write_text("- 甲\n", encoding="utf-8")
    real, failed = Path.read_text, []

    def busy(self, *args, **more):
        if self.name == "todo.md" and not failed:
            failed.append(self)
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *args, **more)

    monkeypatch.setattr(Path, "read_text", busy)
    assert request(server + "/api/state")[1]["todos"][0]["items"] == ["甲"] and failed


def test_project_time_is_the_last_success(monkeypatch):
    """後來提交了但沒推上去，不能算成剛剛才備份。"""
    monkeypatch.setattr(dashboard, "_project_times", lambda base: [{"name": "demo", "time": 2000}])
    monkeypatch.setattr(dashboard.backup, "project_backup_times", lambda: {"demo": 1000})
    assert dashboard.backup_state()["projects"][0]["time"] == 1000
