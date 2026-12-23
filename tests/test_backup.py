"""全域備份：用假的家目錄檢查結構、掃描、路徑替換與還原。"""

import json
from pathlib import Path

import pytest

from assistant_arthur import backup, state
from conftest import make_link

PLAT = state.platform_name()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    h = tmp_path / "Users" / "me"
    c = h / ".claude"
    (c / "skills" / "my-skill").mkdir(parents=True)
    (c / "skills" / "my-skill" / "SKILL.md").write_text(f"見 {h}/Codebase/x\n", encoding="utf-8")
    (c / "skills" / "synced").mkdir()
    (c / "skills" / "synced" / "a.md").write_text("同步的", encoding="utf-8")
    linked = tmp_path / "linked"
    linked.mkdir()
    make_link(c / "skills" / "speak", linked)
    (c / "hooks").mkdir()
    (c / "hooks" / "guard.py").write_text("print('ok')\n", encoding="utf-8")
    (c / "CLAUDE.md").write_text("# 原則\n", encoding="utf-8")
    (c / "settings.json").write_text(json.dumps({"hooks": {}, "x": f"{h}/a"}), encoding="utf-8")
    (c / "settings.json.bak-1").write_text("舊的", encoding="utf-8")
    (h / ".gitconfig").write_text("# 主機 me@my-mac.local\n[user]\n\tname = Me\n", encoding="utf-8")
    (h / "Codebase" / "my-project").mkdir(parents=True)
    enc = backup._encode(h)
    mem = c / "projects" / f"{enc}-Codebase-my-project" / "memory"
    mem.mkdir(parents=True)
    (mem / "MEMORY.md").write_text(f"- 參考 {enc}-Codebase-x\n", encoding="utf-8")
    (mem / "phone.md").write_text("測試手機在 192.168.77.20\n", encoding="utf-8")
    (mem / "key.md").write_text("api_key = abcdefghijklmnopqrstuvwxyz123456\n", encoding="utf-8")
    monkeypatch.setenv("ASSISTANT_ARTHUR_HOME", str(h))
    # 專案資料夾指到假家目錄底下，不讀到這台真的 Codebase
    monkeypatch.setenv("ASSISTANT_ARTHUR_CODEBASE", str(h / "Codebase"))
    return h


def test_structure_and_skips(home, tmp_path):
    out = tmp_path / "gb"
    done, skipped = backup.build(home, out)
    assert (out / "claude/skills/my-skill/SKILL.md").exists()
    assert not (out / "claude/skills/synced").exists() and not (out / "claude/skills/speak").exists()
    assert (out / "claude/memory/my-project/MEMORY.md").exists()
    assert not (out / "claude/memory/my-project/phone.md").exists()
    assert not (out / "claude/memory/my-project/key.md").exists()
    assert not list(out.rglob("*.bak-1"))
    assert len(skipped) == 2 and "區域網路位址" in "".join(skipped)
    for name in ("README.md", "MANIFEST.json", "SKIPPED.md"):
        assert (out / name).exists()
    assert "my-mac" not in (out / "home/.gitconfig").read_text(encoding="utf-8")


def test_no_home_path_anywhere(home, tmp_path):
    out = tmp_path / "gb"
    backup.build(home, out)
    for f in out.rglob("*"):
        if f.is_file():
            text = f.read_text(encoding="utf-8")
            assert str(home) not in text and home.as_posix() not in text and backup._encode(home) not in text, f


