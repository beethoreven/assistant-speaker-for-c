"""一鍵安裝：hook 合併可重複執行、不動到使用者原有的 hook。"""

import json
import sys
import threading
from pathlib import Path

import pytest
from conftest import posix_shell

from assistant_speaker_for_c import full_restore, install, state

ELSEWHERE = '"/old/place/.venv/bin/python" "/old/place/hook-scripts/stop_hook.py" || true'


def without_git_bash(monkeypatch):
    monkeypatch.setattr(state, "IS_WINDOWS", True)
    monkeypatch.setattr(install, "_git_bash", lambda: False)


def commands(settings, event="Stop"):
    return [hook["command"] for entry in settings["hooks"][event] for hook in entry["hooks"]]


def stop_hook(command, **more):
    return {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": command, **more}]}]}}


@pytest.fixture
def settings_file(tmp_path):
    (tmp_path / ".claude").mkdir()
    return tmp_path / ".claude" / "settings.json"


def kept_copies(path):
    return sorted(path.parent.glob("settings.json.bak-*"))


def test_merge_adds_missing_and_is_idempotent():
    settings = {"hooks": {"PreToolUse": [{"matcher": ".*", "hooks": [{"type": "command", "command": "guard"}]}]}}
    assert install.merge_hooks(settings) == ["Stop", "UserPromptSubmit", "PostToolUse"]
    assert install.merge_hooks(settings) == []
    assert settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "guard"
    post = settings["hooks"]["PostToolUse"][0]
    assert post["matcher"] == "mcp__ccd_turn__update_plan|TodoWrite|TaskCreate|TaskUpdate"
    assert post["hooks"][0]["command"].endswith("|| true")
    assert "\\" not in post["hooks"][0]["command"]  # Windows 的 hook 由 Git Bash 執行，路徑要用正斜線


def test_install_settings_backs_up(tmp_path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
    assert "已把 hook" in install.install_settings(tmp_path)
    assert list((tmp_path / ".claude").glob("settings.json.bak-*"))
    assert json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))["theme"] == "dark"
    assert "沒有變更" in install.install_settings(tmp_path)


def test_link_skills_skips_real_folder(tmp_path):
    (tmp_path / ".claude" / "skills" / "speak").mkdir(parents=True)
    messages = install.link_skills(tmp_path)
    assert any("略過 speak" in m for m in messages)
    link = tmp_path / ".claude" / "skills" / "handoff"
    assert link.is_symlink() or link.is_junction()  # Windows 用目錄連結
    assert install.link_skills(tmp_path) == [m for m in messages if "略過" in m]  # 再跑一次不重建


def test_a_skill_of_another_program_with_the_same_name_is_not_replaced(tmp_path):
    """別的程式也可能有叫 speak 的 skill。那個連結不是我們放的：裝的時候不能換掉，關掉功能、移除的時候也不能拿掉。"""
    other = tmp_path / "another-program" / "skills" / "speak"
    other.mkdir(parents=True)
    (other.parent.parent / "another_program").mkdir()
    link = tmp_path / ".claude" / "skills" / "speak"
    link.parent.mkdir(parents=True)
    install.make_link(link, other)

    messages = install.link_skills(tmp_path)
    assert link.resolve() == other.resolve() and [m for m in messages if "speak" in m and "沒有換掉" in m]
    assert "speak" not in install.unlink_skills(tmp_path) and link.resolve() == other.resolve()


def test_merge_updates_moved_repo_path():
    """repo 搬了位置或換了電腦：認得是我們的 hook，把舊路徑換成新的，不另外加一條。"""
    settings = {}
    install.merge_hooks(settings)
    stop = settings["hooks"]["Stop"][0]["hooks"][0]
    stop["command"] = ELSEWHERE
    assert install.merge_hooks(settings) == ["Stop（更新路徑）"]
    assert len(settings["hooks"]["Stop"]) == 1
    assert "/old/place" not in settings["hooks"]["Stop"][0]["hooks"][0]["command"]


