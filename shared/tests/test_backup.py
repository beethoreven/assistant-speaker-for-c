"""全域備份：用假的家目錄檢查結構、掃描、路徑替換與還原。"""

import contextlib
import errno
import json
import os
import shutil
import stat
import subprocess
import threading
import time
from pathlib import Path

import pytest

from assistant_speaker_for_c import backup, dashboard, full_restore, github, state
from conftest import make_link

IN = f"{github.INSIDE}/".lstrip("/")  # 備份在 repo 裡的哪個資料夾
PLAT = state.platform_name()


NOTIFY = state.notify  # 其他測試不能真的跳通知


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(state, "notify", lambda title, message: None)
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
    monkeypatch.setenv("ASSISTANT_SPEAKER_FOR_C_HOME", str(h))
    # 專案資料夾指到假家目錄底下，不讀到這台真的 Codebase
    monkeypatch.setenv("ASSISTANT_SPEAKER_FOR_C_CODEBASE", str(h / "Codebase"))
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


def test_a_file_in_use_for_a_moment_does_not_fail_the_backup(home, tmp_path):
    """Windows 上別的程式（多半是防毒）開著檔案就刪不掉，等它放開就好。"""
    out = tmp_path / "gb"
    backup.build(home, out)
    (home / ".claude" / "CLAUDE.md").write_text("# 改過\n", encoding="utf-8")
    reading = open(out / "SKIPPED.md", "rb")
    threading.Timer(.3, reading.close).start()
    backup.build(home, out)
    assert "改過" in (out / "claude/CLAUDE.md").read_text(encoding="utf-8")


def test_waiting_for_a_file_has_a_limit():
    tried = []

    def fail(error):
        tried.append(1)
        raise error

    for problem in (PermissionError(errno.EACCES, "使用中"), OSError(errno.ENOTEMPTY, "不是空的")):
        tried.clear()
        with pytest.raises(OSError):
            state.patiently(lambda: fail(problem), wait=.1)
        assert len(tried) > 1
    tried.clear()
    with pytest.raises(OSError):  # 磁碟滿了，等也沒有用
        state.patiently(lambda: fail(OSError(errno.ENOSPC, "滿了")))
    assert len(tried) == 1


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
    monkeypatch.setenv("ASSISTANT_SPEAKER_FOR_C_CODEBASE", str(new_home / "Codebase"))
    (new_home / ".claude" / "CLAUDE.md").write_text("新電腦原本的", encoding="utf-8")
    plan = dict((d.relative_to(new_home).as_posix(), s) for s, d in backup.restore_plan(new_home, out)[0])
    mem_key = f".claude/projects/{backup._encode(new_home)}-Codebase-my-project/memory/MEMORY.md"
    assert mem_key in plan
    assert not any("plugins" in k for k in plan)

    (tmp_path / "global_backup").mkdir()
    out.rename(tmp_path / "global_backup" / PLAT)
    use(monkeypatch, tmp_path)
    monkeypatch.setenv("ASSISTANT_SPEAKER_FOR_C_HOME", str(new_home))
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
    (state.state_dir() / "backup-place.json").write_text(json.dumps({"owner": "t", "name": "t", "email": "t@example.com"}), encoding="utf-8")
    monkeypatch.setattr(backup.github, "_url", lambda owner, name: str(remote))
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


