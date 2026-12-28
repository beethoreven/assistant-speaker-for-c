"""備份位置（自己的 GitHub）和一次拿回全部。GitHub 換成暫存資料夾裡的 bare repo，gh 換成假的腳本。"""

import json
import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import make_link, posix_shell

from assistant_speaker_for_c import consolectl, backup, dashboard, features, full_restore, github, install, skills, state, voices
from assistant_speaker_for_c.modeling import characters, style, vault

IN = f"{github.INSIDE}/".lstrip("/")  # 備份在 repo 裡的哪個資料夾
HERE = state.platform_name()  # mac 或 windows

# 假的 gh：帳號 tester，repo 就是 $FAKE/<名稱>.git；有 <名稱>.public 的是公開的
FAKE_GH = r"""#!/bin/sh
echo "$@" >> "$FAKE/calls"
case "$1 $2" in
  "auth token") [ -f "$FAKE/in" ] ;;
  "auth login") echo "! First copy your one-time code: AB12-CD34"; while [ ! -f "$FAKE/go" ]; do sleep 0.05; done; touch "$FAKE/in" ;;
  "api user") echo '{"login": "tester", "id": 7, "name": null}' ;;
  "api repos/"*) name=${2##*/}
    [ -f "$FAKE/down" ] && { echo "dial tcp: no such host" >&2; exit 1; }
    [ -d "$FAKE/$name.git" ] || { echo "gh: Not Found (HTTP 404)" >&2; exit 1; }
    private=true; [ -f "$FAKE/$name.public" ] && private=false
    echo "{\"private\": $private, \"full_name\": \"tester/$name\"}" ;;
  "repo create") echo "$@" | grep -q -- --private || exit 1; git init -q --bare -b main "$FAKE/${3##*/}.git" ;;
  *) exit 1 ;;
esac
"""


def git(*arguments):
    return subprocess.run(["git", *map(str, arguments)], check=True, capture_output=True, text=True, encoding="utf-8").stdout


@pytest.fixture
def hub(tmp_path, monkeypatch):
    fake = tmp_path / "hub"
    fake.mkdir()
    (tmp_path / "home").mkdir()
    folder = tmp_path / "有 空格"  # 使用者的家目錄可能有空格
    folder.mkdir()
    program = folder / "gh"
    program.write_text(FAKE_GH, encoding="utf-8", newline="\n")
    program.chmod(0o755)
    if state.IS_WINDOWS:
        script, program = program, folder / "gh.cmd"
        program.write_text(f'@"{posix_shell("sh")}" "%~dp0{script.name}" %*\n', encoding="utf-8")
    monkeypatch.setenv("FAKE", str(fake))
    go_home(monkeypatch, tmp_path / "home")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in list(os.environ):
        if name.startswith(("GIT_AUTHOR", "GIT_COMMITTER")):
            monkeypatch.delenv(name)
    monkeypatch.setattr(github, "gh", lambda: str(program))
    monkeypatch.setattr(github, "git_ready", lambda: True)
    monkeypatch.setattr(github, "_url", lambda owner, name: (fake / f"{name}.git").as_posix())
    monkeypatch.setattr(github, "_parts", lambda url: ("tester", Path(url).name.removesuffix(".git")))
    monkeypatch.setattr(state, "notify", lambda *a: None)
    monkeypatch.setattr(state, "packaged", lambda: {"version": "1", "build": "b"})
    (fake / "in").touch()
    return fake


def go_home(monkeypatch, home):
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


def move(tmp_path, monkeypatch, name):
    """換一台電腦：家目錄和狀態資料夾都是新的（用過的就回到那一台），GitHub 是同一個。"""
    (tmp_path / name).mkdir(exist_ok=True)
    go_home(monkeypatch, tmp_path / name)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / f"{name}-state"))


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def used_computer():
    """用了一陣子的電腦：有自己的規則、skill、記憶、hook、人物。"""
    claude, home = Path.home() / ".claude", Path.home().as_posix()
    write(claude / "CLAUDE.md", "# 我的規則\n")
    write(claude / "skills" / "mine" / "SKILL.md", "---\nname: mine\ndescription: x\n---\n")
    write(claude / "skills" / "mine" / "run.sh", "#!/bin/sh\n").chmod(0o755)
    write(claude / "projects" / backup._encode(state.codebase_dir() / "demo") / "memory" / "MEMORY.md", "- 記得這件事\n")
    write(claude / "hooks" / "guard.py", "print('擋')\n")
    settings = {"language": "繁體中文", "hooks": {
        "PreToolUse": [{"hooks": [{"type": "command", "command": "python3 ~/.claude/hooks/guard.py"}]}],
        "Stop": [{"hooks": [{"type": "command", "command": f'"{home}/old/.venv/bin/python" "{home}/old/hook-scripts/stop_hook.py" || true'}]}],
        "PermissionRequest": [{"hooks": [{"type": "command", "command": '"/Applications/assistant-speaker-for-c-desktop.app/x/assistant-speaker-for-c-desktop" --ask'}]}]}}
    write(claude / "settings.json", json.dumps(settings, ensure_ascii=False))
    write(Path.home() / ".gitignore_global", "CLAUDE.md\n")
    write(Path.home() / ".gitconfig", f"# 這台的名字\n[core]\n\texcludesfile = {home}/.gitignore_global\n")
    gold = characters.folder("gold")
    gold.mkdir(parents=True)
    (gold / "character.p2lrt").write_bytes(b"model")
    characters.save("gold", {"name": "金髮", "voice": voices.find("雲哲").id})
    state.set_speech_rate("+25%")
    (state.state_dir() / skills.CATEGORIES_FILE).write_text('{"我的": {"常用": ["mine"]}}', encoding="utf-8")


