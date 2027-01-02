"""用量在兩台電腦之間同步。遠端是暫存資料夾裡的 bare repo。"""

import json
import subprocess
import time
from datetime import datetime, timedelta, timezone

import pytest

from assistant_speaker_for_c import features, github, state, token_report, token_usage as tu, tokenctl, usage_sync

NOW = datetime.now(timezone.utc).replace(minute=5, second=0, microsecond=0)
RESET = (NOW + timedelta(days=3)).isoformat()


def git(*arguments):
    return subprocess.run(["git", *map(str, arguments)], check=True, capture_output=True, text=True, encoding="utf-8").stdout


def line(mid, hours):
    return json.dumps({"type": "assistant", "timestamp": (NOW + timedelta(hours=hours)).isoformat(), "cwd": "/x",
                       "message": {"id": mid, "model": "claude-opus-5-5", "usage": {"output_tokens": 1_000_000}}})


@pytest.fixture
def at(tmp_path, monkeypatch):
    """go(電腦) 換到那一台：各有自己的家目錄和狀態資料夾，備份在同一個地方。"""
    remote = tmp_path / "backup.git"
    git("init", "-q", "--bare", "-b", "main", remote)
    monkeypatch.setattr(github, "place", lambda: {"owner": "t", "name": "t", "email": "t@example.com", "url": str(remote)})
    monkeypatch.setattr(github, "require_private", lambda url: None)
    monkeypatch.setattr(usage_sync, "_job", {"running": False, "tried": 0.0, "problem": ""})
    monkeypatch.setattr(usage_sync, "FRESH", 0)

    def go(computer):
        home = tmp_path / computer
        for key, value in (("HOME", home), ("USERPROFILE", home), ("XDG_STATE_HOME", home / "state"), ("ASSISTANT_SPEAKER_FOR_C_CODEBASE", home / "Codebase")):
            monkeypatch.setenv(key, str(value))
        monkeypatch.setattr(state, "platform_name", lambda: computer)
        features.set_enabled("usage_sync", True)
        return home

    return go


def talk(home, session, *lines, project="demo"):
    folder = home / "Codebase" / project
    folder.mkdir(parents=True, exist_ok=True)
    path = home / ".claude" / "projects" / tu.encode(str(folder)) / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join([json.dumps({"type": "custom-title", "customTitle": f"{session} 的標題"}), *lines]) + "\n", encoding="utf-8")
    return path


def week():
    return token_report.report(tokenctl.ledger(), "week", NOW)


def test_both_computers_see_every_conversation_and_share_one_official_number(at, tmp_path):
    talk(at("windows"), "win", line("w1", -2), line("w2", -1.5))
    usage_sync.hourly()
    home = at("mac")
    talk(home, "mac", line("m1", -2))
    tokenctl.observe({"week": {"percent": 30, "resets_at": RESET}}, NOW)
    assert week()["total"]["share"]["week"] == pytest.approx(0.3)  # 還沒拿到 Windows 的，全部算在這台
    usage_sync.hourly()
    usage_sync.refresh()
    rows = {s["title"]: (s["project"], s["machine"], s["share"]["week"]) for s in week()["sessions"]}
    assert rows == {"win 的標題": ("demo", "Windows", pytest.approx(0.2)), "mac 的標題": ("demo", "", pytest.approx(0.1))}
    assert usage_sync.status() == {"on": True, "problem": "", "machines": [{"name": "Windows", "last": pytest.approx((NOW - timedelta(hours=1.5)).timestamp())}]}
    at("windows")
    usage_sync.refresh()
    assert {s["machine"]: s["share"]["week"] for s in week()["sessions"]} == {"": pytest.approx(0.2), "Mac": pytest.approx(0.1)}  # 官方數字也帶過來了
    assert git("--git-dir", tmp_path / "backup.git", "branch", "--list") == ""  # 不是分支