def test_link_skills_removes_stale_links(tmp_path):
    root = tmp_path / ".claude" / "skills"
    root.mkdir(parents=True)
    gone, elsewhere = install.REPO / "skills" / "old_name", tmp_path / "elsewhere"
    gone.mkdir()  # junction 只能建在存在的資料夾上，建好再刪掉
    elsewhere.mkdir()
    try:
        install.make_link(root / "old_name", gone)
    finally:
        gone.rmdir()
    install.make_link(root / "other", elsewhere)
    elsewhere.rmdir()
    install.link_skills(tmp_path)
    assert not install.os.path.lexists(root / "old_name")
    assert install.os.path.lexists(root / "other")  # 不是指向這個 repo 的不動


@pytest.mark.parametrize("command", [
    ELSEWHERE,
    '"C:/Users/某 人/repo/.venv/Scripts/python.exe" "C:/Users/某 人/repo/hook-scripts/stop_hook.py" || true',
    '"$HOME/Codebase/assistant-speaker-for-c/.venv/bin/python" "$HOME/Codebase/assistant-speaker-for-c/hook-scripts/stop_hook.py" || true',
    '"{{HOME}}/repo/.venv/bin/python" "{{HOME}}/repo/hook-scripts/stop_hook.py" || true',
    "[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false; . 'C:/O''Brien/.venv/Scripts/python.exe' 'C:/O''Brien/hook-scripts/stop_hook.py' | Out-Default; exit 0",
])
def test_every_way_we_ever_wrote_the_hook_is_recognised(tmp_path, settings_file, command):
    settings = stop_hook(command)
    settings_file.write_text(json.dumps(settings), encoding="utf-8")
    assert install.hooked(tmp_path)
    install.merge_hooks(settings)
    assert commands(settings) == [install._command("hook-scripts/stop_hook.py")]


@pytest.mark.parametrize("command", [
    "python3 ~/.claude/hook-scripts/stop_hook.py --block-secrets",
    '"/mine/.venv/bin/python" "/other/hook-scripts/stop_hook.py" || true',
    '"/mine/.venv/bin/python" "/mine/hook-scripts/stop_hook.py" --block-secrets',
])
def test_a_hook_of_the_user_with_the_same_file_name_is_not_ours(tmp_path, settings_file, command):
    mine = stop_hook(command, timeout=5)
    settings_file.write_text(json.dumps(mine), encoding="utf-8")
    assert not install.hooked(tmp_path)
    assert "Stop、" in install.install_settings(tmp_path)
    assert commands(json.loads(settings_file.read_text(encoding="utf-8"))) == [command, install._command("hook-scripts/stop_hook.py")]
    install.change_settings(tmp_path, install.drop_hooks)
    assert json.loads(settings_file.read_text(encoding="utf-8")) == mine


def test_restoring_treats_a_hook_with_the_same_file_name_as_the_users(tmp_path, settings_file):
    mine = stop_hook("python3 ~/.claude/hook-scripts/stop_hook.py --block-secrets")
    backed_up = json.loads(json.dumps(mine))
    install.merge_hooks(backed_up)
    assert full_restore._without_ours(backed_up) == mine
    settings_file.write_text(json.dumps(mine), encoding="utf-8")
    source = tmp_path / "settings.json"
    source.write_text(json.dumps(backed_up), encoding="utf-8")
    full_restore._put("settings", source, settings_file, tmp_path, tmp_path / "old")
    assert json.loads(settings_file.read_text(encoding="utf-8")) == mine  # 這台沒掛我們的 hook，不能因為還原就掛上