def test_skipped_files_are_only_named_the_first_time(home, tmp_path, monkeypatch):
    use(monkeypatch, _git_repo(tmp_path / "repo"))
    proj = home / "Codebase" / "my-project"
    skill = proj / ".claude" / "skills" / "deploy"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("部署\n", encoding="utf-8")
    for number in range(5):
        (skill / f"{number}.mp3").write_bytes(b"\xff\xfe\x00\x81")
    (skill / "z.md").write_text("手機 192.168.77.5\n", encoding="utf-8")
    first = backup.project_backup(proj, push=False)
    assert "有 6 個檔案沒有備份" in first and "…等 6 個" in first and "README.md" in first
    assert "z.md" in first and "4.mp3" not in first  # 該看的先寫，不是整串都印
    again = backup.project_backup(proj, push=False)
    assert "有 6 個檔案沒有備份，跟上次一樣" in again and ".mp3" not in again and "z.md" not in again
    (skill / "new.md").write_text("手機 192.168.77.6\n", encoding="utf-8")
    third = backup.project_backup(proj, push=False)
    assert "new.md" in third and ".mp3" not in third and "z.md" not in third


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
    proj = home / "Codebase" / "demo-project"
    skills = proj / ".claude" / "skills"
    for name, front in [("mine", "name: mine"), ("locked", "name: locked"),
                        ("versioned", "name: versioned\nversion: 4.0.1"), ("vendor", "name: vendor\nagent_created: false")]:
        (skills / name).mkdir(parents=True)
        (skills / name / "SKILL.md").write_text(f"---\n{front}\n---\n內容\n", encoding="utf-8")
    (skills / "vendor" / "LOCAL-PATCHES.md").write_text("改了一行\n", encoding="utf-8")
    (proj / "skills-lock.json").write_text(json.dumps({"skills": {"locked": {"source": "someone/repo"}}}), encoding="utf-8")
    backup.project_backup(proj, push=False)
    out = repo / "project_backup" / PLAT / "demo-project"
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
    """專案資料夾不在家目錄底下：記成 Codebase/<名稱>，還原時接到那台的專案資料夾。"""
    home = tmp_path / "home"
    codebase = tmp_path / "drive" / "Codebase"
    (codebase / "one-two-to-three").mkdir(parents=True)
    monkeypatch.setenv("ASSISTANT_SPEAKER_FOR_C_CODEBASE", str(codebase))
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
    assert f"{IN}machines/{PLAT}" in pushed and all(f.startswith((f"{IN}global_backup/{PLAT}/", f"{IN}machines/")) for f in pushed)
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
    (other / IN / "global_backup" / _other()).mkdir(parents=True)
    (other / IN / "global_backup" / _other() / "x.md").write_text("另一台\n", encoding="utf-8")
    for args in (["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "other"], ["push", "-q"]):
        subprocess.run(["git", "-C", str(other), *args], check=True)
    monkeypatch.setattr(backup, "workspace", lambda: ws)  # 模擬：建好備份時遠端剛被另一台推了
    assert "已提交並推上" in backup.run(push=True)
    files = subprocess.run(["git", "-C", str(remote), "ls-tree", "-r", "--name-only", "main"],
                           capture_output=True, text=True, encoding="utf-8").stdout.split()
    assert f"{IN}global_backup/{_other()}/x.md" in files and f"{IN}global_backup/{PLAT}/MANIFEST.json" in files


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


@contextlib.contextmanager
def busy(name, seconds):
    """另一個備份正在執行，過幾秒做完。"""
    held = threading.Event()

    def work():
        with state.FileLock(name):
            held.set()
            time.sleep(seconds)

    other = threading.Thread(target=work)
    other.start()
    held.wait()
    yield
    other.join()


def test_the_daily_backup_waits_for_the_one_already_running(home, tmp_path, monkeypatch, capsys):
    use(monkeypatch, _git_repo(tmp_path / "repo"))
    told = []
    monkeypatch.setattr(backup, "_notify", told.append)
    with busy("backup.lock", 1):
        started = time.monotonic()
        backup.manual(["global", "--no-push"])  # 使用者按的馬上說
        assert "這次略過" in capsys.readouterr().out and time.monotonic() - started < .8
        backup.main(["run", "--force", "--no-push"])
        assert "已提交" in capsys.readouterr().out
    told.clear()
    monkeypatch.setattr(backup, "SCHEDULE_WAIT", .1)
    with busy("backup.lock", 1):
        backup.main(["run", "--force", "--no-push"])
    assert "這次略過" in capsys.readouterr().out and told == [backup.BUSY]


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

    from assistant_speaker_for_c import dashboard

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
    f"Authorization: Basic {MADE_UP}==",
    f"單獨一個 hf_{MADE_UP}",
    f"npm_{MADE_UP}",
    f"pypi-{MADE_UP}{MADE_UP}",
    f"tskey-auth-{MADE_UP}-{MADE_UP}",
    f"whsec_{MADE_UP}",
    f"sk_test_{MADE_UP}",
    f"ya29.{MADE_UP}",
    f"SG.{MADE_UP}.{MADE_UP}",
    "ASIA" + "A1B2C3D4" * 2,
    f"https://hooks.slack.com/services/T0/B0/{MADE_UP}",
    f"https://discord.com/api/webhooks/123456/{MADE_UP}",
    "-----BEGIN PGP PRIVATE KEY" + " BLOCK-----",
    "PuTTY-User-Key-File-" + "3: ssh-ed25519",
    # 說明文字裡的寫法
    f"微軟語音金鑰：{MADE_UP}",
    f"金鑰 1: {MADE_UP}",
    f"**金鑰（正式）**：`{MADE_UP}`",
    f"**權杖：** {MADE_UP}",
    f"| 金鑰 | {MADE_UP} |",
    f"| `API key` | `{MADE_UP}` |",
    f"API key: {MADE_UP}",
    f"Speech key：{MADE_UP}",
    f"token 是 {MADE_UP}",
    "密碼是 abcd1234",
    "密碼：abcd1234",
    "密碼: 「Ab$cd!234」",
    "- **密碼**：abcd1234",
    "| 測試機 | 密碼 | abcd1234 |",
    '"密碼": "abcd1234"',
    "Password：abcd1234",
    "密碼是：abcd1234",
    "密碼為: abcd1234",
    "密碼：“abcd1234”",
    f"金鑰是：{MADE_UP}",
    "API key：a1b2c3d4-e5f6-4a1b-8c2d-a1b2c3d4e5f6",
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
    "金鑰在 `~/.config/my-project/service-2.txt`，只有自己能讀",
    "金鑰：放在 ~/.config/my-project/service-2.txt",
    "| 微軟語音金鑰 | 祕密，絕不進 repo | 重新複製 |",
    "金鑰：$AZURE_SPEECH_KEY_NUMBER_2",
    "API key：your-api-key-goes-here-1234",
    "API key: 到 https://example.com/account/keys/2026 申請",
    "權杖：read_token_from_keychain_v2()",
    f"提交 {'0a1b2c3d' * 5}",
    f"MD5：{'0a1b2c3d' * 4}",
    "tskey- 開頭的才是金鑰；100.101.102.103 和 my-pc.tail1234.ts.net 不是",
    "| API key | my-project-key-2026-12-24 |",
    "權杖：MY_PROJECT_ACCESS_TOKEN_2",
    "| `token` | `cache_creation_1h_input_tokens` |",
    "密碼：至少 8 個字，英文和數字都要有",
    "密碼是：至少 8 個字",
    "密碼是 AES-256-GCM 加密的",
    "| 密碼 | HMAC-SHA256 |",
    "密碼是使用者自己設定的",
    "密碼：$DB_PASSWORD_2",
    "| password | varchar(255) |",
    "| 密碼 | argon2id |",
    "password: str | None = None",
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
    assert "已備份 3 個檔案" in result and "被 gitignore 擋掉" in result and "a.skip" in result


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


def test_skipped_run_is_recorded(home, capsys):
    with state.FileLock("backup.lock"):  # 做到一半被關掉的，不會收拾
        backup.run(push=False)
        backup.run(push=False)
    assert (state.state_dir() / "backup-last.txt").read_text(encoding="utf-8").count("略過") == 1
    assert backup.project_backup(home / "不在了", push=False)  # 別人做完就拿掉，沒有更早的結果就是空的
    assert backup.main(["status"]) == 0 and capsys.readouterr().out.strip() == "還沒備份過。"


def test_a_skipped_run_is_not_shown_after_the_other_one_finishes(home, tmp_path, monkeypatch):
    """全域備份輪到時剛好在備份專案：專案做完，畫面要回到上次的結果。"""
    use(monkeypatch, _git_repo(tmp_path / "repo"))
    proj = home / "Codebase" / "my-project"
    (proj / "CLAUDE.md").write_text("# 專案\n", encoding="utf-8")
    shown = lambda: (state.state_dir() / "backup-last.txt").read_text(encoding="utf-8")
    backup.run(push=False)
    before = shown()
    original, during = backup._project_backup_locked, []

    def meanwhile(*args):
        backup.run(push=False)
        during.append(shown())
        return original(*args)

    monkeypatch.setattr(backup, "_project_backup_locked", meanwhile)
    backup.project_backup(proj, push=False)
    assert "略過" in during[0] and before in during[0]
    assert "已提交" in before and shown() == before


@pytest.mark.skipif(PLAT != "mac", reason="osascript 只有 Mac 有")
def test_mac_notification_passes_text_as_arguments(home, monkeypatch):
    calls = []
    monkeypatch.setattr(state, "notify", NOTIFY)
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
    (proj / ".git").mkdir()  # 有用 git 的只比這幾個檔案
    (proj / ".claude" / "skills" / "mine" / "SKILL.md").write_text("做法\n", encoding="utf-8")
    saved = repo / backup.project_dir() / "my-project"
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


def test_the_backup_does_not_claim_more_than_the_scan_can_do():
    from assistant_speaker_for_c import settings_backup

    assert not [text for text in (github.README, settings_backup.README) if "沒有任何金鑰" in text]


# ---- 路徑太長（Windows 預設檔案 260 個字、資料夾 248 個字） ----

def _just_fits(folder, limit, *inside):
    """在 folder 底下放一個檔案（給了 inside 就是資料夾裡的檔案），名稱長到整個路徑剛好是 limit 個字。"""
    path = (folder / ("n" * (limit - 1 - len(str(folder))))).joinpath(*inside)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("很深的檔案\n", encoding="utf-8")
    return path


windows_only = pytest.mark.skipif(PLAT != "windows", reason="只有 Windows 預設限制路徑長度")


@windows_only
def test_one_path_that_is_too_long_does_not_stop_the_backup(home, tmp_path, monkeypatch):
    skill = home / ".claude" / "skills" / "my-skill"
    long_name = _just_fits(skill, 255)
    long_folder = _just_fits(skill, 247, "a.md")
    out = tmp_path / "a-folder-that-is-longer-than-the-home-folder" / "gb"
    done, skipped = backup.build(home, out)
    said = [line for line in skipped if "路徑太長" in line]
    assert len(said) == 2 and long_name.name in said[1] + said[0] and long_folder.parent.name in said[0] + said[1]
    assert next(item for item in done if item.key == "skill:my-skill").files == ["SKILL.md"]
    assert (out / "claude/CLAUDE.md").exists() and "路徑太長" in (out / "SKIPPED.md").read_text(encoding="utf-8")

    def full(path, text):
        raise OSError(errno.ENOSPC, "磁碟滿了")

    monkeypatch.setattr(backup, "_write", full)
    with pytest.raises(OSError, match="磁碟滿了"):  # 其他的錯誤不能當成少一個檔而已
        backup.build(home, out)


@windows_only
def test_a_long_path_in_the_backup_comes_back_and_does_not_stop_later_backups(home, pushed, tmp_path, monkeypatch, capsys):
    """別台電腦的使用者名稱比較短，備份得進去的檔案，路徑在這台可能剛好超過。"""
    new_home, other = tmp_path / "n", tmp_path / "other"
    restored = new_home / ".claude" / "skills" / "deep"
    inside = Path("d" * (240 - len(str(restored)) - len("//a.md")), "a.md")  # 放回去的位置剛好 240 個字，備份工作區比它長得多
    subprocess.run(["git", "clone", "-q", str(pushed), str(other)], check=True)
    folder = other / IN / "global_backup" / PLAT
    deep = backup._long(folder / "claude" / "skills" / "deep" / inside)
    deep.parent.mkdir(parents=True)
    deep.write_text("很深的檔案\n", encoding="utf-8")
    manifest = json.loads((folder / "MANIFEST.json").read_text(encoding="utf-8"))
    longer = "d" * 100 + "/" + "e" * 200  # 放回去的位置也太長：略過這一個，其他的照樣放
    manifest["items"].append({"key": "skill:deep", "backup": "claude/skills/deep", "files": [longer, inside.as_posix()]})
    (folder / "MANIFEST.json").write_text(json.dumps(manifest), encoding="utf-8")
    for args in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "別台的"], ["push", "-q"]):
        subprocess.run(["git", "-C", str(other), "-c", "core.longpaths=true", *args], check=True)
    monkeypatch.setenv("ASSISTANT_SPEAKER_FOR_C_HOME", str(new_home))
    try:
        assert [source.is_file() for unit in full_restore.units()[0] if unit.key == "skill:deep" for source, _ in unit.missing] == [True]
        assert backup.restore(apply=True) == 0 and f"略過：skill:deep 的 {longer}（路徑太長）" in capsys.readouterr().out
        assert (restored / inside).read_text(encoding="utf-8") == "很深的檔案\n"
        monkeypatch.setenv("ASSISTANT_SPEAKER_FOR_C_HOME", str(home))
        assert "推上 GitHub" in backup.run()
    finally:
        for left in (other, backup._base()):
            state.remove_tree(backup._long(left))


