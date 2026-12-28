"""桌面人物的接點：App 在、不在、卡住時，朗讀和 hook 都要照常。"""

import json
import os
import plistlib
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

import pytest

from assistant_arthur import avatar, dashboard, features, install, sections, speech, state, voices

ROOT = Path(__file__).resolve().parent.parent
only_windows = pytest.mark.skipif(not state.IS_WINDOWS, reason="Windows 的做法")


class FakeApp:
    """假的 App：記下收到的指令，照設定回覆。"""

    def __init__(self, folder: Path, reply=None):
        self.seen: list[dict] = []
        self.reply = reply or (lambda request: {"ok": True})
        if state.IS_WINDOWS:
            from multiprocessing.connection import Listener

            self.server = Listener(avatar._pipe(), family="AF_PIPE")
        else:
            self.server = socket.socket(socket.AF_UNIX)
            self.server.bind(str(folder / "desktop.sock"))
            self.server.listen()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                connection = self.server.accept()
                with connection if state.IS_WINDOWS else connection[0] as connection:
                    line = connection.recv_bytes() if state.IS_WINDOWS else connection.makefile().readline()
                    if line:
                        request = json.loads(line)
                        self.seen.append(request)
                        answer = self.reply(request)
                        if answer is None:
                            time.sleep(1.5)  # 卡住不回
                        elif state.IS_WINDOWS:
                            connection.send_bytes(json.dumps(answer).encode() + b"\n")
                        else:
                            connection.sendall(json.dumps(answer).encode() + b"\n")
            except EOFError:  # 只是來看 App 在不在
                continue
            except OSError:
                return


@pytest.fixture
def home(monkeypatch, tmp_path):
    # Mac 的 socket 路徑不能太長，pytest 的暫存資料夾放不下
    base = tmp_path if state.IS_WINDOWS else Path(tempfile.mkdtemp(prefix="aa-", dir="/tmp"))
    monkeypatch.setenv("XDG_STATE_HOME", str(base))
    yield state.state_dir()
    if base != tmp_path:
        shutil.rmtree(base)


def _status(request):
    return {"ok": True, "status": {"avatar": "gold", "avatars": [{"id": "gold", "name": "金髮", "faces": ["平常", "認可"]}]}}


def test_the_switch_follows_the_app_even_when_opened_by_hand(home):
    assert not features.enabled("avatar") and not avatar.play("/tmp/a.mp3") and avatar.faces() == []
    app = FakeApp(home, _status)  # 使用者自己點開，沒有動過開關
    assert features.enabled("avatar") and avatar.faces() == ["平常", "認可"]
    avatar.work("s1", "thinking")
    assert app.seen[-1]["cmd"] == "work"


def test_the_app_plays_with_the_face_and_failure_falls_back(home):
    app = FakeApp(home, lambda r: {"ok": r["path"] != "/bad.mp3", "error": "壞檔"})
    assert avatar.play("/a.mp3", "認可", "改好了")
    assert app.seen[-1] == {"cmd": "play", "path": "/a.mp3", "face": "認可", "text": "改好了"}
    assert not avatar.play("/bad.mp3")  # 播不了就讓呼叫端自己播


def test_missing_or_stuck_app_never_holds_up_a_hook(home):
    started = time.time()
    avatar.work("s1", "thinking")  # App 沒開
    assert time.time() - started < 0.3
    FakeApp(home, lambda r: None)
    started = time.time()
    avatar.work("s1", "thinking")  # App 卡住
    assert time.time() - started < 1


def test_claude_is_asked_for_a_face_only_when_someone_can_make_it(home):
    assert "表情" not in sections.instruction([])
    text = sections.instruction(["平常", "認可"])
    assert "<!-- 表情：名稱 -->" in text and "「平常」、「認可」" in text


REPLY = """## 我做了什麼
<!-- 表情：認可 -->

改好了，測試全過。

## 需要你做什麼
<!-- 表情：疑惑 -->

要請你試聽一下。
"""


def test_each_part_is_spoken_with_its_own_face_and_marks_are_never_read_aloud():
    text = speech.to_speech_text(sections.extract(REPLY))
    assert speech.segments(text) == [("認可", "改好了，測試全過。"), ("疑惑", "要請你試聽一下。")]
    assert "表情" not in speech.plain(text) and "\x02" not in speech.plain(text)
    assert speech.segments("沒有標記的一段話") == [(None, "沒有標記的一段話")]
    assert "表情" not in sections.extract(REPLY, titles=True)  # 交接紀錄也不需要