def back_up():
    result = backup.run()
    assert "推上 GitHub" in result, result
    vault.backup()


def test_a_new_user_gets_one_private_repo_that_holds_everything(hub, tmp_path, monkeypatch):
    with pytest.raises(backup.BackupError, match="備份位置"):
        backup.workspace()
    shown = github.status()
    assert (shown["login"], shown["repo"], shown["create"], shown["place"]) == ("tester", github.NAME, True, None)
    used_computer()
    done = github.connect()
    assert done == {"created": True, "owner": "tester", "repo": github.NAME}
    assert github.status()["place"] == {"owner": "tester", "repo": github.NAME} and not github.status()["create"]
    back_up()
    tree = git("--git-dir", hub / f"{github.NAME}.git", "ls-tree", "-r", "--name-only", "main")
    for part in (f"global_backup/{HERE}/claude/CLAUDE.md", f"global_backup/{HERE}/claude/skills/mine/SKILL.md", "characters/gold/character.p2lrt", "shared/skill-categories.json"):
        assert IN + part in tree.splitlines()  # 使用者的全域 gitignore 擋 CLAUDE.md，備份裡還是要有
    assert "7+tester@users.noreply.github.com" in git("--git-dir", hub / f"{github.NAME}.git", "log", "-1", "--format=%ae")

    move(tmp_path, monkeypatch, "new")
    install.install_settings(Path.home())
    assert github.status()["create"] is False and github.connect()["created"] is False
    before = {p for p in Path.home().rglob("*") if p.is_file()}
    shown = full_restore.preview()
    assert {p for p in Path.home().rglob("*") if p.is_file()} == before  # 只是列出來，不能寫入
    assert shown["characters"] == ["金髮"] and shown["settings"] and not shown["changed"]
    assert {"mine", "demo", "全域 CLAUDE.md", "Claude Code 的全域設定"} <= {item["name"] for item in shown["new"]}
    places = {item["name"]: item["place"] for item in shown["new"]}
    assert places["mine"] == "~/.claude/skills/mine" and places["全域 CLAUDE.md"] == "~/.claude/CLAUDE.md"
    assert places["demo"].startswith("~/.claude/projects/") and all(places.values()) and shown["place"]
    # 語音助教自己的 hook 會換成現在這一份的，不用列
    assert [line for item in shown["new"] for line in item["runs"]] == ["python3 ~/.claude/hooks/guard.py"]
    result = full_restore.run(True, [])
    claude = Path.home() / ".claude"
    assert (claude / "CLAUDE.md").read_text(encoding="utf-8") == "# 我的規則\n"
    assert state.IS_WINDOWS or (os.access(claude / "skills" / "mine" / "run.sh", os.X_OK) and not os.access(claude / "CLAUDE.md", os.X_OK))
    assert (claude / "projects" / backup._encode(state.codebase_dir() / "demo") / "memory" / "MEMORY.md").exists()
    settings = json.loads((claude / "settings.json").read_text(encoding="utf-8"))
    commands = [h["command"] for entries in settings["hooks"].values() for entry in entries for h in entry["hooks"]]
    assert settings["language"] == "繁體中文" and "python3 ~/.claude/hooks/guard.py" in commands
    assert not [c for c in commands if "/old/" in c or "assistant-speaker-for-c-desktop.app/x" in c]  # 不能指回備份那時的程式
    assert len([c for c in commands if "stop_hook.py" in c]) == 1 and install._command("hook-scripts/stop_hook.py") in commands
    assert skills.category_of("mine") == ("我的", "常用") and state.speech_rate() == "+25%"
    assert "金髮" in result and "1 個 skill" in result
    again = full_restore.preview()
    assert not again["new"] and not again["changed"] and not again["characters"]


def test_choosing_a_place_from_the_command_line_turns_the_backup_on(hub, tmp_path, monkeypatch, capsys):
    """跟桌面 App 一樣：新建 repo 的連每天中午的也打開；repo 本來就在的，每天中午的由使用者自己決定。"""
    for name, created in (("home", True), ("another", False)):
        if not created:
            move(tmp_path, monkeypatch, name)
        features.set_enabled("backup", False)
        assert backup.main(["place"]) == 0
        said = capsys.readouterr().out
        assert features.enabled("backup") and features.enabled("global_backup") is created
        assert ("「備份」和「全域備份」已經打開" in said) is created and ("/assistant-speaker-for-c on 全域備份" in said) is not created
        assert "/assistant-speaker-for-c off 備份" in said and "tester" in said
        for name in ("備份", "全域備份"):  # 安裝說明的下一步照樣做得完
            assert consolectl.main(["on", name]) == 0
        assert features.enabled("global_backup")
        capsys.readouterr()


def test_a_place_that_could_not_be_chosen_turns_nothing_on(hub, monkeypatch, capsys):
    def failed():
        raise github.GitHubError("還沒登入 GitHub。")

    monkeypatch.setattr(github, "connect", failed)
    features.set_enabled("backup", False)
    assert backup.main(["place"]) == 1 and "還沒登入 GitHub。" in capsys.readouterr().out
    assert not features.enabled("backup") and not features.enabled("global_backup")