@windows_only
def test_a_project_with_a_path_that_is_too_long(home, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    repo = _git_repo(tmp_path / "a-repo-folder-that-is-a-lot-longer-than-the-home-folder")
    use(monkeypatch, repo)
    proj = home / "Codebase" / "my-project"
    (proj / ".git").mkdir()
    (proj / "CLAUDE.md").write_text("# 專案\n", encoding="utf-8")
    long_name = _just_fits(proj / ".claude" / "skills" / "deploy", 255)
    result = backup.project_backup(proj, push=False)
    assert "已備份 1 個檔案" in result and f"{long_name.name}：路徑太長" in result
    assert backup.project_changes("my-project")["state"] == "same"  # 再備份一次也放不進去，不能一直說要備份


@windows_only
def test_git_takes_files_with_long_paths(tmp_path):
    """git 預設遇到太長的路徑只印警告、照樣說成功，那個檔就默默不見了。"""
    repo = _git_repo(tmp_path / "repo")
    real = f"\\\\?\\{repo / ('d' * 120) / ('e' * 120)}"
    os.makedirs(real)
    try:
        Path(real, "a.md").write_text("x", encoding="utf-8")
        github.git("add", "-A", cwd=repo, check=True)
        assert github.git("ls-files", cwd=repo).stdout.strip().endswith("/a.md")
    finally:
        shutil.rmtree(f"\\\\?\\{repo}", onexc=lambda step, name, error: (os.chmod(name, 0o600), os.unlink(name)))


# ---- git 出錯、被打斷 ----

@pytest.fixture
def pushed(home, tmp_path, monkeypatch):
    """選好位置、已經備份過一次的電腦。回傳遠端。"""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)  # 這台的全域忽略規則可能會擋 CLAUDE.md
    remote, _ = _clone_with_remote(tmp_path)
    connect(monkeypatch, remote)
    monkeypatch.setattr(backup, "_notify", lambda message: None)
    (home / "Codebase" / "my-project" / "CLAUDE.md").write_text("# 專案\n", encoding="utf-8")
    assert "推上 GitHub" in backup.run()
    return remote


