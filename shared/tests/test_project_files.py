"""專案的 hook、沒有用 git 的專案整個備份、還原，和「要自己重做的」清單。GitHub 換成本機的 bare repo。"""

import json
import os
import shutil
import subprocess

import pytest
from test_backup import PLAT, connect, home, pushed  # noqa: F401（fixture）

from assistant_speaker_for_c import backup, full_restore, github, project_files, project_restore, redo, state
from assistant_speaker_for_c.modeling import vault

PICTURE = bytes(range(256)) * 40  # 不是文字檔
HOOK = f"{backup.PROJECT_HOOKS}/format.sh"
MOUNT = backup.PROJECT_FILES[3]  # 掛 hook 的設定檔


def put(folder, files):
    for name, content in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())


def contents(folder):
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


@pytest.fixture
def film(home, pushed):  # noqa: F811
    """沒有用 git 的專案：有圖、有程式、有中文檔名、有可以重新安裝的。"""
    project = home / "Codebase" / "film"
    put(project, {"第一集/封面 圖.png": PICTURE, "第一集/build.sh": "#!/bin/sh\necho 好\n", "CLAUDE.md": "# 影片\n", "第一集/CLAUDE.md": "範本\n", HOOK: "#!/bin/sh\n", "空的.txt": "",
                  MOUNT: json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo 專案的"}]}]}}),
                  "node_modules/a/index.js": "可以重裝", "環境/pyvenv.cfg": "home = /", "環境/lib.py": "可以重裝"})
    (project / "第一集/build.sh").chmod(0o755)
    (project / HOOK).chmod(0o755)
    return project


def again(project):
    return backup.project_backup(project)


def test_a_project_without_git_comes_back_whole(home, pushed, film):  # noqa: F811
    said = again(film)
    assert "整個資料夾也備份了" in said and "失敗" not in said
    wanted = {name: content for name, content in contents(film).items() if not name.startswith(("node_modules", "環境"))}
    assert backup.project_changes("film") == {"name": "film", "state": "same", "files": []}
    shutil.rmtree(film)
    assert backup.project_changes("film")["state"] == "gone"
    assert project_restore.main(["film"]) == 0 and not film.exists()  # 預覽不寫入
    assert project_restore.main(["film", "--apply"]) == 0
    assert contents(film) == wanted
    assert state.IS_WINDOWS or (os.access(film / "第一集/build.sh", os.X_OK) and os.access(film / HOOK, os.X_OK) and not os.access(film / "CLAUDE.md", os.X_OK))


def test_the_files_are_not_in_any_branch(home, pushed, film, tmp_path):  # noqa: F811
    """放在分支上的話，每一份 clone 都會跟著下載整個專案。"""
    again(film)
    subprocess.run(["git", "clone", "-q", pushed.as_uri(), str(tmp_path / "other")], check=True)
    assert subprocess.run(["git", "-C", str(tmp_path / "other"), "cat-file", "-e", backup.confirm.blob(PICTURE)], capture_output=True).returncode != 0
    assert project_files.ref(PLAT, "film") in subprocess.run(["git", "ls-remote", str(pushed)], capture_output=True, text=True).stdout


def test_only_what_changed_is_sent_and_deleted_files_go_away(home, pushed, film, monkeypatch):  # noqa: F811
    again(film)
    sent, real = [], project_files._send
    monkeypatch.setattr(project_files, "_send", lambda store, url, name, goal, fresh: sent.append(sorted(fresh)) or real(store, url, name, goal, fresh))
    assert "沒有變更" in again(film) and sent == []
    (film / "新的.txt").write_text("多的", encoding="utf-8")
    (film / "空的.txt").unlink()
    assert backup.project_changes("film")["files"] == ["新的.txt", "空的.txt"]
    again(film)
    assert sent == [["新的.txt"]]
    (film / "新的.txt").unlink()
    again(film)
    assert sent[1:] == [[]] and "新的.txt" not in project_files.listing(backup.output_root() / backup.project_dir() / "film")["files"]