def test_our_hook_rewritten_by_the_user_stays_and_is_not_added_twice():
    mine = "ASSISTANT_SPEAKER_FOR_C_LANGCHECK=off " + install._command("hook-scripts/stop_hook.py")
    settings = stop_hook(mine)
    assert "Stop" not in install.merge_hooks(settings) and commands(settings) == [mine]
    assert install.drop_hooks(settings) and "Stop" not in settings["hooks"]  # 移除之後它也執行不了了


def test_an_update_listens_to_the_new_task_tools():
    guard = {"type": "command", "command": "guard"}
    settings = {}
    install.merge_hooks(settings)
    new = settings["hooks"]["PostToolUse"][0]["matcher"]
    settings["hooks"]["PostToolUse"][0]["matcher"] = install.OLD_MATCHER
    assert install.merge_hooks(settings) == ["PostToolUse（更新比對條件）"] and install.merge_hooks(settings) == []
    entry, = settings["hooks"]["PostToolUse"]
    assert entry["matcher"] == new
    ours = entry["hooks"][0]
    settings["hooks"]["PostToolUse"] = [{"matcher": install.OLD_MATCHER, "hooks": [guard, ours]}]
    install.merge_hooks(settings)  # 同一筆裡有使用者自己的 hook：他的條件不變
    assert settings["hooks"]["PostToolUse"] == [{"matcher": install.OLD_MATCHER, "hooks": [guard]}, {"matcher": new, "hooks": [ours]}]
    settings["hooks"]["PostToolUse"] = [{"matcher": "TodoWrite", "hooks": [ours]}]
    assert install.merge_hooks(settings) == []  # 使用者自己改過的條件


def test_the_shell_is_named_only_when_there_is_no_git_bash(monkeypatch):
    settings = {}
    with monkeypatch.context() as there:
        without_git_bash(there)
        install.merge_hooks(settings)
        hook = settings["hooks"]["Stop"][0]["hooks"][0]
        assert hook["shell"] == "powershell" and hook["command"].endswith("exit 0") and "||" not in hook["command"]
        assert install.merge_hooks(settings) == []
    monkeypatch.setattr(install, "_git_bash", lambda: True)  # 後來裝了
    assert install.merge_hooks(settings) == [f"{event}（更新路徑）" for event in install.HOOKS]
    assert "shell" not in hook and hook["command"].endswith("|| true")


def test_git_bash_is_found_next_to_git(tmp_path, monkeypatch):
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "none"))
    monkeypatch.setenv("CLAUDE_CODE_GIT_BASH_PATH", str(tmp_path / "gone" / "bash.exe"))
    git = tmp_path / "Git" / "cmd" / "git.exe"
    monkeypatch.setattr(install.shutil, "which", lambda name: str(git))
    assert not install._git_bash()
    (tmp_path / "Git" / "bin").mkdir(parents=True)
    (tmp_path / "Git" / "bin" / "bash.exe").touch()
    assert install._git_bash()
    monkeypatch.setattr(install.shutil, "which", lambda name: None)
    assert not install._git_bash()
    monkeypatch.setenv("CLAUDE_CODE_GIT_BASH_PATH", str(tmp_path / "Git" / "bin" / "bash.exe"))
    assert install._git_bash()
    (tmp_path / "Git" / "git-bash.exe").touch()
    monkeypatch.setenv("CLAUDE_CODE_GIT_BASH_PATH", str(tmp_path / "Git" / "git-bash.exe"))
    assert not install._git_bash()  # 不是 bash，Claude Code 不會用


ECHO = "import sys, time; data = sys.stdin.buffer.read(); time.sleep(0.5); sys.stdout.buffer.write(data)"
SAID = json.dumps({"last_assistant_message": "改好了，「測試」全過。" * 3000}, ensure_ascii=False)


