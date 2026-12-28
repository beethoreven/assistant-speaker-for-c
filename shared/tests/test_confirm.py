"""備份完要從 GitHub 重新下載，跟這台的原檔逐檔比過才算成功。GitHub 是暫存資料夾裡的 bare repo。"""

import subprocess

import pytest

from assistant_speaker_for_c import confirm, github

IN = f"{github.INSIDE}/" if github.INSIDE else ""


def git(*arguments):
    return subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "user.name=t", "-c", "user.email=t@example.com", *map(str, arguments)], check=True, capture_output=True, text=True, encoding="utf-8").stdout


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("ASSISTANT_SPEAKER_FOR_C_CODEBASE", str(tmp_path / "Codebase"))
    remote, work = tmp_path / f"{github.NAME}.git", tmp_path / "work"
    git("init", "-q", "--bare", "-b", "main", remote)
    git("clone", "-q", remote, work)

    def push(files, gone=()):
        for name, text in files.items():
            (work / IN / name).parent.mkdir(parents=True, exist_ok=True)
            (work / IN / name).write_bytes(text.encode())
        for name in gone:
            (work / IN / name).unlink()
        git("-C", work, "add", "-A")
        git("-C", work, "commit", "-qm", "x")
        git("-C", work, "push", "-q", "origin", "HEAD:main")

    push.url = str(remote)
    return push


def sums(**files):
    return {f"a/{name}": confirm.blob(text.encode()) for name, text in files.items()}


def test_only_the_same_files_count_as_a_backup(hub):
    hub({"a/one": "一\n", "a/two": "二\r\n", "a/README.md": "程式寫的說明", "b/other": "別台的"})
    said = confirm.confirm(hub.url, sums(one="一\n", two="二\r\n"), ("a",), frozenset({"a/README.md"}))
    assert "核對過 2 個檔案，跟這台一樣" in said
    for sent, why in ((sums(one="一\n", two="二\n"), "a/two（內容不一樣）"), (sums(one="一\n", two="二\r\n", three="三"), "a/three（GitHub 上沒有）"), (sums(one="一\n"), "a/two（這台沒有）")):
        with pytest.raises(github.GitHubError, match="不一樣") as problem:
            confirm.confirm(hub.url, sent, ("a",), frozenset({"a/README.md"}))
        assert why in str(problem.value) and "再備份一次" in str(problem.value)


def test_every_time_it_is_downloaded_again(hub, tmp_path):
    hub({"a/one": "一"})
    confirm.confirm(hub.url, sums(one="一"))
    hub({"a/one": "被改了"})
    with pytest.raises(github.GitHubError, match="內容不一樣"):
        confirm.confirm(hub.url, sums(one="一"))
    clone = github.state.state_dir() / confirm.FOLDER
    (clone / "HEAD").write_bytes(b"")  # 斷電弄壞的，重新拿一份
    assert "跟這台一樣" in confirm.confirm(hub.url, sums(one="被改了"))
    (tmp_path / f"{github.NAME}.git").rename(tmp_path / "away")
    with pytest.raises(github.GitHubError, match="還不能確定有沒有備份好"):
        confirm.confirm(hub.url, sums(one="被改了"))
