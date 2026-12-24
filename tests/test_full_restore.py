"""備份位置（自己的 GitHub）和一次拿回全部。GitHub 換成暫存資料夾裡的 bare repo，gh 換成假的腳本。"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import make_link, posix_shell

from assistant_arthur import backup, dashboard, features, full_restore, github, install, skills, state, voices
from assistant_arthur.modeling import characters, vault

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
    return subprocess.run(["git", *map(str, arguments)], check=True, capture_output=True, text=True).stdout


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
    """換一台電腦：家目錄和狀態資料夾都是新的，GitHub 是同一個。"""
    (tmp_path / name).mkdir()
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
        "Stop": [{"hooks": [{"type": "command", "command": f'"{home}/old/.venv/bin/python" "{home}/old/hooks/stop_hook.py" || true'}]}],
        "PermissionRequest": [{"hooks": [{"type": "command", "command": '"/Applications/assistant-arthur-desktop.app/x/assistant-arthur-desktop" --ask'}]}]}}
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
    assert (shown["login"], shown["found"], shown["create"], shown["place"]) == ("tester", [github.NAME], True, None)
    used_computer()
    done = github.connect()
    assert done == {"created": True, "owner": "tester", "repos": [github.NAME]}
    back_up()
    tree = git("--git-dir", hub / f"{github.NAME}.git", "ls-tree", "-r", "--name-only", "main")
    for part in (f"global_backup/{HERE}/claude/CLAUDE.md", f"global_backup/{HERE}/claude/skills/mine/SKILL.md", "characters/gold/character.p2lrt", f"settings/{HERE}/skill-categories.json"):
        assert part in tree  # 使用者的全域 gitignore 擋 CLAUDE.md，備份裡還是要有
    assert "7+tester@users.noreply.github.com" in git("--git-dir", hub / f"{github.NAME}.git", "log", "-1", "--format=%ae")

    move(tmp_path, monkeypatch, "new")
    install.install_settings(Path.home())
    assert github.status()["create"] is False and github.connect()["created"] is False
    before = {p for p in Path.home().rglob("*") if p.is_file()}
    shown = full_restore.preview()
    assert {p for p in Path.home().rglob("*") if p.is_file()} == before  # 只是列出來，不能寫入
    assert shown["characters"] == ["金髮"] and shown["settings"] and not shown["changed"]
    assert {"mine", "demo", "全域 CLAUDE.md", "Claude Code 的全域設定"} <= {item["name"] for item in shown["new"]}
    result = full_restore.run(True, [])
    claude = Path.home() / ".claude"
    assert (claude / "CLAUDE.md").read_text(encoding="utf-8") == "# 我的規則\n"
    assert state.IS_WINDOWS or (os.access(claude / "skills" / "mine" / "run.sh", os.X_OK) and not os.access(claude / "CLAUDE.md", os.X_OK))
    assert (claude / "projects" / backup._encode(state.codebase_dir() / "demo") / "memory" / "MEMORY.md").exists()
    settings = json.loads((claude / "settings.json").read_text(encoding="utf-8"))
    commands = [h["command"] for entries in settings["hooks"].values() for entry in entries for h in entry["hooks"]]
    assert settings["language"] == "繁體中文" and "python3 ~/.claude/hooks/guard.py" in commands
    assert not [c for c in commands if "/old/" in c or "assistant-arthur-desktop.app/x" in c]  # 不能指回備份那時的程式
    assert len([c for c in commands if "stop_hook.py" in c]) == 1 and install._command("hooks/stop_hook.py") in commands
    assert skills.category_of("mine") == ("我的", "常用") and state.speech_rate() == "+25%"
    assert "金髮" in result and "1 個 skill" in result
    again = full_restore.preview()
    assert not again["new"] and not again["changed"] and not again["characters"]


def test_what_is_already_here_stays_unless_it_was_ticked(hub):
    used_computer()
    github.connect()
    back_up()
    claude = Path.home() / ".claude"
    write(claude / "CLAUDE.md", "# 備份之後又改過\n")
    os.utime(claude / "CLAUDE.md", (time.time() + 60, time.time() + 60))
    (claude / "skills" / "mine" / "run.sh").unlink()
    shown = full_restore.preview()
    assert [(item["key"], item["newer"]) for item in shown["changed"]] == [("claude-md", True)]
    assert [item["name"] for item in shown["new"]] == ["mine"]
    full_restore.run(False, [])
    assert (claude / "CLAUDE.md").read_text(encoding="utf-8") == "# 備份之後又改過\n" and (claude / "skills" / "mine" / "run.sh").exists()
    full_restore.run(False, ["claude-md"])
    assert (claude / "CLAUDE.md").read_text(encoding="utf-8") == "# 我的規則\n"
    kept = list((state.state_dir() / "before-restore").rglob("CLAUDE.md"))
    assert [p.read_text(encoding="utf-8") for p in kept] == ["# 備份之後又改過\n"]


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
    full_restore.run(False, [])
    assert not list(elsewhere.iterdir())


@pytest.mark.parametrize("public", [False, True])
def test_the_two_repos_of_an_older_backup_are_kept(hub, public):
    """以前分成兩個 repo。放程式的那個變成公開之後，全域備份就不能再放進去。"""
    for name in (github.OLD_GLOBAL, github.OLD_CHARACTERS):
        git("init", "-q", "--bare", "-b", "main", hub / f"{name}.git")
    if public:
        (hub / f"{github.OLD_GLOBAL}.public").touch()
    assert github.status()["create"] is public
    done = github.connect()
    assert done["repos"] == [github.NAME if public else github.OLD_GLOBAL, github.OLD_CHARACTERS] and done["created"] is public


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
    assert skills.category_of("speak")[0] == "助教阿蛇"
    assert {p.name for p in (skills.REPO / "skills").iterdir() if (p / "SKILL.md").exists()} == {n for subs in skills.DEFAULT_CATEGORIES.values() for names in subs.values() for n in names}