def test_a_backup_counts_only_when_what_comes_back_is_the_same(home, pushed, monkeypatch):
    """推上去之後下載回來少了檔案：全域和專案備份都要說失敗、列出檔名、跳通知，也不算備份過。沒有變更時一樣要核對。"""
    project, told = home / "Codebase" / "my-project", []
    monkeypatch.setattr(state, "notify", lambda title, message: told.append(message))
    monkeypatch.setattr(backup, "_notify", told.append)
    assert "核對過" in backup.run() and "核對過 1 個檔案，跟這台一樣" in backup.project_backup(project)
    told.clear()  # 有檔案因為像金鑰而跳過，本來就會通知
    before, real = backup.project_backup_times(), backup.confirm.downloaded
    monkeypatch.setattr(backup.confirm, "downloaded", lambda url: {name: found for name, found in real(url).items() if not name.endswith("/CLAUDE.md")})
    for result in (backup.run(), backup.project_backup(project)):
        assert "備份失敗" in result and "CLAUDE.md（GitHub 上沒有）" in result and "成功" not in result
        assert told.pop(0) == result
    assert not told and backup.project_backup_times() == before


def test_a_lock_left_by_a_crash_is_cleared(home, pushed, capsys):
    lock = next((backup._base() / ".git" / "worktrees").iterdir()) / "index.lock"
    lock.touch()
    said = backup.run()  # 剛留下的可能還有 git 在用，不能清，但要說得出是什麼
    assert "備份失敗" in said and "鎖定檔" in said and lock.exists()
    long_ago = (time.time() - 3600,) * 2
    for again in (backup.run, lambda: backup.project_backup(home / "Codebase" / "my-project"), lambda: backup.restore(apply=False)):
        lock.touch()
        os.utime(lock, long_ago)
        again()
        assert not lock.exists()
    assert "失敗" not in (state.state_dir() / "backup-last.txt").read_text(encoding="utf-8")
    assert "只是預覽" in capsys.readouterr().out and "my-project" in backup.project_backup_times()