def run_hook(command, shell):
    if shell == "bash":
        start = [posix_shell(), "-c", command]
    else:
        start = [state.system_tool("powershell"), "-NoProfile", "-NonInteractive", "-Command", command]
    return state.run_hidden(start, input=SAID, capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("shell", ["bash", pytest.param("powershell", marks=pytest.mark.skipif(sys.platform != "win32", reason="只有 Windows 會用 PowerShell"))])
def test_the_command_really_runs_and_never_ends_with_2(tmp_path, monkeypatch, shell):
    if shell == "powershell":
        without_git_bash(monkeypatch)
    elif state.IS_WINDOWS:
        monkeypatch.setattr(install, "_git_bash", lambda: True)
    folder = tmp_path / "O'Brien 的 資料"
    folder.mkdir()
    (folder / "hook.py").write_text(ECHO, encoding="utf-8")
    python = Path(sys.executable)
    programs = [python, python.with_name("pythonw.exe")] if shell == "powershell" else [python]  # 沒有主控台的程式（App 也是）也要等它做完
    for program in programs:
        done = run_hook(install.hook_command(program, folder / "hook.py", "--ask"), shell)
        assert (done.returncode, done.stdout.strip()) == (0, SAID)
    for missing in (install.hook_command(python, folder / "gone.py"), install.hook_command(folder / "gone.exe", "--ask")):
        assert run_hook(missing, shell).returncode == 0
    if shell == "powershell":  # 舊版 Claude Code 不認得 shell 這個欄位，還是拿給 bash 執行
        assert run_hook(install.hook_command(python, folder / "hook.py"), "bash").returncode == 0


@pytest.mark.parametrize("content", [
    '{"theme": "dark",}',
    '{"theme": "dark", "hooks": {"Stop": [',
    "",
    "[]",
    '{"hooks": []}',
    '{"hooks": {"Stop": {"hooks": []}}}',
    '{"theme": "dark"}'.encode("utf-16"),
])
def test_settings_that_make_no_sense_are_left_exactly_as_they_are(tmp_path, settings_file, monkeypatch, content):
    monkeypatch.setattr(install, "PATIENCE", 0)
    content = content if isinstance(content, bytes) else content.encode()
    settings_file.write_bytes(content)
    for change in (install.merge_hooks, install.drop_hooks):
        with pytest.raises(ValueError, match="沒有改它") as error:
            install.change_settings(tmp_path, change)
        assert str(settings_file) in str(error.value)
    assert settings_file.read_bytes() == content and list(settings_file.parent.iterdir()) == [settings_file]
    assert not install.hooked(tmp_path)


@pytest.mark.parametrize("twice", ['"env": {"A": "1", "A": "2"}', '"hooks": {"Stop": []}'])
def test_a_name_written_twice_only_matters_when_writing_back(tmp_path, settings_file, monkeypatch, twice):
    monkeypatch.setattr(install, "PATIENCE", 0)
    ready = {}
    install.merge_hooks(ready)
    for settings, change in (({"hooks": {}}, install.merge_hooks), (ready, install.drop_hooks)):  # 寫回去會少掉前面那一個
        content = "{" + twice + ", " + json.dumps(settings)[1:]
        settings_file.write_text(content, encoding="utf-8")
        with pytest.raises(ValueError, match="裡面有兩個「(A|hooks)」，所以沒有改它"):
            install.change_settings(tmp_path, change)
        assert settings_file.read_text(encoding="utf-8") == content and list(settings_file.parent.iterdir()) == [settings_file]
    assert install.hooked(tmp_path) and "沒有變更" in install.install_settings(tmp_path)  # 該有的都有了，不用寫
    assert settings_file.read_text(encoding="utf-8") == content and list(settings_file.parent.iterdir()) == [settings_file]


@pytest.mark.parametrize("content", ['{"theme": "\\ud800"}', '{"size": 1e400}'])  # 只有半個的字；讀進來變成無限大的數字
def test_settings_that_cannot_be_written_back_are_left_alone(tmp_path, settings_file, monkeypatch, content):
    monkeypatch.setattr(install, "PATIENCE", 0)
    settings_file.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="裡面有沒辦法照原樣寫回去的內容，所以沒有改它"):
        install.install_settings(tmp_path)
    assert settings_file.read_text(encoding="utf-8") == content and list(settings_file.parent.iterdir()) == [settings_file]