def test_an_interrupted_upload_goes_on_from_where_it_stopped(home, pushed, film, monkeypatch):  # noqa: F811
    monkeypatch.setattr(project_files, "BATCH", 1)  # 一次一個檔案
    sent, real = [], project_files._send

    def send(store, url, name, goal, fresh):
        if len(sent) == 2:
            raise github.GitHubError("斷線")
        sent.append(sorted(fresh))
        return real(store, url, name, goal, fresh)

    monkeypatch.setattr(project_files, "_send", send)
    assert "備份失敗" in again(film) and "film" not in backup.project_backup_times()
    first, count = list(sent), len([name for name in contents(film) if not name.startswith(("node_modules", "環境"))])
    sent.clear()
    monkeypatch.setattr(project_files, "_send", lambda *a: sent.append(sorted(a[4])) or real(*a))
    assert "失敗" not in again(film)
    assert not {name for one in first for name in one} & {name for one in sent for name in one} and len(first) + len(sent) == count
    assert project_files.progress["name"] == ""


def test_secrets_and_what_cannot_be_kept_are_listed(home, pushed, film, monkeypatch):  # noqa: F811
    monkeypatch.setattr(project_files, "TOO_BIG", 20_000)
    put(film, {".env": "KEY=1", "大的.mp4": b"\0" * 30_000, "notes.md": "token: ghp_" + "a" * 36})
    said = again(film)
    readme = (backup.output_root() / backup.project_dir() / "film" / "README.md").read_text(encoding="utf-8")
    for line in (".env：檔名看起來是金鑰或環境變數檔", "大的.mp4：太大", "notes.md：看起來含有金鑰或權杖"):
        assert line in readme
    assert "沒有備份" in said and not {".env", "大的.mp4", "notes.md"} & set(project_files.listing(backup.output_root() / backup.project_dir() / "film")["files"])
    assert backup.project_changes("film")["state"] == "same"  # 說過不備份的，不要一直說有改動
    monkeypatch.setattr(project_files, "TOTAL", 10)
    assert "備份失敗" in again(film) and "超過" in again(film)


def test_what_comes_back_different_is_not_a_backup(home, pushed, film, monkeypatch):  # noqa: F811
    real = project_files._tree
    monkeypatch.setattr(project_files, "_tree", lambda store, name: {path: one for path, one in real(store, name).items() if "封面" not in path})
    said = again(film)
    assert "備份失敗" in said and "封面" in said and "film" not in backup.project_backup_times()


def test_files_that_are_already_here_are_never_replaced(home, pushed, film, capsys):  # noqa: F811
    again(film)
    (film / "第一集/build.sh").write_text("我改過的", encoding="utf-8")
    (film / "CLAUDE.md").write_text("我改過的", encoding="utf-8")
    (film / "第一集/封面 圖.png").unlink()
    project_restore.main(["film", "--apply"])
    assert (film / "第一集/封面 圖.png").read_bytes() == PICTURE and "CLAUDE.md 這台的不一樣，沒有動" in capsys.readouterr().out
    assert (film / "第一集/build.sh").read_text(encoding="utf-8") == (film / "CLAUDE.md").read_text(encoding="utf-8") == "我改過的"
    project_restore.main(["film", "--apply", "--replace"])
    assert (film / "CLAUDE.md").read_text(encoding="utf-8") == "# 影片\n"
    assert [path.read_text(encoding="utf-8") for path in (state.state_dir() / "before-restore").rglob("CLAUDE.md")] == ["我改過的"]


@pytest.mark.parametrize("way", ["app", "command"])
def test_what_came_back_is_the_original_and_counts_as_backed_up(home, pushed, film, monkeypatch, way):  # noqa: F811
    """換行要跟原本的一樣；檔案時間變了，也不能一拿回來就說有改動。"""
    monkeypatch.setattr(vault, "restore", lambda settings_too, wanted: "拿回來了。")
    (film / "CLAUDE.md").write_bytes("# 影片\r\n規則\r\n".encode())
    again(film)
    wanted = {name: content for name, content in contents(film).items() if not name.startswith(("node_modules", "環境"))}
    shutil.rmtree(film)
    (state.state_dir() / project_files.FOLDER / "film.json").unlink()
    if way == "app":
        full_restore.run(False, [])
    else:
        project_restore.main(["film", "--apply"])
    assert contents(film) == wanted
    assert backup.project_changes("film") == {"name": "film", "state": "same", "files": []}
    (film / "CLAUDE.md").write_text("改了", encoding="utf-8")
    (film / "空的.txt").write_text("改了", encoding="utf-8")
    assert backup.project_changes("film")["files"] == ["CLAUDE.md", "空的.txt"]


def test_only_what_is_the_same_counts_as_backed_up(home, pushed, film):  # noqa: F811
    again(film)
    (state.state_dir() / project_files.FOLDER / "film.json").unlink()
    (film / "第一集/build.sh").write_text("這台的不一樣", encoding="utf-8")
    (film / "空的.txt").unlink()
    project_restore.main(["film", "--apply"])
    assert backup.project_changes("film")["files"] == ["第一集/build.sh"]