def test_nothing_is_sent_without_new_use(at, monkeypatch):
    home = at("mac")
    talk(home, "a", line("m1", -2))
    usage_sync.hourly()
    sent = []
    monkeypatch.setattr(usage_sync, "push", lambda: sent.append(1))
    usage_sync.hourly()
    assert sent == []
    talk(home, "a", line("m1", -2), line("m2", -1))
    usage_sync.hourly()
    assert sent == [1]


def test_a_failed_upload_is_complete_the_next_time(at, monkeypatch):
    home = at("windows")
    talk(home, "a", line("m1", -2))
    with monkeypatch.context() as broken:
        def refuse(url):
            raise github.GitHubError("連不上")
        broken.setattr(github, "require_private", refuse)
        usage_sync.hourly()
    assert usage_sync.status()["problem"] == "連不上"
    talk(home, "b", line("m2", -1))
    usage_sync.hourly()
    assert usage_sync.status()["problem"] == ""
    at("mac")
    usage_sync.refresh()
    assert len(week()["sessions"]) == 2


def test_the_last_copy_is_used_while_offline(at, monkeypatch):
    talk(at("windows"), "a", line("m1", -2))
    usage_sync.hourly()
    at("mac")
    usage_sync.refresh()
    monkeypatch.setattr(github, "place", lambda: {"owner": "t", "url": "/nowhere/at/all"})
    usage_sync.refresh()
    assert usage_sync.status()["problem"] and len(week()["sessions"]) == 1


def test_use_survives_deleted_conversations(at):
    path = talk(at("mac"), "a", line("m1", -2), line("m2", -1))
    usage_sync.hourly()
    before = week()
    path.unlink()
    usage_sync.hourly()
    after = week()
    assert after["total"]["cost"] == pytest.approx(before["total"]["cost"]) == pytest.approx(40)
    assert after["sessions"][0]["title"] == "a 的標題" and after["sessions"][0]["machine"] == ""


def test_switched_off_nothing_leaves_and_nothing_else_is_shown(at, tmp_path):
    talk(at("windows"), "a", line("m1", -2))
    usage_sync.hourly()
    talk(at("mac"), "b", line("m2", -2))
    usage_sync.refresh()
    features.set_enabled("usage_sync", False)
    usage_sync.hourly()
    assert [s["title"] for s in week()["sessions"]] == ["b 的標題"]
    assert len(git("--git-dir", tmp_path / "backup.git", "for-each-ref").splitlines()) == 1


def test_only_numbers_titles_and_project_names_are_sent(at):
    talk(at("mac"), "a", json.dumps({"type": "user", "message": {"role": "user", "content": "說過的話"}}), line("m1", -2))
    talk(at("mac"), "b", json.dumps({"type": "custom-title", "customTitle": "sk-ant-api03-" + "aB3" * 30}), line("m2", -2))
    usage_sync.hourly()
    text = usage_sync._mine().read_text(encoding="utf-8")
    assert "說過的話" not in text and "sk-ant" not in text and "Codebase" not in text and "a 的標題" in text


def test_a_file_from_an_unknown_version_is_skipped(at):
    at("mac")
    talk(at("mac"), "b", line("m2", -2))
    folder = usage_sync._others()
    folder.mkdir(parents=True)
    (folder / "abc.json").write_text('{"format": 99, "sessions": [{}]}', encoding="utf-8")
    (folder / "abd.json").write_text('{"format": 1, "sessions": [{"id": 1}]}', encoding="utf-8")
    assert len(week()["sessions"]) == 1


def test_the_page_does_not_wait_forever(at, monkeypatch):
    at("mac")
    monkeypatch.setattr(usage_sync, "PAGE_WAIT", 0.1)
    monkeypatch.setattr(usage_sync, "pull", lambda: time.sleep(0.6))
    began = time.monotonic()
    usage_sync.refresh()
    assert time.monotonic() - began < 0.5
    while usage_sync._job["running"]:
        time.sleep(0.05)