def test_only_a_mark_means_nothing_to_say(home):
    assert not speech.speak_async("<!-- 表情：認可 -->")


@pytest.mark.parametrize("reply, waiting", [
    (REPLY, True),
    ("## 需要你做什麼\n\n沒有。", False),
    ("做完了。\n\n要我提交嗎？", True),
    ("做完了。", False),
])
def test_knows_when_the_user_has_to_act(reply, waiting):
    assert sections.needs_user(reply) is waiting


def test_switching_character_switches_to_its_last_voice(home):
    FakeApp(home)
    male = voices.find("雲哲")
    (home / "desktop.json").write_text('{"avatar": "red"}', encoding="utf-8")
    avatar.sync_voice()
    voices.set_voice(male)
    (home / "desktop.json").write_text('{"avatar": "gold"}', encoding="utf-8")
    avatar.sync_voice()
    voices.set_voice(voices.VOICES[0])
    (home / "desktop.json").write_text('{"avatar": "red"}', encoding="utf-8")
    avatar.sync_voice()
    assert voices.saved() == male


def test_the_character_is_known_even_while_its_file_is_being_replaced(home, monkeypatch):
    """Windows 上剛好在換檔的那一瞬間讀會失敗；當成沒有人物的話，這一則就用錯聲音。"""
    FakeApp(home)
    (home / "desktop.json").write_text('{"avatar": "gold"}', encoding="utf-8")
    real, failed = Path.read_text, []

    def busy(self, *args, **more):
        if not failed:
            failed.append(self)
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *args, **more)

    monkeypatch.setattr(Path, "read_text", busy)
    assert avatar.current() == "gold" and failed


def test_hooks_report_the_state_and_ask_for_faces(home):
    app = FakeApp(home, _status)
    env = {**os.environ, "XDG_STATE_HOME": str(home.parent)}
    state.set_speak_mode("s1", "on")

    def run(hook, **data):
        done = subprocess.run([sys.executable, str(ROOT / "hooks" / hook)], input=json.dumps({"session_id": "s1", **data}),
                              capture_output=True, text=True, env=env)
        assert done.returncode == 0
        return done.stdout

    assert "「平常」、「認可」" in json.loads(run("prompt_hook.py", prompt="hi"))["hookSpecificOutput"]["additionalContext"]
    state.set_speak_mode("s1", "off")
    run("stop_hook.py", last_assistant_message="完成了。\n\n要我提交嗎？")
    assert [r["state"] for r in app.seen if r["cmd"] == "work"] == ["thinking", "asking"]


def test_an_isolated_environment_never_touches_the_real_service(home, monkeypatch):
    monkeypatch.setattr(avatar.subprocess, "run", lambda *a, **k: pytest.fail("不該動到真正的 App"))
    monkeypatch.setattr(state, "spawn_detached", lambda *a: pytest.fail("不該動到真正的 App"))
    assert avatar.apply(True) == "" and avatar.apply(False) == ""
    assert avatar.apply_chat(True) == "" and avatar.apply_chat(False) == ""


@only_windows
def test_both_sides_agree_on_the_name_of_the_pipe(monkeypatch):
    """App 的 windows/tests/PipeTests.cs 用同一組答案。"""
    monkeypatch.setattr(state, "state_dir", lambda: Path("C:/Users/王小明/.local/state/../State/assistant-arthur"))
    assert avatar._pipe() == "\\\\.\\pipe\\assistant-arthur-desktop-b42a1545b24603c8"


@only_windows
def test_a_pipe_opened_by_someone_else_gets_nothing(home, monkeypatch):
    """名稱算得出來：App 沒開時，別的帳號可以先用同樣的名稱開一個，收下每句話，還能把自己的文字塞進提示。"""
    app = FakeApp(home, lambda r: _status(r) | {"from_app": True})
    assert avatar.running() and avatar.faces()
    app.seen.clear()
    monkeypatch.setattr(avatar, "_own_pipe", lambda handle: False)
    assert not avatar.running() and not features.enabled("avatar")
    assert not avatar.work("s1", "thinking", "只有 Claude 該看到的話") and avatar.faces() == [] and not avatar.play("/a.mp3")
    time.sleep(0.2)
    assert app.seen == []