def test_read_only_settings_are_left_alone(tmp_path, settings_file, monkeypatch):
    monkeypatch.setattr(install, "PATIENCE", 0.2)
    settings_file.write_text('{"theme": "dark"}', encoding="utf-8")
    settings_file.chmod(0o444)
    with pytest.raises(ValueError, match="沒有改它"):
        install.install_settings(tmp_path)
    assert settings_file.read_text(encoding="utf-8") == '{"theme": "dark"}' and list(settings_file.parent.iterdir()) == [settings_file]
    settings_file.chmod(0o644)


def test_settings_saved_by_a_windows_editor_can_be_read(tmp_path, settings_file):
    settings_file.write_text('{"theme": "深色", "hooks": null}', encoding="utf-8-sig")
    install.install_settings(tmp_path)
    settings = json.loads(settings_file.read_text(encoding="utf-8"))
    assert settings["theme"] == "深色" and commands(settings) == [install._command("hook-scripts/stop_hook.py")]
    settings_file.write_text('{"hooks": {"Stop": null}}', encoding="utf-8")
    install.install_settings(tmp_path)
    assert install.hooked(tmp_path)


def test_parts_we_do_not_understand_are_kept(tmp_path, settings_file):
    odd = ["文字", {"matcher": "x"}, {"hooks": None}, {"hooks": ["文字", {"type": "http", "url": "https://example.com"}, {"command": None}]}]
    settings_file.write_text(json.dumps({"hooks": {"Stop": odd}}), encoding="utf-8")
    install.install_settings(tmp_path)
    assert json.loads(settings_file.read_text(encoding="utf-8"))["hooks"]["Stop"][:-1] == odd
    install.change_settings(tmp_path, install.drop_hooks)
    assert json.loads(settings_file.read_text(encoding="utf-8")) == {"hooks": {"Stop": odd}}
    assert not install.drop_hooks({"hooks": {"Stop": []}})  # 本來就沒有我們的，不用改


def test_what_another_program_wrote_meanwhile_is_kept(tmp_path, settings_file):
    settings_file.write_text('{"theme": "dark"}', encoding="utf-8")
    others = iter(['{"theme": "light"}'])

    def change(settings):
        if text := next(others, None):
            settings_file.write_text(text, encoding="utf-8")  # 我們讀完、還沒寫回去的時候，Claude Code 存了檔
        return install.merge_hooks(settings)

    install.change_settings(tmp_path, change)
    assert json.loads(settings_file.read_text(encoding="utf-8"))["theme"] == "light" and install.hooked(tmp_path)
    assert [path.read_text(encoding="utf-8") for path in kept_copies(settings_file)] == ['{"theme": "light"}']


def test_what_another_program_wrote_while_we_waited_is_kept(tmp_path, settings_file, monkeypatch):
    """Windows 上別的程式開著這個檔案時換不掉，要等；等的時候它可能寫了新的。"""
    settings_file.write_text('{"theme": "dark"}', encoding="utf-8")
    real, others = Path.replace, ['{"theme": "light"}']

    def replace(self, target):
        if others:
            settings_file.write_text(others.pop(), encoding="utf-8")
            raise PermissionError
        return real(self, target)

    monkeypatch.setattr(Path, "replace", replace)
    install.install_settings(tmp_path)
    assert json.loads(settings_file.read_text(encoding="utf-8"))["theme"] == "light" and install.hooked(tmp_path)
    assert [path.read_text(encoding="utf-8") for path in kept_copies(settings_file)] == ['{"theme": "light"}']