def test_restore_roundtrip(home, tmp_path, monkeypatch):
    out = tmp_path / "gb"
    backup.build(home, out)
    new_home = tmp_path / "Users" / "new"
    (new_home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("ASSISTANT_ARTHUR_CODEBASE", str(new_home / "Codebase"))
    (new_home / ".claude" / "CLAUDE.md").write_text("新電腦原本的", encoding="utf-8")
    plan = dict((d.relative_to(new_home).as_posix(), s) for s, d in backup.restore_plan(new_home, out))
    mem_key = f".claude/projects/{backup._encode(new_home)}-Codebase-my-project/memory/MEMORY.md"
    assert mem_key in plan
    assert not any("plugins" in k for k in plan)

    (tmp_path / "global_backup").mkdir()
    out.rename(tmp_path / "global_backup" / PLAT)
    use(monkeypatch, tmp_path)
    monkeypatch.setenv("ASSISTANT_ARTHUR_HOME", str(new_home))
    assert backup.restore(apply=False) == 0
    assert (new_home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8") == "新電腦原本的"  # 預覽不寫入
    backup.restore(apply=True)
    assert (new_home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8") == "# 原則\n"
    assert list((new_home / ".claude").glob("CLAUDE.md.bak-*"))
    assert new_home.as_posix() in (new_home / ".claude/skills/my-skill/SKILL.md").read_text(encoding="utf-8")
    assert backup._encode(new_home) in (new_home / mem_key).read_text(encoding="utf-8")


def use(monkeypatch, repo):
    """備份直接寫在這個資料夾：不用 GitHub 的測試用。"""
    monkeypatch.setattr(backup, "workspace", lambda: repo)
    monkeypatch.setattr(backup, "output_root", lambda: repo)


def connect(monkeypatch, remote):
    """選好備份位置；遠端是本機的 bare repo，當成私人的。"""
    chosen = {"owner": "t", "global": str(remote), "characters": str(remote), "name": "t", "email": "t@example.com"}
    (state.state_dir() / "backup-place.json").write_text(json.dumps(chosen), encoding="utf-8")
    monkeypatch.setattr(backup.github, "require_private", lambda url: None)


def test_nothing_is_backed_up_until_a_place_is_chosen(home, tmp_path, monkeypatch, capsys):
    """程式的 repo 可能是公開的：沒選位置時不能推過去，也不能提交在裡面。"""
    import subprocess

    remote, dev = _clone_with_remote(tmp_path)
    monkeypatch.setattr(backup, "REPO", dev)
    monkeypatch.setattr(backup, "_notify", lambda message: None)
    heads = lambda: subprocess.run(["git", "-C", str(remote), "log", "--all", "--format=%H"], capture_output=True, text=True).stdout
    before = heads()
    assert "還沒選" in backup.run() and "還沒選" in backup.run(push=False)
    assert "還沒選" in backup.project_backup(home / "Codebase" / "my-project")
    assert backup.restore(apply=True) == 1 and "還沒選" in capsys.readouterr().out
    assert heads() == before
    assert subprocess.run(["git", "-C", str(dev), "status", "--porcelain"], capture_output=True, text=True).stdout == ""


def test_secret_patterns():
    assert backup.find_secret("token: ghp_" + "a" * 36)
    assert not backup.find_secret("api_key = $AZURE_KEY")
    assert not backup.find_secret("password: <你的密碼>")


def test_project_backup(home, tmp_path, monkeypatch):
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    use(monkeypatch, repo)
    proj = home / "Codebase" / "my-project"
    (proj / ".claude" / "skills" / "deploy").mkdir(parents=True)
    (proj / ".claude" / "skills" / "deploy" / "SKILL.md").write_text(f"在 {home}/Codebase 部署\n", encoding="utf-8")
    (proj / "CLAUDE.md").write_text("# 專案\n", encoding="utf-8")
    (proj / "CLAUDE.local.md").write_text("手機 192.168.77.5\n", encoding="utf-8")
    result = backup.project_backup(proj, push=False)
    out = repo / "project_backup" / PLAT / "my-project"
    assert (out / "CLAUDE.md").exists() and (out / "claude/skills/deploy/SKILL.md").exists()
    assert not (out / "CLAUDE.local.md").exists() and "區域網路位址" in result
    assert str(home) not in (out / "claude/skills/deploy/SKILL.md").read_text(encoding="utf-8")
    # 全域 gitignore 擋 .claude/：備份裡不能有這個資料夾名稱，不然檔案寫了卻進不了 git
    assert not [p for p in out.rglob("*") if ".claude" in p.relative_to(out).parts]
    assert "`Codebase/my-project" in (out / "README.md").read_text(encoding="utf-8")


def test_only_personal_emails_count_as_local_info():
    assert backup.find_local_info("聯絡 someone@gmail.com") == ["個人信箱"]
    assert backup.find_local_info("git@github.com-work:me/repo.git") == []
    assert backup.find_local_info("admin@example.com 與 jobs@company.com.tw") == []


def test_manual_multiple_projects(home, tmp_path, monkeypatch, capsys):
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    use(monkeypatch, repo)
    for name in ("my-project", "my-other-project"):
        (home / "Codebase" / name).mkdir(parents=True, exist_ok=True)
        (home / "Codebase" / name / "CLAUDE.md").write_text(f"# {name}\n", encoding="utf-8")
    assert backup.manual(["my-project", "my-other-project", "nope", "--no-push"]) == 0
    out = capsys.readouterr().out
    assert (repo / f"project_backup/{PLAT}/my-project/CLAUDE.md").exists()
    assert (repo / f"project_backup/{PLAT}/my-other-project/CLAUDE.md").exists()
    assert "nope：找不到" in out
    assert backup.manual([]) == 1


def test_local_info_false_positives():
    assert backup.find_local_info("SHA-1：`23:3F:98:3E:87:4E:92:ED:D3:FE`") == []
    assert backup.find_local_info("MAC aa:bb:cc:dd:ee:ff") == ["MAC 位址"]
    assert backup.find_local_info('["192.168.0.0", 16], ["10.0.0.0", 8]') == []
    assert backup.find_local_info("例如 192.168.43.1") == []
    assert backup.find_local_info("手機 192.168.77.77") == ["區域網路位址"]


def test_project_backup_skips_external_skills(home, tmp_path, monkeypatch):
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    use(monkeypatch, repo)
    proj = home / "Codebase" / "video-test"
    skills = proj / ".claude" / "skills"
    for name, front in [("mine", "name: mine"), ("locked", "name: locked"),
                        ("versioned", "name: versioned\nversion: 4.0.1"), ("vendor", "name: vendor\nagent_created: false")]:
        (skills / name).mkdir(parents=True)
        (skills / name / "SKILL.md").write_text(f"---\n{front}\n---\n內容\n", encoding="utf-8")
    (skills / "vendor" / "LOCAL-PATCHES.md").write_text("改了一行\n", encoding="utf-8")
    (proj / "skills-lock.json").write_text(json.dumps({"skills": {"locked": {"source": "someone/repo"}}}), encoding="utf-8")
    backup.project_backup(proj, push=False)
    out = repo / "project_backup" / PLAT / "video-test"
    assert (out / "claude/skills/mine/SKILL.md").exists()
    for name in ("locked", "versioned"):
        assert not (out / "claude/skills" / name).exists()
    assert not (out / "claude/skills/vendor/SKILL.md").exists()
    assert (out / "claude/skills/vendor/LOCAL-PATCHES.md").exists()
    assert (out / "skills-lock.json").exists()
    readme = (out / "README.md").read_text(encoding="utf-8")
    assert "`locked`：skills-lock.json：someone/repo" in readme and "版本 4.0.1" in readme


def _git_repo(path):
    import subprocess

    path.mkdir()
    for args in (["init", "-q"], ["config", "user.name", "t"], ["config", "user.email", "t@example.com"]):
        subprocess.run(["git", "-C", str(path), *args], check=True)
    return path


def _other():
    return "windows" if PLAT == "mac" else "mac"


def test_global_backup_leaves_other_machine_alone(home, tmp_path, monkeypatch):
    """兩台寫同一個 repo：這台的備份只能重建、提交自己的資料夾，另一台的原封不動。"""
    import subprocess

    repo = _git_repo(tmp_path / "repo")
    other = repo / "global_backup" / _other()
    (other / "claude").mkdir(parents=True)
    (other / "claude" / "CLAUDE.md").write_text("另一台的\n", encoding="utf-8")
    (repo / "notes.txt").write_text("工作中的其他檔案\n", encoding="utf-8")
    use(monkeypatch, repo)
    monkeypatch.setattr(backup.features, "mark_run", lambda key: None)
    result = backup.run(push=False)
    assert "已提交" in result
    assert (other / "claude" / "CLAUDE.md").read_text(encoding="utf-8") == "另一台的\n"
    assert (repo / "global_backup" / PLAT / "MANIFEST.json").exists()
    committed = subprocess.run(["git", "-C", str(repo), "show", "--name-only", "--format=", "HEAD"],
                               capture_output=True, text=True, encoding="utf-8").stdout.split()
    assert committed and all(f.startswith(f"global_backup/{PLAT}/") for f in committed)


def test_project_backup_leaves_other_machine_alone(home, tmp_path, monkeypatch):
    repo = _git_repo(tmp_path / "repo")
    other = repo / "project_backup" / _other() / "my-project"
    other.mkdir(parents=True)
    (other / "CLAUDE.md").write_text("另一台的專案設定\n", encoding="utf-8")
    use(monkeypatch, repo)
    proj = home / "Codebase" / "my-project"
    (proj / "CLAUDE.md").write_text("# 這台的\n", encoding="utf-8")
    backup.project_backup(proj, push=False)
    assert (other / "CLAUDE.md").read_text(encoding="utf-8") == "另一台的專案設定\n"
    assert (repo / "project_backup" / PLAT / "my-project" / "CLAUDE.md").read_text(encoding="utf-8") == "# 這台的\n"


def test_restore_from_other_machine_is_preview_only(home, tmp_path, monkeypatch, capsys):
    out = tmp_path / "global_backup" / _other()
    out.parent.mkdir()
    backup.build(home, out)
    use(monkeypatch, tmp_path)
    assert backup.restore(apply=False, source=_other()) == 0
    assert backup.restore(apply=True, source=_other()) == 1
    assert "只能預覽" in capsys.readouterr().out


def test_backup_files_use_lf(home, tmp_path):
    out = tmp_path / "gb"
    backup.build(home, out)
    for f in out.rglob("*"):
        if f.is_file():
            assert b"\r\n" not in f.read_bytes(), f


def test_windows_style_paths_are_hidden(tmp_path):
    home = Path("C:/Users/me") if PLAT == "windows" else tmp_path
    text = f"{home}/a {home.as_posix()}/b " + str(home).replace("\\", "\\\\") + "\\\\c"
    hidden = backup._hide_home(text, home)
    assert str(home) not in hidden and home.as_posix() not in hidden
    assert backup._show_home(hidden, home).count(home.as_posix()) == 3


def test_memory_of_codebase_project_outside_home(tmp_path, monkeypatch):
    """Windows 的專案在 I:\\Codebase，不在家目錄底下：記成 Codebase/<名稱>，還原時接到那台的 Codebase。"""
    home = tmp_path / "home"
    codebase = tmp_path / "drive" / "Codebase"
    (codebase / "one-two-to-three").mkdir(parents=True)
    monkeypatch.setenv("ASSISTANT_ARTHUR_CODEBASE", str(codebase))
    name, rel = backup.project_name(backup._encode(codebase / "one-two-to-three"), home)
    assert (name, rel) == ("one-two-to-three", "Codebase/one-two-to-three")
    assert backup._project_dir(rel, home) == codebase / "one-two-to-three"


def _clone_with_remote(tmp_path):
    """一個「遠端」（bare repo）加一個使用者的開發資料夾 clone，模擬真實的 repo。"""
    import subprocess

    seed = _git_repo(tmp_path / "seed")
    (seed / "README.md").write_text("repo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(seed), "add", "."], check=True)
    subprocess.run(["git", "-C", str(seed), "commit", "-q", "-m", "init"], check=True)
    subprocess.run(["git", "-C", str(seed), "branch", "-M", "main"], check=True)
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(remote)], check=True)
    dev = tmp_path / "dev"
    subprocess.run(["git", "clone", "-q", str(remote), str(dev)], check=True)
    for args in (["config", "user.name", "t"], ["config", "user.email", "t@example.com"]):
        subprocess.run(["git", "-C", str(dev), *args], check=True)
    return remote, dev


def test_backup_runs_in_its_own_worktree(home, tmp_path, monkeypatch):
    """備份在專用的工作區做、推到遠端的 main：使用者開發中的資料夾（分支、未提交的修改）完全不動。"""
    import subprocess

    remote, dev = _clone_with_remote(tmp_path)
    monkeypatch.setattr(backup, "REPO", dev)
    subprocess.run(["git", "-C", str(dev), "checkout", "-q", "-b", "feature"], check=True)
    (dev / "README.md").write_text("還沒提交的修改\n", encoding="utf-8")
    connect(monkeypatch, remote)
    monkeypatch.setattr(backup.features, "mark_run", lambda key: None)
    result = backup.run(push=True)
    assert "已提交並推上" in result, result
    assert (dev / "README.md").read_text(encoding="utf-8") == "還沒提交的修改\n"
    git = lambda *a: subprocess.run(["git", "-C", str(dev), *a], capture_output=True, text=True, encoding="utf-8").stdout.strip()
    assert git("branch", "--show-current") == "feature"
    assert git("log", "-1", "--format=%s") == "init"  # 開發中的分支沒有多出備份提交
    pushed = subprocess.run(["git", "-C", str(remote), "show", "--name-only", "--format=", "main"],
                            capture_output=True, text=True, encoding="utf-8").stdout.split()
    assert pushed and all(f.startswith(f"global_backup/{PLAT}/") for f in pushed)
    # 第二次：工作區已經在，對齊遠端後沒有變更
    assert "沒有變更" in backup.run(push=True)


def test_backup_push_rebases_when_other_machine_pushed_first(home, tmp_path, monkeypatch):
    import subprocess

    remote, _ = _clone_with_remote(tmp_path)
    connect(monkeypatch, remote)
    monkeypatch.setattr(backup.features, "mark_run", lambda key: None)
    ws = backup.workspace()  # 這台的工作區已經對齊遠端
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(remote), str(other)], check=True)
    (other / "global_backup" / _other()).mkdir(parents=True)
    (other / "global_backup" / _other() / "x.md").write_text("另一台\n", encoding="utf-8")
    for args in (["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "other"], ["push", "-q"]):
        subprocess.run(["git", "-C", str(other), *args], check=True)
    monkeypatch.setattr(backup, "workspace", lambda: ws)  # 模擬：建好備份時遠端剛被另一台推了
    assert "已提交並推上" in backup.run(push=True)
    files = subprocess.run(["git", "-C", str(remote), "ls-tree", "-r", "--name-only", "main"],
                           capture_output=True, text=True, encoding="utf-8").stdout.split()
    assert f"global_backup/{_other()}/x.md" in files and f"global_backup/{PLAT}/MANIFEST.json" in files


def _fake_git(monkeypatch, *, rejected, new_commits=True, online=True):
    """假的 git：前 rejected 次推送被拒絕。回傳執行過的 git 子指令與每次等待的秒數。"""
    import subprocess

    calls, waits = [], []

    def git(*args, cwd=None):
        calls.append(args[0])
        ok = {"push": calls.count("push") > rejected, "fetch": online, "merge-base": not new_commits}.get(args[0], True)
        return subprocess.CompletedProcess(args, 0 if ok else 1, "", "" if ok else "rejected")

    monkeypatch.setattr(backup, "_git", git)
    monkeypatch.setattr(backup, "_default_branch", lambda: "main")
    monkeypatch.setattr(backup.time, "sleep", waits.append)
    return calls, waits


@pytest.mark.parametrize("rejected, pushes, ok", [(0, 1, True), (1, 2, True), (5, 6, True), (99, 6, False)])
def test_push_retries_while_other_machine_keeps_pushing(tmp_path, monkeypatch, rejected, pushes, ok):
    """另一台連續推好幾次時最多重試 5 次；第一次馬上重試，之後才等。"""
    calls, waits = _fake_git(monkeypatch, rejected=rejected)
    assert (backup._push(tmp_path).returncode == 0) is ok
    assert calls.count("push") == pushes and calls.count("rebase") == pushes - 1
    assert len(waits) == max(0, pushes - 2) and all(1 <= w <= 4 for w in waits)


def test_push_gives_up_early_when_retrying_cannot_help(tmp_path, monkeypatch):
    calls, _ = _fake_git(monkeypatch, rejected=99, online=False)  # 斷線
    assert backup._push(tmp_path).returncode != 0 and calls.count("push") == 1
    calls, _ = _fake_git(monkeypatch, rejected=99, new_commits=False)  # 遠端沒有新提交：不是被搶先，例如沒有權限
    assert backup._push(tmp_path).returncode != 0 and calls.count("push") == 2


def test_only_one_backup_at_a_time(home, tmp_path, monkeypatch):
    use(monkeypatch, _git_repo(tmp_path / "repo"))
    with backup._backup_lock():
        assert "另一個備份正在執行" in backup.run(push=False)
        assert "另一個備份正在執行" in backup.project_backup(home / "Codebase" / "my-project", push=False)


def test_backup_failure_is_recorded_and_notified(home, tmp_path, monkeypatch):
    use(monkeypatch, _git_repo(tmp_path / "repo"))
    notified = []
    monkeypatch.setattr(backup, "_notify", notified.append)
    monkeypatch.setattr(backup, "build", lambda home, out: (_ for _ in ()).throw(PermissionError("檔案被鎖住")))
    result = backup.run(push=False)
    assert "備份失敗" in result and notified == [result]
    assert "備份失敗" in (backup.state.state_dir() / "backup-last.txt").read_text(encoding="utf-8")


def test_unchanged_project_backup_still_updates_time(home, tmp_path, monkeypatch):
    import subprocess

    from assistant_arthur import dashboard

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    use(monkeypatch, repo)
    proj = home / "Codebase" / "my-project"
    (proj / "CLAUDE.md").write_text("# 專案\n", encoding="utf-8")
    backup.project_backup(proj, push=False)
    before = dashboard.backup_state()["projects"][0]
    later = before["changed"] + 86400
    monkeypatch.setattr(backup.time, "time", lambda: later)
    assert "沒有變更" in backup.project_backup(proj, push=False)
    after = dashboard.backup_state()["projects"][0]
    assert after["time"] == later and after["changed"] == before["changed"]


MADE_UP = "a1B2c3D4" * 4  # 當場編的字串，只有形狀像，不是任何服務的值


@pytest.mark.parametrize("text", [
    f"DB_PASSWORD={MADE_UP}",
    f"client_secret: {MADE_UP}",
    f"accessToken = '{MADE_UP}'",
    f"SPEECH_KEY={MADE_UP}",
    "MYSQL_PASSWORD=abcd1234",
    "postgresql://me:a1b2c3d4@db.example.com/x",
    f"Authorization: Bearer {MADE_UP}",
])
def test_secret_formats_are_caught(text):
    assert backup.find_secret(text)


@pytest.mark.parametrize("text", [
    "postgresql://user:password@localhost/db",
    "postgresql://me:${DB_PASSWORD}@host/db",
    "session_token = create_session_token_for_user(user)",
    "password: string",
    "Bearer tokens are described below",
    "token 用量紀錄：start-record-token、stop-record-token",
])
def test_documentation_is_not_a_secret(text):
    assert not backup.find_secret(text)


def test_secret_file_names():
    for name in (".env", ".env.local", "azure.env", "server.pem", "release.jks", "id_ed25519"):
        assert backup._SECRET_FILE.match(name), name
    for name in (".env.example", "SKILL.md", "environment.md", "env.py", "keynote.md", "monkey.py"):
        assert not backup._SECRET_FILE.match(name), name


def test_links_to_outside_are_refused(home, tmp_path):
    skill = home / ".claude" / "skills" / "my-skill"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "other.md").write_text("別的地方的檔案\n", encoding="utf-8")
    make_link(skill / "linked", outside)
    if PLAT != "windows":  # Windows 一般權限不能建檔案連結
        (skill / "note.md").symlink_to(outside / "other.md")
    out = tmp_path / "gb"
    _, skipped = backup.build(home, out)
    assert {p.name for p in (out / "claude/skills/my-skill").rglob("*")} == {"SKILL.md"}
    listed = "\n".join(skipped)
    assert "my-skill/linked：是連結" in listed and (PLAT == "windows" or "note.md：是連結" in listed)


def test_every_reported_project_file_is_committed(home, tmp_path, monkeypatch):
    """全域 gitignore 會擋 CLAUDE.local.md：說有備份到的檔案，提交裡就要真的有。"""
    import subprocess

    repo = _git_repo(tmp_path / "repo")
    ignore = tmp_path / "ignore"
    ignore.write_text("CLAUDE.local.md\n.claude/\n*.skip\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "config", "core.excludesfile", str(ignore)], check=True)
    use(monkeypatch, repo)
    proj = home / "Codebase" / "my-project"
    (proj / ".claude/skills/deploy").mkdir(parents=True)
    (proj / ".claude/skills/deploy/SKILL.md").write_text("部署\n", encoding="utf-8")
    (proj / ".claude/skills/deploy/a.skip").write_text("會被擋掉\n", encoding="utf-8")
    (proj / "CLAUDE.md").write_text("# 專案\n", encoding="utf-8")
    (proj / "CLAUDE.local.md").write_text("# 本機\n", encoding="utf-8")
    result = backup.project_backup(proj, push=False)
    files = subprocess.run(["git", "-C", str(repo), "show", "--name-only", "--format=", "HEAD"],
                           capture_output=True, text=True, encoding="utf-8").stdout.split()
    base = f"project_backup/{PLAT}/my-project/"
    assert {f.removeprefix(base) for f in files} == {"README.md", "CLAUDE.md", "CLAUDE.local.md.txt", "claude/skills/deploy/SKILL.md"}
    assert "已備份 3 個檔案" in result and "a.skip：被 gitignore 擋掉" in result


def test_failed_push_is_not_a_project_backup(home, tmp_path, monkeypatch):
    remote, _ = _clone_with_remote(tmp_path)
    connect(monkeypatch, remote)
    failed = type("Pushed", (), {"returncode": 1, "stderr": "連不上"})()
    monkeypatch.setattr(backup, "_push", lambda ws: failed)
    proj = home / "Codebase" / "my-project"
    (proj / "CLAUDE.md").write_text("# 專案\n", encoding="utf-8")
    assert "備份失敗" in backup.project_backup(proj)
    assert backup.project_backup_times() == {}


def test_hung_git_is_stopped_with_its_children(home, tmp_path, monkeypatch):
    """git 卡住時要連子程序一起結束並回報失敗，不能握著備份鎖一直等。"""
    import subprocess
    import sys
    import time

    child = "import subprocess,sys;subprocess.run([sys.executable,'-c','import time;time.sleep(20)'])"
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        state.run_limited([sys.executable, "-c", child], timeout=1)
    assert time.monotonic() - started < 10

    def hang(args, timeout, env=None):
        raise subprocess.TimeoutExpired(args, timeout)

    monkeypatch.setattr(backup, "_notify", lambda message: None)
    connect(monkeypatch, tmp_path / "remote.git")
    monkeypatch.setattr(state, "run_limited", hang)
    assert "沒有回應" in backup.run()
    assert "沒有回應" in (state.state_dir() / "backup-last.txt").read_text(encoding="utf-8")


def test_skipped_run_is_recorded(home):
    with backup._backup_lock():
        backup.run(push=False)
    assert "略過" in (state.state_dir() / "backup-last.txt").read_text(encoding="utf-8")


@pytest.mark.skipif(PLAT != "mac", reason="osascript 只有 Mac 有")
def test_mac_notification_passes_text_as_arguments(home, monkeypatch):
    calls = []
    done = type("Done", (), {"returncode": 0, "stderr": ""})()
    monkeypatch.setattr(backup.subprocess, "run", lambda args, **kw: calls.append(args) or done)
    backup._notify('有 "引號" 的中文')
    assert calls[0][-1] == '有 "引號" 的中文' and not any("引號" in part for part in calls[0][:-1])


def test_restore_preview_shows_settings_diff(home, tmp_path, monkeypatch, capsys):
    out = tmp_path / "global_backup" / PLAT
    out.parent.mkdir()
    backup.build(home, out)
    use(monkeypatch, tmp_path)
    (home / ".claude" / "settings.json").write_text('{"model": "現在的"}', encoding="utf-8")
    assert backup.restore(apply=False) == 0
    shown = capsys.readouterr().out
    assert '-{"model": "現在的"}' in shown and '+{"hooks": {}' in shown


def test_knows_which_projects_need_a_backup(home, tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    use(monkeypatch, repo)
    monkeypatch.setattr(backup.state, "codebase_dir", lambda: tmp_path / "code")
    proj = tmp_path / "code" / "my-project"
    (proj / ".claude" / "skills" / "mine").mkdir(parents=True)
    (proj / "CLAUDE.md").write_text("規則\n", encoding="utf-8")
    (proj / ".claude" / "skills" / "mine" / "SKILL.md").write_text("做法\n", encoding="utf-8")
    saved = repo / backup.PROJECT_DIR / "my-project"
    contents, _, _ = backup._project_contents(proj.resolve(), home)
    for rel, text in contents.items():
        (saved / rel).parent.mkdir(parents=True, exist_ok=True)
        backup._write(saved / rel, text)
    backup._write(saved / "README.md", "說明")
    assert backup.project_changes("my-project")["state"] == "same"
    (proj / "CLAUDE.md").write_text("新規則\n", encoding="utf-8")
    (proj / ".claude" / "skills" / "mine" / "SKILL.md").unlink()
    changed = backup.project_changes("my-project")
    assert changed["state"] == "changed" and changed["files"] == ["CLAUDE.md", "claude/skills/mine/SKILL.md"]
    assert backup.project_changes("不在了")["state"] == "gone"