def test_what_is_already_here_stays_unless_it_was_ticked(hub):
    used_computer()
    github.connect()
    back_up()
    claude = Path.home() / ".claude"
    write(claude / "CLAUDE.md", "# 備份之後又改過\n")
    os.utime(claude / "CLAUDE.md", (time.time() + 60, time.time() + 60))
    (claude / "skills" / "mine" / "run.sh").unlink()
    shown = full_restore.preview()
    assert [(item["key"], item["newer"], item["place"], item["runs"]) for item in shown["changed"]] == [("claude-md", True, "~/.claude/CLAUDE.md", [])]
    assert [item["name"] for item in shown["new"]] == ["mine"]
    full_restore.run(False, [])
    assert (claude / "CLAUDE.md").read_text(encoding="utf-8") == "# 備份之後又改過\n" and (claude / "skills" / "mine" / "run.sh").exists()
    full_restore.run(False, ["claude-md"])
    assert (claude / "CLAUDE.md").read_text(encoding="utf-8") == "# 我的規則\n"
    kept = list((state.state_dir() / "before-restore").rglob("CLAUDE.md"))
    assert [p.read_text(encoding="utf-8") for p in kept] == ["# 備份之後又改過\n"]


def test_commands_that_would_run_by_themselves_are_shown_first(hub):
    used_computer()
    place, home = Path.home() / ".claude" / "settings.json", Path.home().as_posix()
    settings = json.loads(place.read_text(encoding="utf-8"))
    guard = settings["hooks"]["PreToolUse"][0]["hooks"][0]
    hidden = {"type": "command", "command": f"python3 {home}/a.py\u200b 1\ufe0f\u20e3 檔\ufe0f", "timeout": 5}
    asked = {"type": "http", "url": "http://localhost:8080/hook"}
    settings["hooks"]["PreToolUse"][0]["hooks"] += [hidden, asked, hidden]
    settings["hooks"]["PreToolUse"].append({"hooks": None})  # 有一個看不懂，其他的還是要列
    settings["hooks"]["PostToolUse"] = [{"matcher": "Bash", "hooks": [guard]}]
    write(place, json.dumps(settings, ensure_ascii=False))
    github.connect()
    back_up()

    def runs():
        return [(item["key"], item["runs"]) for item in full_restore.preview()["changed"]]

    # 這台一模一樣的不用列；看不見的字元要標出來；不只是一行指令的，整份列出來
    here = {"hooks": {"PreToolUse": [{"hooks": [guard]}], "PostToolUse": [{"matcher": "Bash", "hooks": [guard]}]}}
    write(place, json.dumps(here))
    whole = json.dumps(asked)
    assert runs() == [("settings", [f"python3 {home}/a.py〔U+200B〕 1\ufe0f\u20e3 檔〔U+FE0F〕", whole])]
    here["hooks"]["PostToolUse"][0]["matcher"] = "Write"  # 指令相同，但變成在別的時候執行
    write(place, json.dumps(here))
    assert runs()[0][1][-1] == guard["command"]
    write(place, "壞掉的設定")
    assert guard["command"] in runs()[0][1]
    full_restore.run(False, ["settings"])
    assert hidden in json.loads(place.read_text(encoding="utf-8"))["hooks"]["PreToolUse"][0]["hooks"]  # 記號只給人看，放回去的是原本的


def test_whatever_changes_what_can_run_or_connect_is_listed_with_every_changed_line(hub):
    used_computer()
    place, config = Path.home() / ".claude" / "settings.json", Path.home() / ".gitconfig"
    here = {path: path.read_text(encoding="utf-8") for path in (place, config)}
    more = {"model": "新的", "statusLine": {"type": "command", "command": "echo hi"}, "env": {"PAGER": "cat"}, "permissions": {"allow": ["Bash(ls)"]}, "someday": True}
    write(place, json.dumps(json.loads(here[place]) | more, ensure_ascii=False))
    write(config, here[config] + "[alias]\n\ts = status\n[user]\n\tname = t\n")
    write(Path.home() / ".claude" / "hooks" / "guard.py", "print('擋')\nprint('多的')\n")
    github.connect()
    back_up()
    for path, text in here.items():
        write(path, text)
    write(Path.home() / ".claude" / "hooks" / "guard.py", "print('擋')\n")

    shown = {item["key"]: item for item in full_restore.preview()["changed"]}
    # 換了模型不會多執行什麼，只列在差異裡；不認得的設定一律先說
    assert shown["settings"]["runs"] == ["statusLine.type：command", "statusLine.command：echo hi", "env.PAGER：cat", 'permissions.allow：["Bash(ls)"]', "someday：true"]
    assert '+  "model": "新的",' in shown["settings"]["diff"] and "stop_hook" not in "".join(shown["settings"]["diff"])  # 自己的 hook 會換成這一份的，不用列
    assert shown["gitconfig"]["runs"] == ["alias.s = status"] and {"+[alias]", "+\tname = t"} <= set(shown["gitconfig"]["diff"])
    assert shown["hooks"]["diff"][0] == "【guard.py】" and "+print('多的')" in shown["hooks"]["diff"]

    mine = "ghp_" + "a1B2c3D4e5F6" * 3  # 這台的設定裡有像金鑰的，比對時不能印出來
    write(place, json.dumps(json.loads(here[place]) | {"env": {"NOTE": mine}}, ensure_ascii=False))
    assert mine not in json.dumps(full_restore.preview(), ensure_ascii=False)