def test_the_page_shows_when_each_project_was_last_changed(home, pushed):
    before = int(time.time())
    assert "推上 GitHub" in backup.project_backup(home / "Codebase" / "my-project")
    shown, = dashboard.backup_state()["projects"]
    assert shown["name"] == "my-project" and shown["changed"] >= before


def _emptied(path):
    """斷電時寫到一半的檔案。git 的物件是唯讀的，worktree 的 .git 是隱藏的，都要照原樣換掉內容。"""
    path.chmod(stat.S_IWRITE | stat.S_IREAD)
    with open(path, "r+b") as file:
        file.truncate(0)


def _object(tree, name):
    digest = subprocess.run(["git", "-C", str(tree), "rev-parse", name], capture_output=True, text=True, check=True).stdout.strip()
    return f"objects/{digest[:2]}/{digest[2:]}"


@pytest.mark.parametrize("what", ["config", "index", "worktree", "ref", "commit", "tree"])
def test_a_clone_damaged_by_a_power_cut_is_taken_again(home, pushed, what):
    base = backup._base()
    (base / ".git" / "old").touch()
    _emptied({"config": lambda: base / ".git" / "config",
              "index": lambda: next((base / ".git" / "worktrees").iterdir()) / "index",
              "worktree": lambda: base / backup.WORKTREE / ".git",
              "ref": lambda: base / ".git" / "refs" / "remotes" / "origin" / "main",
              "commit": lambda: base / ".git" / _object(base / backup.WORKTREE, "HEAD"),
              "tree": lambda: base / ".git" / _object(base / backup.WORKTREE, "HEAD^{tree}")}[what]())
    (home / ".claude" / "CLAUDE.md").write_text("# 改過\n", encoding="utf-8")
    assert "已提交並推上" in backup.run() and not (base / ".git" / "old").exists()
    assert "沒有變更" in backup.run()


def test_only_a_damaged_clone_is_taken_again(home, pushed, tmp_path, monkeypatch):
    """連不上、推送被拒絕、使用者自己的 git 設定壞了，都不是這份 clone 的問題。"""
    mark = backup._base() / ".git" / "old"
    mark.touch()
    (home / ".claude" / "CLAUDE.md").write_text("# 改過\n", encoding="utf-8")
    refuse = pushed / "hooks" / "pre-receive"
    refuse.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8", newline="\n")
    refuse.chmod(0o755)
    assert "推送失敗" in backup.run() and mark.exists()
    refuse.unlink()
    away = pushed.rename(tmp_path / "away.git")
    assert "備份失敗" in backup.run() and mark.exists()
    away.rename(pushed)
    broken = tmp_path / "gitconfig"
    broken.write_bytes(b"\0" * 20)
    with monkeypatch.context() as patch:
        patch.setenv("GIT_CONFIG_GLOBAL", str(broken))
        assert "備份失敗" in backup.run()
    assert mark.exists() and not github.broken(backup._base())
    assert "已提交並推上" in backup.run() and mark.exists()