@only_windows
def test_the_owner_is_what_tells_them_apart(tmp_path):
    """管道和檔案問擁有者的方法一樣，用系統的檔案代替別人開的管道。"""
    import msvcrt

    (tmp_path / "mine").touch()
    with open(tmp_path / "mine", "rb") as mine, open(Path(os.environ["SYSTEMROOT"]) / "System32" / "kernel32.dll", "rb") as system:
        assert avatar._own_pipe(msvcrt.get_osfhandle(mine.fileno()))
        assert not avatar._own_pipe(msvcrt.get_osfhandle(system.fileno()))
    assert not avatar._own_pipe(0)


@only_windows
def test_asking_whether_the_app_is_open_takes_no_time(home):
    """每次 hook 都會問。"""
    FakeApp(home)
    avatar.running()  # 第一次要載入模組
    started = time.perf_counter()
    assert all(avatar.running() for _ in range(20))
    assert (time.perf_counter() - started) / 20 < 0.03


@only_windows
def test_the_app_sits_next_to_the_program_that_came_with_it(monkeypatch, tmp_path):
    monkeypatch.delenv("ASSISTANT_ARTHUR_APP", raising=False)
    monkeypatch.setattr(state, "REPO", tmp_path / "語音 助教" / "backend")
    monkeypatch.setattr(state, "packaged", lambda: {"version": "1"})
    assert avatar.app_path() == tmp_path / "語音 助教" / "assistant-arthur-desktop.exe"
    assert avatar._plugin() == tmp_path / "語音 助教" / "mod"
    monkeypatch.setattr(install, "_git_bash", lambda: True)
    command = avatar._ask_command()  # 由 Git Bash 執行：不能有反斜線，路徑有空白也要能用
    assert "\\" not in command and command.startswith('"') and command.endswith('assistant-arthur-desktop.exe" --ask || true')


@pytest.mark.skipif(state.IS_WINDOWS, reason="Mac 的做法")
def test_opening_at_login_follows_the_app_to_its_new_name(monkeypatch, tmp_path):
    """設定檔還寫著舊的 App 時，舊的刪掉之後登入就什麼都不會開。"""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("ASSISTANT_ARTHUR_APP", str(tmp_path / "新的.app"))
    program, item = tmp_path / "新的.app/Contents/MacOS" / avatar.NAME, avatar._login_item()
    program.parent.mkdir(parents=True)
    program.touch()
    avatar.follow_login()
    assert not item.exists()  # 沒有打開的不能替使用者打開
    item.parent.mkdir(parents=True)
    for broken in ("", "<plist><dict>"):
        item.write_text(broken)
        avatar.follow_login()
        assert item.read_text() == broken
    item.write_bytes(plistlib.dumps({"Label": avatar.LABEL, "ProgramArguments": ["/舊的.app/x"], "RunAtLoad": True}))
    avatar.follow_login()
    assert plistlib.loads(item.read_bytes()) == {"Label": avatar.LABEL, "ProgramArguments": [str(program)], "RunAtLoad": True}


@only_windows
def test_a_conversation_asks_the_service_to_open_the_app(monkeypatch, tmp_path):
    """從 Claude 的對話直接打開的話，Claude 更新時人物會一起被關掉。服務沒在執行也不能自己開。"""
    opened, answers = [], [True, False]
    app = tmp_path / "app.exe"
    app.touch()
    monkeypatch.setenv("ASSISTANT_ARTHUR_APP", str(app))
    monkeypatch.setattr(state, "isolated", lambda: False)
    monkeypatch.setattr(state, "spawn_detached", lambda argv: opened.append(argv))
    monkeypatch.setattr(avatar, "_wait", lambda on: True)
    monkeypatch.setattr(avatar, "_ask_service_to_open", lambda: answers.pop(0))
    monkeypatch.setenv("CLAUDECODE", "1")
    assert avatar.apply(True) == "桌面人物已打開。"
    assert "開始功能表" in avatar.apply(True)
    assert not opened
    monkeypatch.delenv("CLAUDECODE")
    assert avatar.apply(True) == "桌面人物已打開。" and opened == [[str(app), "--no-dashboard"]]