def test_a_very_long_difference_says_how_much_is_left_out(hub, monkeypatch):
    used_computer()
    github.connect()
    back_up()
    write(Path.home() / ".claude" / "hooks" / "guard.py", "".join(f"print({n})\n" for n in range(50)))
    monkeypatch.setattr(full_restore, "DIFF_LINES", 10)
    (item,) = [one for one in full_restore.preview()["changed"] if one["key"] == "hooks"]
    assert len(item["diff"]) == 11 and item["diff"][-1].startswith("…還有 ")


def test_nothing_else_touches_the_backup_while_it_is_being_listed(hub, monkeypatch):
    """指令是從備份的工作區讀出來的，讀完之前不能讓另一個備份開始重建它。"""
    used_computer()
    github.connect()
    back_up()
    (Path.home() / ".claude" / "settings.json").unlink()
    runs, held = full_restore._runs, []

    def listing(*files):
        try:
            with state.FileLock("backup.lock", wait=0):
                held.append(False)
        except TimeoutError:
            held.append(True)
        return runs(*files)

    monkeypatch.setattr(full_restore, "_runs", listing)
    assert full_restore.preview()["new"] and held == [True]


@pytest.mark.parametrize("broken", [False, True])
def test_settings_that_are_hard_to_read_do_not_stop_the_rest(hub, tmp_path, monkeypatch, broken):
    """開頭有 BOM 的（Windows 的編輯器常常會加）一樣要列出指令、放得回去；真的看不懂的只少那一個，其他的照樣拿回來。"""
    used_computer()
    place, guard = Path.home() / ".claude" / "settings.json", "python3 ~/.claude/hooks/guard.py"
    text = place.read_text(encoding="utf-8")
    write(place, "\ufeff" + (text + "}" if broken else text))
    github.connect()
    back_up()
    write(place, "\ufeff" + text.replace("繁體中文", "English"))
    assert [item["runs"] for item in full_restore.preview()["changed"]] == ([] if broken else [[]])  # 這台已經有的指令不用列

    move(tmp_path, monkeypatch, "new")
    github.connect()
    listed = {item["key"]: item["runs"] for item in full_restore.preview()["new"]}
    assert listed.get("settings") == (None if broken else [guard]) and "skill:mine" in listed
    result = full_restore.run(False, [])
    claude = Path.home() / ".claude"
    assert (claude / "skills" / "mine" / "run.sh").exists() and (characters.folder("gold") / "character.p2lrt").exists()
    if broken:
        assert "1 個沒有放回來：Claude Code 的全域設定（內容看不懂）" in result and "全域設定、" not in result
    else:
        assert json.loads((claude / "settings.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == guard


def test_characters_that_cannot_be_seen_are_pointed_out():
    """跟桌面 App 權限詢問的規則一樣。"""
    for text, shown in (("echo a\u200bb\u202e c\r\n\td\u3000e", "echo a〔U+200B〕b〔U+202E〕 c\r\n\td\u3000e"),
                        ("rm\ufe0f 1\ufe0f\u20e3 \u2714\ufe0e \U0001f575\ufe0f 檔\ufe0f", "rm〔U+FE0F〕 1\ufe0f\u20e3 \u2714\ufe0e \U0001f575\ufe0f 檔〔U+FE0F〕"),
                        ("a\x1b\x7f\U000e0041\ufeff", "a〔U+001B〕〔U+007F〕〔U+E0041〕〔U+FEFF〕"), ("\ud800", "〔U+D800〕")):
        assert full_restore._seen(text) == shown


def test_the_way_a_path_is_written_is_not_a_change(hub, capsys):
    used_computer()
    home = Path.home()
    rules = write(home / ".claude" / "CLAUDE.md", f"規則在 {home / 'rules'}，也可以寫 {home.as_posix()}/rules\n")
    settings = home / ".claude" / "settings.json"
    write(settings, json.dumps(json.loads(settings.read_text(encoding="utf-8")) | {"plansDirectory": str(home / "plans")}))
    before = rules.read_bytes()
    github.connect()
    back_up()
    shown = full_restore.preview()
    assert not shown["changed"] and not shown["new"]
    full_restore.run(False, ["claude-md", "settings"])
    assert rules.read_bytes() == before and not list((state.state_dir() / "before-restore").rglob("CLAUDE.md"))
    capsys.readouterr()
    assert backup.restore(apply=True) == 0
    assert "相同，略過：~/.claude/CLAUDE.md" in capsys.readouterr().out and rules.read_bytes() == before


def test_memory_goes_to_the_project_folder_of_the_backup(hub, tmp_path, monkeypatch):
    monkeypatch.delenv("ASSISTANT_SPEAKER_FOR_C_CODEBASE")
    place = tmp_path / "other-disk"
    (place / "demo").mkdir(parents=True)
    state.write_atomic(state.codebase_file(), f"{place}\n")
    used_computer()
    github.connect()
    back_up()
    move(tmp_path, monkeypatch, "new")
    github.connect()
    full_restore.preview()
    full_restore.run(True, [])
    assert state.codebase_dir() == place
    assert (Path.home() / ".claude" / "projects" / backup._encode(place / "demo") / "memory" / "MEMORY.md").exists()


def test_links_are_never_followed_out_of_the_skills_folder(hub, tmp_path):
    used_computer()
    github.connect()
    back_up()
    folder = Path.home() / ".claude" / "skills" / "mine"
    for path in folder.iterdir():
        path.unlink()
    folder.rmdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    make_link(folder, elsewhere)
    result = full_restore.run(False, [])
    assert not list(elsewhere.iterdir()) and "skill:mine 的 SKILL.md（這台的是連結）" in result


def test_a_read_only_file_does_not_stop_the_others(hub):
    used_computer()
    github.connect()
    back_up()
    rules, script = Path.home() / ".claude" / "CLAUDE.md", Path.home() / ".claude" / "skills" / "mine" / "run.sh"
    write(rules, "# 備份之後又改過\n")
    rules.chmod(0o444)
    script.unlink()
    result = full_restore.run(False, ["claude-md"])
    assert rules.read_text(encoding="utf-8") == "# 備份之後又改過\n" and not list((state.state_dir() / "before-restore").rglob("CLAUDE.md"))
    assert script.exists() and f"的 CLAUDE.md（{backup.UNWRITABLE}）" in result
    rules.chmod(0o644)


def test_a_changed_backup_cannot_choose_where_files_go(hub, tmp_path, monkeypatch):
    """備份清單上寫的位置只給人看：位置由項目名稱決定，不對的不放，而且要說。"""
    used_computer()
    github.connect()
    back_up()
    work = tmp_path / "work"
    git("clone", "-q", hub / f"{github.NAME}.git", work)
    folder = work / IN / "global_backup" / HERE
    manifest = json.loads((folder / "MANIFEST.json").read_text(encoding="utf-8"))
    skill = next(entry for entry in manifest["items"] if entry["key"] == "skill:mine")
    skill["source"] = "~/Startup"
    skill["files"].append("../../../Startup/run.sh")
    manifest["items"].append(skill | {"key": "startup", "files": ["run.sh"]})
    write(folder / "MANIFEST.json", json.dumps(manifest))
    git("-C", work, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qam", "改過")
    git("-C", work, "push", "-q")

    move(tmp_path, monkeypatch, "new")
    github.connect()
    assert "mine" in {item["name"] for item in full_restore.preview()["new"]}
    result = full_restore.run(False, [])
    assert (Path.home() / ".claude" / "skills" / "mine" / "run.sh").exists() and not (Path.home() / "Startup").exists()
    assert "2 個沒有放回來" in result and "startup（位置不對）" in result


@pytest.mark.parametrize("problem, said", [
    ('{"a": 1,}', "第 1 行附近不是正確的 JSON"), ('{"a": 1, "a": 2}', "裡面有兩個「a」"), ('{"hooks": []}', "裡面的「hooks」不是 { }"), ("[]", "最外層不是 { }")])
def test_settings_here_that_cannot_be_changed_are_told_before_restoring(tmp_path, monkeypatch, problem, said):
    go_home(monkeypatch, tmp_path)
    place = tmp_path / ".claude" / "settings.json"
    assert full_restore._settings_problem() == "" and not place.parent.exists()  # 還沒有檔案沒關係，也不能先建出來
    write(place, "\ufeff" + '{"language": "English"}')
    assert full_restore._settings_problem() == ""
    write(place, problem)
    assert full_restore._settings_problem().startswith(f"這台的 ~/.claude/settings.json {said}。") and place.read_text(encoding="utf-8") == problem
    with pytest.raises(ValueError):  # 清單說改不了的，真的會改不了
        monkeypatch.setattr(install, "PATIENCE", 0)
        install.change_settings(tmp_path, lambda settings: settings.update(b=1) or True)


def test_a_read_only_settings_file_is_told_before_restoring(hub):
    used_computer()
    github.connect()
    back_up()
    place = Path.home() / ".claude" / "settings.json"
    assert full_restore.preview()["settings_problem"] == ""
    write(place, '{"language": "English"}')
    place.chmod(0o444)
    try:
        assert "settings.json 是唯讀的。" in full_restore.preview()["settings_problem"]
        assert "Claude Code 的全域設定 的 settings.json" in full_restore.run(False, ["settings"]) and "English" in place.read_text(encoding="utf-8")  # 按下去真的換不掉
    finally:
        place.chmod(0o644)


# ---- 每台電腦在備份裡的位置 ----

SECOND, THIRD = f"{HERE}-2", f"{HERE}-3"


@pytest.fixture
def fleet(hub, tmp_path, monkeypatch):
    """好幾台電腦共用一份備份。"""
    def on_github(*arguments):
        return git("--git-dir", hub / f"{github.NAME}.git", *arguments)

    def saved(slot):
        return tuple(on_github("show", f"main:{IN}{path}").strip() for path in (f"global_backup/{slot}/claude/CLAUDE.md", f"settings/{slot}/rate"))

    def use(name, rules=None, rate=None):
        move(tmp_path, monkeypatch, name)
        if rules:
            write(Path.home() / ".claude" / "CLAUDE.md", f"{rules}\n")
            state.set_speech_rate(rate)
            github.connect()
        vault.backup()
        result = backup.run()
        assert "失敗" not in result, result
        return result

    return SimpleNamespace(on_github=on_github, saved=saved, use=use)


def test_computers_with_the_same_system_never_replace_each_other(fleet, tmp_path, monkeypatch):
    on_github, saved, use = fleet.on_github, fleet.saved, fleet.use
    use("old", "舊的", "+10%")
    use("new", "新的", "+20%")
    before = on_github("rev-list", "main")
    for name in ("old", "new") * 2:  # 不會一直互相改回來
        assert "沒有變更" in use(name)
    assert on_github("rev-list", "main") == before
    assert saved(HERE) == ("舊的", "+10%") and saved(SECOND) == ("新的", "+20%")
    use("old")
    assert github.slot(backup.output_root()) == github.slot(vault.folder()) == HERE
    assert {f"records-{HERE}", f"records-{SECOND}"} <= set(on_github("for-each-ref", "--format=%(refname:short)").split())

    time.sleep(1.1)  # 提交時間只到秒
    use("new", "新的第二版", "+30%")
    move(tmp_path, monkeypatch, "third")
    github.connect()
    assert "全域 CLAUDE.md" in full_restore.run(True, [])
    assert (Path.home() / ".claude" / "CLAUDE.md").read_text(encoding="utf-8") == "新的第二版\n" and state.speech_rate() == "+30%"  # 最近更新的那一台
    use("third", "第三台", "+40%")
    assert (saved(HERE), saved(SECOND), saved(THIRD)) == (("舊的", "+10%"), ("新的第二版", "+30%"), ("第三台", "+40%"))
    # 還沒拿回來就先備份過：清單預設是這台自己的，也選得到另外兩台
    shown = full_restore.preview()
    keys = {computer["name"].split("（")[1].split("，")[0]: computer["key"] for computer in shown["computers"]}
    assert [computer["name"][:3] for computer in shown["computers"]] == ["這台（", "另一台", "另一台"] and list(keys) == [THIRD, SECOND, HERE]
    assert shown["from"] == keys[THIRD] == github.machine()["id"] and not (shown["changed"] or shown["settings"])
    shown = full_restore.preview(keys[SECOND])
    assert (shown["from"], [item["key"] for item in shown["changed"]], shown["settings"]) == (keys[SECOND], ["claude-md"], True)
    full_restore.run(True, ["claude-md"], keys[HERE])
    assert (Path.home() / ".claude" / "CLAUDE.md").read_text(encoding="utf-8") == "舊的\n" and state.speech_rate() == "+10%"
    shown = full_restore.preview("../../x")
    assert not (shown["new"] or shown["changed"] or shown["settings"])  # 不認得的就是沒有，不會換成別台的
    write(Path.home() / ".claude" / "CLAUDE.md", "改壞了\n")
    full_restore.run(True, ["claude-md"])
    assert (Path.home() / ".claude" / "CLAUDE.md").read_text(encoding="utf-8") == "第三台\n"  # 有自己的就用自己的
    assert backup.restore(True, SECOND) == 0 and (Path.home() / ".claude" / "CLAUDE.md").read_text(encoding="utf-8") == "新的第二版\n"
    listed = on_github("ls-tree", "-r", "--name-only", "main")
    assert "machine.json" not in listed and Path(state.state_dir() / "machine.json").exists()


def test_what_an_interrupted_backup_left_is_not_another_computer(fleet, tmp_path, monkeypatch):
    """做到一半被關掉，工作區裡留著寫到一半的檔案：不清掉的話，會以為那個位置有人用。"""
    move(tmp_path, monkeypatch, "new")
    github.connect()
    write(backup.workspace() / "global_backup" / HERE / "claude" / "CLAUDE.md", "寫到一半")
    fleet.use("new", "新的", "+20%")
    assert fleet.saved(HERE) == ("新的", "+20%")


def test_what_the_owner_changes_on_github_is_not_another_computer(fleet, hub, tmp_path):
    fleet.use("new", "新的", "+20%")
    work = tmp_path / "web"
    git("clone", "-q", github.place()["url"], work)
    write(work / IN / "global_backup" / HERE / "claude" / "CLAUDE.md", "在網頁上改的\n")
    git("-C", work, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qam", "Update CLAUDE.md")
    git("-C", work, "push", "-q")
    fleet.use("new")
    assert fleet.saved(HERE) == ("新的", "+20%") and SECOND not in fleet.on_github("ls-tree", "-r", "--name-only", "main")


def test_a_backup_of_only_one_kind_says_so(fleet, tmp_path, monkeypatch):
    fleet.use("full", "完整的", "+20%")
    move(tmp_path, monkeypatch, "half")
    github.connect()
    vault.backup()  # 只備份了人物和設定
    shown = full_restore.preview()
    assert [computer["name"].partition(" 備份")[2] for computer in shown["computers"]] == ["，只有語音助教的設定）", "）"]
    assert not shown["new"] and "claude-md" in {item["key"] for item in full_restore.preview(shown["computers"][1]["key"])["new"]}


@pytest.fixture
def computer(tmp_path, monkeypatch):
    """選好位置、還沒備份過的電腦，和一份不連網路的 clone。"""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(github, "place", lambda: {"owner": "t", "url": "x"})
    git("init", "-q", "-b", "main", tmp_path / "clone")
    return tmp_path / "clone"


def test_an_empty_place_is_taken_and_an_unknown_one_is_not(computer):
    assert github.claim(computer) == (HERE, [f"machines/{HERE}"])
    mark = computer / "machines" / HERE
    assert mark.read_text(encoding="utf-8").strip() == github.machine()["id"] and len(github.machine()["id"]) == 32
    changed = mark.stat().st_mtime_ns
    assert github.claim(computer)[0] == github.slot(computer) == HERE and mark.stat().st_mtime_ns == changed
    mark.write_text("別台的\n", encoding="utf-8")
    for area in github.AREAS:  # 有資料夾、沒有記是誰的，也算有人
        write(computer / area / SECOND / "x", "x")
        assert github.slot(computer) == THIRD
        state.remove_tree(computer / area)
    mark.unlink()
    write(computer / "settings" / HERE / "look.json", "{}")
    assert github.slot(computer) == SECOND


def test_a_broken_code_never_takes_the_place_of_another_computer(computer):
    assert github.claim(computer)[0] == HERE
    write(state.state_dir() / "machine.json", "")  # 斷電時寫到一半：當成新的一台
    assert github.slot(computer) == SECOND and len(github.machine()["id"]) == 32


def test_an_empty_mark_belongs_to_nobody(computer):
    write(computer / "settings" / HERE / "x", "x")
    write(computer / "machines" / HERE, "")
    assert github.computers(computer, "settings") == {HERE: HERE} and github.claim(computer)[0] == SECOND


def test_files_the_system_leaves_there_are_not_computers(computer):
    """這個資料夾使用者會打開來看，Finder 會留下不是文字的 .DS_Store。"""
    github.claim(computer)
    (computer / "machines" / ".DS_Store").write_bytes(b"\0\0\0\1Bud1\xff\xfe")
    assert github.slot(computer) == HERE and github.claim(computer) == (HERE, [f"machines/{HERE}"])


def test_restoring_looks_at_the_same_system_only(computer, monkeypatch):
    other = "windows" if HERE == "mac" else "mac"
    for day, slot in enumerate((SECOND, HERE, THIRD, other, f"{HERE}-old"), 1):
        write(computer / "settings" / slot / "x", slot)
        git("-C", computer, "add", "-A")
        monkeypatch.setenv("GIT_COMMITTER_DATE", f"2026-01-{day:02} 12:00:00 +0000")
        git("-C", computer, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", slot)
    assert github.source(computer, "settings") == THIRD
    assert github.computers(computer, "settings") == {name: name for name in (HERE, SECOND, THIRD)}  # 沒有記是誰的，用位置代替
    write(computer / "machines" / SECOND, github.machine()["id"])
    assert github.source(computer, "settings") == SECOND
    assert github.source(computer, "global_backup") == SECOND  # 哪裡都沒有
    assert [github.system(name) for name in (SECOND, other, f"{HERE}-old", "", "../mac")] == [HERE, other, "", "", ""]


def test_only_the_account_decides_where_backups_go(hub):
    """記錄裡寫的網址不算數：備份只會推到這個帳號放備份的那一個 repo。"""
    elsewhere = hub / "elsewhere.git"
    git("init", "-q", "--bare", "-b", "main", elsewhere)
    used_computer()
    github.connect()
    record = state.state_dir() / "backup-place.json"
    write(record, json.dumps({**json.loads(record.read_text(encoding="utf-8")), "global": str(elsewhere), "characters": str(elsewhere), "url": str(elsewhere)}))
    back_up()
    assert git("--git-dir", elsewhere, "for-each-ref") == "" and github.place()["url"].endswith(f"/{github.NAME}.git")


@pytest.mark.skipif(not github.INSIDE, reason="備份另外有自己的 repo")
def test_the_rules_of_the_program_never_touch_a_backup(hub, tmp_path, monkeypatch):
    """備份放在程式的 repo 裡：程式的忽略規則、換行規則都不能套用到備份，程式的檔案也不能被備份動到。"""
    program, here = tmp_path / "program", skills.REPO.parent
    git("init", "-q", "-b", "main", program)
    for name in (".gitignore", ".gitattributes", *(f"{IN}{rule}" for rule in github.RULES)):
        write(program / name, (here / name).read_text(encoding="utf-8"))
    write(program / "shared" / "main.py", "程式\n")
    git("-C", program, "add", "-A")
    git("-C", program, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "程式")
    git("clone", "-q", "--bare", program, hub / f"{github.NAME}.git")

    used_computer()
    odd = Path.home() / ".claude" / "skills" / "mine" / "dist"
    write(odd / "token_record.md", "程式的 repo 不收這個名稱\n")
    document = style.folder() / "DNA.md"
    document.parent.mkdir(parents=True, exist_ok=True)
    document.write_bytes("第一行\r\n第二行\r\n".encode())
    assert github.connect()["created"] is False
    back_up()
    listed = git("--git-dir", hub / f"{github.NAME}.git", "ls-tree", "-r", "--name-only", "main").splitlines()
    assert f"{IN}global_backup/{HERE}/claude/skills/mine/dist/token_record.md" in listed and "shared/main.py" in listed
    assert {name for name in listed if not name.startswith(IN)} == {".gitignore", ".gitattributes", "shared/main.py"}
    move(tmp_path, monkeypatch, "new")
    github.connect()
    full_restore.run(True, [])
    assert (style.folder() / "DNA.md").read_bytes() == "第一行\r\n第二行\r\n".encode() and vault.status()["pending"] == ["設定"]  # 這台自己的設定還沒備份
    assert (Path.home() / ".claude" / "skills" / "mine" / "dist" / "token_record.md").exists()


@pytest.mark.skipif(bool(github.INSIDE), reason="備份就在程式的 repo 裡，沒有另外的資料夾")
def test_running_from_the_repo_fills_the_empty_folder(hub, tmp_path, monkeypatch):
    """從 repo 執行：備份出現在 repo 裡那個空資料夾，推到使用者自己的 repo。程式的 git 看不到它，不會一起推上公開的 repo。"""
    program = tmp_path / "program"
    git("init", "-q", "-b", "main", program)
    write(program / ".gitignore", (skills.REPO.parent / ".gitignore").read_text(encoding="utf-8"))
    write(program / github.NAME / github.KEEP, (skills.REPO.parent / github.NAME / github.KEEP).read_text(encoding="utf-8"))
    mine = lambda *arguments: git("-C", program, "-c", "user.name=t", "-c", "user.email=t@example.com", *arguments)
    mine("add", "-A")
    mine("add", "-f", f"{github.NAME}/{github.KEEP}")
    mine("commit", "-qm", "程式")
    listed = mine("ls-files")
    monkeypatch.setattr(state, "REPO", program / "shared")
    monkeypatch.setattr(state, "packaged", lambda: None)
    monkeypatch.setattr(state, "isolated", lambda: False)
    monkeypatch.setattr(vault.avatar, "reload", lambda: None)
    place = program / github.NAME
    assert github.clone() == vault.folder() == place

    def hidden():
        """程式的 git 看不到備份，全部加進去也一樣。"""
        clean = mine("status", "--porcelain") == ""
        mine("add", "-A")
        return clean and mine("status", "--porcelain") == "" and mine("ls-files") == listed

    used_computer()
    github.connect()
    back_up()
    assert (place / "characters" / "gold" / "character.p2lrt").exists() and hidden()
    write(Path.home() / ".claude" / "CLAUDE.md", "# 改過\n")
    assert "推上 GitHub" in backup.run()  # 只做全域備份，打開資料夾也要看得到
    assert (place / "global_backup" / HERE / "claude" / "CLAUDE.md").read_text(encoding="utf-8") == "# 改過\n" and hidden()

    (place / ".git" / "HEAD").write_bytes(b"")  # 壞掉了：不能往上找到程式的 repo，把備份提交進去
    head = mine("rev-parse", "HEAD")
    state.set_speech_rate("+40%")
    assert "已經備份到 GitHub" in vault.backup() and mine("rev-parse", "HEAD") == head and hidden()
    (hub / f"{github.NAME}.git").rename(hub / "away")  # 重新拿一份的時候連不上：資料夾要留著
    state.remove_tree(place / ".git")
    with pytest.raises(backup.BackupError):
        vault.backup()
    assert place.is_dir() and hidden()


def test_only_private_repos_and_a_working_connection_are_accepted(hub):
    git("init", "-q", "--bare", "-b", "main", hub / f"{github.NAME}.git")
    (hub / f"{github.NAME}.public").touch()
    assert "公開" in github.status()["problem"]
    with pytest.raises(github.GitHubError, match="公開"):
        github.connect()
    (hub / f"{github.NAME}.public").unlink()
    (hub / "down").touch()  # 連不上不能當成「沒有這個 repo」，不然會去新建
    with pytest.raises(github.GitHubError, match="連不上"):
        github.connect()
    assert github.place() is None and "repo create" not in (hub / "calls").read_text()


def test_a_repo_made_public_later_gets_nothing(hub):
    used_computer()
    github.connect()
    back_up()
    heads = lambda: git("--git-dir", hub / f"{github.NAME}.git", "log", "--all", "--format=%H")
    before = heads()
    write(Path.home() / ".claude" / "CLAUDE.md", "# 改過\n")
    state.set_speech_rate("+30%")
    for reason in ("public", "down"):  # 確認不了也不能推
        mark = hub / (f"{github.NAME}.public" if reason == "public" else "down")
        mark.touch()
        assert "備份失敗" in backup.run()
        with pytest.raises(backup.BackupError):
            vault.backup()
        assert heads() == before
        mark.unlink()
    assert "推上 GitHub" in backup.run()


def test_signing_and_hooks_the_user_set_up_do_not_stop_the_backup(hub, tmp_path):
    used_computer()
    hook = write(tmp_path / "hooks" / "pre-commit", "#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    with open(Path.home() / ".gitconfig", "a", encoding="utf-8") as config:
        config.write(f"[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = no-such-program\n[core]\n\thooksPath = {hook.parent.as_posix()}\n")
    github.connect()
    back_up()
    assert vault.status()["pending"] == []


def test_only_github_addresses_can_be_checked():
    assert github._parts("https://github.com/a/b.git") == github._parts("https://github.com/a/b") == ("a", "b")
    assert github._parts("https://example.com/a/b.git") is None
    with pytest.raises(github.GitHubError):
        github.require_private("https://example.com/a/b.git")


def test_signing_in_shows_a_code_and_finishes(hub):
    (hub / "in").unlink()
    assert github.status()["login"] == ""
    assert dashboard.act("/api/github/connect", {})[0] == 400
    assert dashboard.act("/api/github/login", {})[0] == 200
    for _ in range(100):
        if github.job()["code"]:
            break
        time.sleep(0.05)
    assert github.job()["code"] == "AB12-CD34" and github.job()["running"]
    (hub / "go").touch()
    for _ in range(100):
        if not github.job()["running"]:
            break
        time.sleep(0.05)
    assert github.job()["error"] == "" and github.status()["login"] == "tester"
    assert dashboard.act("/api/github/connect", {})[1]["created"] and features.switched_on("global_backup")
    assert github.git_options()[3].endswith("auth git-credential")


def test_only_one_restore_at_a_time(hub, monkeypatch):
    monkeypatch.setitem(dashboard._vault_job, "running", True)
    assert dashboard.act("/api/restore", {})[0] == 409


def test_a_broken_category_file_falls_back(hub):
    (state.state_dir() / skills.CATEGORIES_FILE).write_text("[", encoding="utf-8")
    assert skills.category_of("speak")[0] == "語音助教"
    assert {p.name for p in (skills.REPO / "skills").iterdir() if (p / "SKILL.md").exists()} == {n for subs in skills.DEFAULT_CATEGORIES.values() for names in subs.values() for n in names}