def test_a_clone_is_taken_again_only_once(home, pushed, monkeypatch):
    tried = []

    def fails(url):
        tried.append(1)
        (backup._base() / ".git").mkdir(parents=True, exist_ok=True)
        raise backup.BackupError("還是不行")

    monkeypatch.setattr(backup, "_aligned", fails)
    monkeypatch.setattr(github, "broken", lambda tree: True)
    for times in (2, 4):  # 下一次備份可以再試
        assert "還是不行" in backup.run() and len(tried) == times


def test_two_new_computers_taking_the_same_place_at_once(home, pushed, tmp_path, monkeypatch):
    """另一台剛好先推了同一個位置：這次失敗，不蓋掉它，下一次換別的位置。"""
    second, third = f"{PLAT}-2", f"{PLAT}-3"
    other = tmp_path / "other"

    def run(*args, cwd=other):
        return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8", check=True).stdout

    def put(slot):
        (other / IN / "machines").mkdir(parents=True, exist_ok=True)
        (other / IN / "machines" / slot).write_text("別台的\n", encoding="utf-8", newline="\n")
        run("add", "-A")
        run("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", slot)
        run("push", "-q", "origin", "HEAD:main")

    run("clone", "-q", str(pushed), str(other), cwd=tmp_path)
    put(PLAT)
    real, raced = github.claim, []

    def claim(tree):
        if not raced:
            raced.append(put(second))
        return real(tree)

    monkeypatch.setattr(github, "claim", claim)
    assert "失敗" in backup.run()
    assert "已提交並推上" in backup.run() and github.slot(backup.output_root()) == third
    assert run("show", f"main:{IN}machines/{second}", cwd=pushed) == "別台的\n"
    assert set(run("ls-tree", "--name-only", f"main:{IN}global_backup", cwd=pushed).split()) == {PLAT, third}


def test_a_damaged_clone_never_reaches_the_repo_around_it(home, tmp_path):
    """家目錄本身是 git repo 的人：clone 的 .git 壞了，git 會往上層找到他的 repo，對齊就會丟掉還沒提交的修改。"""
    mine = _git_repo(tmp_path / "mine")
    clone = mine / "clone"
    clone.mkdir()
    github.start_clone(clone, "x")
    _emptied(clone / ".git" / "HEAD")
    found = github.git("rev-parse", "--show-toplevel", cwd=clone)
    assert found.returncode != 0 and found.stdout == "" and github.broken(clone)


def test_restore_waits_for_its_turn(home, pushed, capsys):
    with state.FileLock("backup.lock"):
        assert backup.restore(apply=True) == 1
    assert "另一個備份正在執行" in capsys.readouterr().out


def test_a_failed_add_is_not_taken_as_no_change(home, pushed, monkeypatch):
    real = state.run_limited
    failed = lambda args, **options: subprocess.CompletedProcess(args, 128, "", "fatal: 壞了") if "add" in args else real(args, **options)
    monkeypatch.setattr(state, "run_limited", failed)
    (home / ".claude" / "CLAUDE.md").write_text("# 改過\n", encoding="utf-8")
    assert "備份失敗" in backup.run()
    assert "備份失敗" in backup.project_backup(home / "Codebase" / "my-project")
    assert backup.project_backup_times() == {}