@only_windows
def test_the_builtin_voice_can_be_saved_for_the_character(home):
    app = FakeApp(home, lambda r: {"ok": r["cmd"] != "play" or wave.open(r["path"]).getnframes() > 1000})
    assert speech._say("你好", "認可") == 0
    assert app.seen[-1]["cmd"] == "play" and app.seen[-1]["face"] == "認可" and app.seen[-1]["text"] == "你好"
    assert not Path(app.seen[-1]["path"]).exists()


def _hook(home, hook, **data):
    env = {**os.environ, "XDG_STATE_HOME": str(home.parent)}
    done = subprocess.run([sys.executable, str(ROOT / "hooks" / hook)], input=json.dumps({"session_id": "s1", **data}),
                          capture_output=True, text=True, env=env)
    assert done.returncode == 0
    return done.stdout


def test_what_is_asked_beside_the_character_is_answered_there(home):
    app = FakeApp(home, lambda r: {"ok": True, "from_app": r["cmd"] == "work"})
    features.set_enabled("speak", False)
    # 沒有開朗讀，也要請 Claude 分好區段，並且用字幕顯示
    asked = json.loads(_hook(home, "prompt_hook.py", prompt="今天做了什麼？"))
    assert "我做了什麼" in asked["hookSpecificOutput"]["additionalContext"]
    assert app.seen[0]["prompt"] == "今天做了什麼？"
    _hook(home, "stop_hook.py", last_assistant_message="過程。\n\n## 我做了什麼\n<!-- 表情：認可 -->\n改好了三個檔案。")
    assert app.seen[-1] == {"cmd": "caption", "text": "改好了三個檔案。"}
    _hook(home, "stop_hook.py", last_assistant_message="你好，我在。")  # 沒有分區段也不能不出聲
    assert app.seen[-1] == {"cmd": "caption", "text": "你好，我在。"}


def test_other_conversations_stay_quiet(home):
    app = FakeApp(home)
    assert _hook(home, "prompt_hook.py", prompt="hi") == ""
    _hook(home, "stop_hook.py", last_assistant_message="## 我做了什麼\n改好了三個檔案。")
    assert [r["cmd"] for r in app.seen] == ["work", "work"]


def test_the_question_hook_is_added_once_and_leaves_others_alone(monkeypatch):
    monkeypatch.setattr(install, "_git_bash", lambda: True)
    other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "other.sh"}]}
    settings = {"hooks": {"PermissionRequest": [other], "Stop": []}}
    assert avatar.hook_settings(settings, True)
    assert not avatar.hook_settings(settings, True)
    ours = settings["hooks"]["PermissionRequest"]
    assert ours[0] == other and len(ours) == 2 and ours[1]["hooks"][0]["command"].endswith("--ask || true")
    assert avatar.hook_settings(settings, False)
    assert settings["hooks"]["PermissionRequest"] == [other]
    empty: dict = {}
    avatar.hook_settings(empty, True)
    avatar.hook_settings(empty, False)
    assert "PermissionRequest" not in empty["hooks"]


def test_the_question_hook_also_works_without_git_bash(monkeypatch):
    monkeypatch.setattr(state, "IS_WINDOWS", True)
    monkeypatch.setenv("ASSISTANT_ARTHUR_APP", "C:/Program Files/O'Brien/assistant-arthur-desktop.exe")
    settings: dict = {"hooks": {"PermissionRequest": [{"matcher": "Bash", "hooks": None}]}}  # 看不懂的別人的設定要留著
    for bash in (True, False, True):  # 之後才裝、或移除了 Git：同一條換成另一種寫法
        monkeypatch.setattr(install, "_git_bash", lambda: bash)
        assert avatar.hook_settings(settings, True) and not avatar.hook_settings(settings, True)
        other, ours = settings["hooks"]["PermissionRequest"]
        hook = ours["hooks"][0]
        assert other == {"matcher": "Bash", "hooks": None} and ("O'Brien" if bash else "O''Brien") in hook["command"]
        assert hook.get("shell") == (None if bash else "powershell") and hook["command"].endswith("--ask || true" if bash else "exit 0")
    assert avatar.hook_settings(settings, False) and settings["hooks"]["PermissionRequest"] == [{"matcher": "Bash", "hooks": None}]