def test_waits_for_a_program_that_is_still_writing(tmp_path, settings_file):
    settings_file.write_text('{"theme": "da', encoding="utf-8")
    later = threading.Timer(0.3, lambda: settings_file.write_text('{"theme": "dark"}', encoding="utf-8"))
    later.start()
    install.install_settings(tmp_path)
    later.join()
    assert json.loads(settings_file.read_text(encoding="utf-8"))["theme"] == "dark" and install.hooked(tmp_path)


def test_settings_being_replaced_are_read_again(tmp_path, settings_file, monkeypatch):
    """讀不到就當成沒有我們的 hook 的話，用了很久的人會被當成第一次裝。"""
    settings_file.write_text(json.dumps(stop_hook(ELSEWHERE)), encoding="utf-8-sig")
    real, busy = Path.open, [PermissionError()]

    def opened(self, *args, **kwargs):
        if busy and self == settings_file:
            raise busy.pop()
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", opened)
    assert install.hooked(tmp_path) and not busy


def test_a_failed_write_leaves_the_old_settings(tmp_path, settings_file, monkeypatch):
    settings_file.write_text('{"theme": "dark"}', encoding="utf-8")

    def full(*args, **kwargs):
        raise OSError("磁碟滿了")

    monkeypatch.setattr(state, "move", full)
    with pytest.raises(OSError, match="磁碟滿了"):
        install.install_settings(tmp_path)
    assert settings_file.read_text(encoding="utf-8") == '{"theme": "dark"}' and list(settings_file.parent.iterdir()) == [settings_file]


def test_every_change_keeps_its_own_copy_and_only_the_last_few_stay(tmp_path, settings_file):
    settings_file.write_text('{"theme": "dark"}', encoding="utf-8")
    others = [settings_file.with_name(f"settings.json.bak-{name}") for name in ("20260101120000", "我的")]
    for path in others:
        path.write_text("使用者或還原時留的", encoding="utf-8")
    install.change_settings(tmp_path, install.merge_hooks)
    install.change_settings(tmp_path, install.drop_hooks)  # 跟上一次在同一秒
    ours = [path for path in kept_copies(settings_file) if path not in others]
    assert len(ours) == 2 and ours[0].read_text(encoding="utf-8") == '{"theme": "dark"}'
    for _ in range(4):
        install.change_settings(tmp_path, install.merge_hooks)
        install.change_settings(tmp_path, install.drop_hooks)
    ours = [path for path in kept_copies(settings_file) if path not in others]
    assert len(ours) == install.BACKUPS and all(path.exists() for path in others)
    assert install._command("hook-scripts/stop_hook.py").replace('"', '\\"') in ours[-1].read_text(encoding="utf-8")  # 留下的是最近的


def test_a_linked_settings_file_stays_a_link_with_its_own_permissions(tmp_path, settings_file):
    real = tmp_path / "dotfiles.json"
    real.write_text('{"theme": "dark"}', encoding="utf-8")
    real.chmod(0o640)
    try:
        settings_file.symlink_to(real)
    except OSError:
        pytest.skip("這台 Windows 不能建檔案的符號連結")
    install.install_settings(tmp_path)
    assert settings_file.is_symlink() and "stop_hook.py" in real.read_text(encoding="utf-8")
    assert state.IS_WINDOWS or real.stat().st_mode & 0o777 == 0o640


@pytest.mark.parametrize("script", ["mac/install.sh", "windows/install.ps1"])
def test_the_install_scripts_say_every_step_to_turn_on_the_backup(script):
    content = (install.REPO.parent / script).read_bytes()
    assert content.startswith(b"\xef\xbb\xbf") == script.endswith(".ps1")  # 沒有 BOM 的話，Windows PowerShell 5.1 會把中文讀壞
    steps = [content.decode("utf-8").find(step) for step in ("gh auth login", " place'" if script.endswith(".ps1") else 'backupctl place"', "/assistant-speaker-for-c on 備份", "/assistant-speaker-for-c on 全域備份")]
    assert -1 not in steps and steps == sorted(steps)