def test_transfers_get_more_time_and_only_the_main_branch(home, pushed, tmp_path, monkeypatch):
    big = _git_repo(tmp_path / "big")
    (big / "big.psd").write_text("做到一半的角色", encoding="utf-8")
    for args in (["add", "-A"], ["commit", "-q", "-m", "紀錄"], ["push", "-q", str(pushed), "HEAD:refs/heads/records-mac"]):
        subprocess.run(["git", "-C", str(big), *args], check=True)
    record = subprocess.run(["git", "-C", str(big), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    state.remove_tree(backup._base())
    given, real = [], state.run_limited

    def watch(args, timeout, env=None):
        given.append((set(args) & {"clone", "fetch", "push"}, timeout))
        return real(args, timeout=timeout, env=env)

    monkeypatch.setattr(state, "run_limited", watch)
    (home / ".claude" / "CLAUDE.md").write_text("# 改過\n", encoding="utf-8")
    assert "推上 GitHub" in backup.run()
    assert {timeout for transfer, timeout in given if not transfer} == {github.GIT_TIMEOUT}
    assert all(github.GIT_TIMEOUT < timeout <= github.TRANSFER_TIMEOUT for transfer, timeout in given if transfer)
    assert subprocess.run(["git", "-C", str(backup._base()), "cat-file", "-e", record], capture_output=True).returncode != 0


def test_a_push_that_never_ends_is_not_a_project_backup(home, pushed, monkeypatch):
    real = state.run_limited

    def slow(args, timeout, **more):
        if "push" in args:
            raise subprocess.TimeoutExpired(args, timeout)
        return real(args, timeout=timeout, **more)

    monkeypatch.setattr(state, "run_limited", slow)
    assert "備份失敗" in backup.project_backup(home / "Codebase" / "my-project")
    assert backup.project_backup_times() == {} and backup.project_changes("my-project")["state"] == "changed"


# ---- 還原只放回備份會收的位置 ----

def test_everything_that_is_backed_up_has_a_place_to_go_back_to(home):
    (home / ".claude" / "scheduled-tasks").mkdir()
    for item in backup.items(home):
        entry = {"key": item.key, "project": f"~/{item.project}"}
        assert backup._place_for(entry, home) == home / item.source, item.key


def test_restore_ignores_places_the_backup_never_uses(home, tmp_path, monkeypatch, capsys):
    out = tmp_path / "global_backup" / PLAT
    out.parent.mkdir()
    backup.build(home, out)
    use(monkeypatch, tmp_path)
    new_home = tmp_path / "Users" / "new"
    new_home.mkdir()
    for folder in (out, out.parent):
        (folder / "evil.md").write_text("壞的", encoding="utf-8")
    manifest = json.loads((out / "MANIFEST.json").read_text(encoding="utf-8"))
    by_key = {entry["key"]: entry for entry in manifest["items"]}
    by_key["claude-md"]["source"] = "~/../outside.md"
    by_key["skill:my-skill"]["source"] = "~/Startup"
    wrong = ["../../evil.md", (tmp_path / "evil.md").as_posix(), "/evil.md"] + (["..\\..\\evil.md"] if PLAT == "windows" else [])
    by_key["hooks"]["files"] += wrong
    skill = by_key["skill:my-skill"]
    manifest["items"] += [skill | {"key": key} for key in ("startup", "skill:", "skill:..", "skill:a/b", "skill:synced")]
    manifest["items"].append(by_key["gitconfig"] | {"backup": "../evil.md"})
    (out / "MANIFEST.json").write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setenv("ASSISTANT_SPEAKER_FOR_C_HOME", str(new_home))
    monkeypatch.setenv("ASSISTANT_SPEAKER_FOR_C_CODEBASE", str(new_home / "Codebase"))
    assert backup.restore(apply=True) == 0
    assert {path.name for path in tmp_path.iterdir()} == {"Users", "global_backup", "linked", "state"}
    assert (new_home / ".claude" / "CLAUDE.md").exists() and (new_home / ".claude/skills/my-skill/SKILL.md").exists()
    assert {path.name for path in new_home.iterdir()} == {".claude", ".gitconfig"}
    assert {path.name for path in (new_home / ".claude" / "skills").iterdir()} == {"my-skill"}
    assert capsys.readouterr().out.count("（位置不對）") == len(wrong) + 5 + 1


def test_restore_never_writes_into_a_linked_skill(home, tmp_path, monkeypatch, capsys):
    """skill 是連結的（例如語音助教自己的，指到程式）：跟著寫過去，改到的是別的地方的檔案。"""
    out = tmp_path / "global_backup" / PLAT
    out.parent.mkdir()
    backup.build(home, out)
    use(monkeypatch, tmp_path)
    (home / ".claude/skills/my-skill/SKILL.md").unlink()
    (home / ".claude/skills/my-skill").rmdir()
    make_link(home / ".claude/skills/my-skill", tmp_path / "linked")
    assert backup.restore(apply=True) == 0
    assert not list((tmp_path / "linked").iterdir())
    assert "略過：skill:my-skill 的 SKILL.md（這台的是連結）" in capsys.readouterr().out


# ---- 還原時換掉這台的檔案 ----

@pytest.fixture
def replaced(home, tmp_path, monkeypatch):
    """備份過之後，這台的 settings.json 又改過。回傳它的位置。"""
    out = tmp_path / "global_backup" / PLAT
    out.parent.mkdir()
    backup.build(home, out)
    use(monkeypatch, tmp_path)
    place = home / ".claude" / "settings.json"
    place.write_text('{"new": true}', encoding="utf-8")
    return place


def test_a_restore_that_fails_leaves_the_file_whole(replaced, monkeypatch):
    def full(source, target, **more):
        raise OSError(errno.ENOSPC, "磁碟滿了")

    with monkeypatch.context() as patch:
        patch.setattr(state, "move", full)
        with pytest.raises(OSError, match="磁碟滿了"):
            backup.restore(apply=True)
    assert replaced.read_text(encoding="utf-8") == '{"new": true}'
    assert not list(replaced.parent.glob("*.tmp"))
    assert backup.restore(apply=True) == 0 and '"x"' in replaced.read_text(encoding="utf-8")


def test_a_restored_file_keeps_its_permissions(replaced, monkeypatch):
    replaced.chmod(0o600)
    mode, given = stat.S_IMODE(replaced.stat().st_mode), []  # Windows 只分能不能寫，所以看的是設回去的值
    monkeypatch.setattr(Path, "chmod", lambda path, mode: given.append((path.name, mode)))
    backup._put_back(replaced, "{}", False, replaced.with_name("old"))
    backup._put_back(replaced.with_name("new.sh"), "", True, replaced.with_name("old.sh"))
    assert given == [("settings.json", mode), ("new.sh", 0o755)]


def test_a_settings_file_that_is_a_link_stays_a_link(replaced, tmp_path):
    """有人把設定檔做成連結，指到自己管理的資料夾：換掉內容，不要換掉連結。"""
    real = tmp_path / "mine.json"
    real.write_bytes(replaced.read_bytes())
    real.chmod(0o600)
    replaced.unlink()
    try:
        replaced.symlink_to(real)
    except OSError:
        pytest.skip("這台 Windows 不能建檔案的符號連結")
    assert backup.restore(apply=True) == 0
    assert replaced.is_symlink() and '"x"' in real.read_text(encoding="utf-8")
    assert state.IS_WINDOWS or real.stat().st_mode & 0o777 == 0o600


@windows_only
def test_a_path_that_just_fits_can_be_restored(tmp_path):
    """先寫的暫存檔名稱比較長，留下來的原檔放得比較深，不能因為它們放不下就失敗。"""
    place = _just_fits(tmp_path, 235, "0123456789012345678.md")
    assert not backup._too_long(place)
    keep = tmp_path / "before-restore" / ("d" * 200) / place.name
    assert backup._too_long(keep)
    backup._put_back(place, "新的", False, keep)
    assert place.read_text(encoding="utf-8") == "新的"
    assert backup._long(keep).read_text(encoding="utf-8") == "很深的檔案\n"
    shutil.rmtree(backup._long(keep.parent))  # 太長的路徑，pytest 自己清不掉


def test_a_file_that_cannot_be_written_does_not_stop_the_others(replaced, home, capsys):
    """唯讀的不動，也不留下多餘的複本；其他的照樣放回去。"""
    before, skill = replaced.read_bytes(), home / ".claude" / "skills" / "my-skill" / "SKILL.md"
    around = set(replaced.parent.iterdir())
    skill.unlink()
    replaced.chmod(0o444)
    assert backup.restore(apply=True) == 1
    said = capsys.readouterr().out
    assert replaced.read_bytes() == before and set(replaced.parent.iterdir()) == around
    assert skill.exists() and backup.UNWRITABLE in said and "有 1 個檔案沒有放回去" in said
    replaced.chmod(0o644)
    assert backup.restore(apply=True) == 0 and '"x"' in replaced.read_text(encoding="utf-8")


def test_the_times_of_other_projects_are_not_lost_while_the_file_is_in_use(home, monkeypatch):
    """讀不到就當成空的話，寫回去時其他專案的時間會全部不見。"""
    backup._mark_project_backup("one")
    record, real, busy = state.state_dir() / backup.PROJECT_TIMES, Path.read_text, 1  # busy：接下來幾次讀不到

    def read(path, *args, **kwargs):
        nonlocal busy
        if path == record and busy:
            busy -= 1
            raise PermissionError(13, "being replaced")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    backup._mark_project_backup("two")  # 剛好在換檔的那一瞬間，等一下就讀得到
    assert set(backup.project_backup_times()) == {"one", "two"}
    busy = float("inf")
    with pytest.raises(PermissionError):
        backup._mark_project_backup("three")
    busy = 0
    assert set(backup.project_backup_times()) == {"one", "two"}


def test_restore_preview_shows_git_config_diff(home, tmp_path, monkeypatch, capsys):
    out = tmp_path / "global_backup" / PLAT
    out.parent.mkdir()
    backup.build(home, out)
    use(monkeypatch, tmp_path)
    with open(out / "home" / ".gitconfig", "a", encoding="utf-8") as config:
        config.write("[core]\n\tsshCommand = something-else\n")
    backup.restore(apply=False)
    assert "+\tsshCommand = something-else" in capsys.readouterr().out


def test_the_command_shown_after_installing_works_from_any_folder(home, tmp_path):
    """安裝程式用完整路徑就能執行，使用者的終端機不一定停在程式的資料夾。"""
    script, *shell = ("windows/install.ps1", state.system_tool("powershell"), "-NoProfile", "-Command") if PLAT == "windows" else ("mac/install.sh", "bash", "-c")
    line = next(line for line in (state.REPO.parent / script).read_text(encoding="utf-8-sig").splitlines() if "選備份位置：" in line)

    def run(command, folder):
        return subprocess.run([*shell, command], cwd=folder, capture_output=True, text=True, encoding="utf-8", errors="replace")

    shown = run(line.replace("$program", f"'{state.REPO}'"), state.REPO).stdout
    command = "cd " + shown.partition("cd ")[2].strip()
    assert command.endswith(" place")
    done = run(command.removesuffix("place") + "status", tmp_path)  # place 會連到 GitHub，換成只看結果的
    assert done.returncode == 0, done.stderr