def test_home_in_project_files_becomes_the_one_of_this_computer(home, pushed, film, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(vault, "restore", lambda settings_too, wanted: "拿回來了。")
    (film / "CLAUDE.md").write_text(f"見 {home}/Codebase\n", encoding="utf-8")
    again(film)
    shutil.rmtree(film)
    new = tmp_path / "new" / "me"
    monkeypatch.setenv("ASSISTANT_SPEAKER_FOR_C_HOME", str(new))
    full_restore.run(False, [])
    assert (film / "CLAUDE.md").read_text(encoding="utf-8").replace("\\", "/") == f"見 {new.as_posix()}/Codebase\n"


def test_deep_folders_come_back_too(home, pushed, film):  # noqa: F811
    """Windows 預設的路徑上限是 260 個字，專案裡很容易超過。"""
    deep = backup._long(film).joinpath(*["很深的資料夾" * 8] * 4)
    deep.mkdir(parents=True)
    (deep / "圖.png").write_bytes(PICTURE)
    assert "失敗" not in again(film) and backup.project_changes("film")["state"] == "same"
    shutil.rmtree(backup._long(film))
    project_restore.main(["film", "--apply"])
    assert (deep / "圖.png").read_bytes() == PICTURE
    assert not project_files.absent(film, project_files.listing(backup.output_root() / backup.project_dir() / "film")["files"])


@pytest.mark.parametrize("name", ["../x", "/etc/x", "a/../../x", ".git/hooks/post-checkout", "a/.GIT/config", ""])
def test_a_changed_backup_cannot_write_outside_the_project(tmp_path, name):
    assert project_files.place(tmp_path / "film", name) is None


def test_hooks_of_a_project_are_backed_up_and_shown_before_they_come_back(home, pushed):  # noqa: F811
    """有用 git 的專案：.claude/ 照規則不進它自己的 git，所以 hook 和設定要在這裡。"""
    project = home / "Codebase" / "my-project"
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    put(project, {HOOK: "#!/bin/sh\necho 排版\n", MOUNT: json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo 專案的"}]}]}}), ".claude/agents/a.md": "代理", "大.png": PICTURE})
    (project / HOOK).chmod(0o755)
    assert "整個資料夾" not in again(project)
    saved = backup.output_root() / backup.project_dir() / "my-project"
    assert (saved / "claude/hooks/format.sh").is_file() and not (saved / "claude/agents").exists() and "`.claude/agents`" in (saved / "README.md").read_text(encoding="utf-8")
    assert state.IS_WINDOWS or subprocess.run(["git", "-C", str(backup.output_root()), "ls-files", "-s", "--", str(saved / "claude/hooks")], capture_output=True, text=True).stdout.startswith("100755")
    shutil.rmtree(project / ".claude")
    shown = next(one for one in full_restore.preview()["new"] if one["key"] == "project:my-project")
    assert shown["runs"] == ["echo 專案的"] and any("echo 排版" in line for line in shown["diff"])
    shutil.rmtree(project)  # 還沒下載的先不放，不然 git clone 下載不到那裡
    found = full_restore.preview()
    assert not [one for one in found["new"] if one["key"] == "project:my-project"]


def test_everything_comes_back_on_an_empty_computer(home, pushed, film, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(vault, "restore", lambda settings_too, wanted: "拿回來了。")
    again(film)
    wanted = {name: content for name, content in contents(film).items() if not name.startswith(("node_modules", "環境"))}
    new = tmp_path / "new" / "me"
    new.mkdir(parents=True)
    monkeypatch.setenv("ASSISTANT_SPEAKER_FOR_C_HOME", str(new))
    monkeypatch.setenv("ASSISTANT_SPEAKER_FOR_C_CODEBASE", str(new / "Codebase"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "new-state"))
    connect(monkeypatch, pushed)
    new_ones = {one["key"]: one for one in full_restore.preview()["new"]}
    assert new_ones["files:film"]["name"].startswith("film（7 個檔案") and new_ones["files:film"]["group"] == "專案檔案"
    said = full_restore.run(False, [])
    assert "film 的檔案拿回來了" in said
    assert contents(new / "Codebase" / "film") == wanted
    assert not [one for one in full_restore.preview()["new"] if "film" in one["key"]]


def test_projects_come_back_without_a_global_backup(home, film, pushed, tmp_path, monkeypatch):  # noqa: F811
    """關掉全域備份、只按過專案備份的人。"""
    empty = tmp_path / "only-projects.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(empty)], check=True)
    connect(monkeypatch, empty)
    github._start(str(empty))
    assert "失敗" not in again(film)
    wanted = {name: content for name, content in contents(film).items() if not name.startswith(("node_modules", "環境"))}
    shutil.rmtree(film)
    shown = full_restore.preview()
    assert {"project:film", "files:film"} <= {one["key"] for one in shown["new"]} and shown["redo"] == []
    assert [one["name"].partition(" 備份")[2] for one in shown["computers"]] == ["，只有專案）"]
    said = full_restore.run(False, [], shown["from"])
    assert "film 的檔案拿回來了" in said and "都有了" not in said
    assert contents(film) == wanted


# ---- 要自己重做的 ----

@pytest.fixture
def lived_in(home, pushed, monkeypatch):  # noqa: F811
    """用了一陣子的電腦。"""
    project = home / "Codebase" / "site"
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    subprocess.run(["git", "-C", str(project), "remote", "add", "origin", "https://me:hunter2@github.com/me/site.git"], check=True)
    put(project, {"server/.env": "SECRET_VALUE=1", "server/.env.example": "範本", "node_modules/x/.env": "別人的", "app/macos/Flutter/ephemeral/flutter_native_integration.env": "建置產生的", ".claude/agents/a.md": "代理"})
    put(home, {".claude.json": json.dumps({"oauthAccount": {"token": "TOKEN_VALUE"}, "mcpServers": {"notes": {"url": "https://x/?key=URL_VALUE"}},
                                           "projects": {str(project): {"mcpServers": {"db": {"env": {"PASSWORD": "PW_VALUE"}}}}}}),
               ".claude/plugins/installed_plugins.json": json.dumps({"plugins": {"tool@shop": [{}]}}), ".claude/scheduled-tasks/daily/SKILL.md": "每天"})
    put(state.config_dir(), {"azure.env": "AZURE_VALUE=1"})
    return project


def test_the_list_of_what_to_redo_has_names_only(home, lived_in):  # noqa: F811
    assert "失敗" not in backup.run()
    folder = backup.output_root() / backup.backup_dir()
    found = {(one["kind"], one["name"]) for one in redo.read(folder)}
    assert {("project", "site：https://github.com/me/site.git"), ("secret", "site/server/.env"), ("setting", "site/.claude/agents"), ("mcp", "notes"), ("mcp", "db（site）"),
            ("plugin", "tool@shop"), ("schedule", "daily"), ("key", "微軟語音的金鑰（azure.env）"), ("local", "my-project（沒有用 git，也沒有備份過）")} <= found
    assert not any("node_modules" in name or "example" in name or "ephemeral" in name for _, name in found)
    text = "".join(path.read_text(encoding="utf-8") for path in folder.rglob("*") if path.is_file())
    for value in ("VALUE", "hunter2", "https://x/"):
        assert value not in text


def test_only_what_this_computer_still_lacks_is_listed(home, lived_in, capsys):  # noqa: F811
    backup.run()
    titles = [group["title"] for group in full_restore.preview()["redo"]]
    assert titles == ["要重新設定時間的排程任務", "看起來有金鑰或本機資訊、沒有備份的檔案"][:len(titles)]  # 其他的這台都有
    (lived_in / "server/.env").unlink()
    (home / ".claude.json").unlink()
    groups = {group["title"]: group["items"] for group in full_restore.preview()["redo"]}
    assert groups["要重新填的金鑰和環境變數檔"] == ["site/server/.env"] and groups["要重新連的 MCP"] == ["db（site）", "notes"]
    assert backup.main(["redo"]) == 0 and "site/server/.env" in capsys.readouterr().out


def test_looking_for_key_files_has_a_time_limit(home, lived_in, monkeypatch):  # noqa: F811
    monkeypatch.setattr(redo, "LONGEST", -1)
    found = redo.collect(home, [])
    assert not [one for one in found if one["kind"] == "secret"] and [one for one in found if one["kind"] == "project"]


def test_an_older_backup_without_the_list_still_works(tmp_path):
    assert redo.read(tmp_path) == [] and redo.shown([]) == []
    (tmp_path / redo.FILE).write_text('{"items": [{"kind": "別的", "name": "a", "path": ""}, 3, {"kind": "mcp", "name": "b", "path": "b"}]}', encoding="utf-8")
    assert [one["name"] for one in redo.read(tmp_path)] == ["b"]
