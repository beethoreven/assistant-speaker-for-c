"""一鍵安裝：hook 合併可重複執行、不動到使用者原有的 hook。"""

import json

from assistant_arthur import install


def test_merge_adds_missing_and_is_idempotent():
    settings = {"hooks": {"PreToolUse": [{"matcher": ".*", "hooks": [{"type": "command", "command": "guard"}]}]}}
    assert install.merge_hooks(settings) == ["Stop", "UserPromptSubmit", "PostToolUse"]
    assert install.merge_hooks(settings) == []
    assert settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "guard"
    post = settings["hooks"]["PostToolUse"][0]
    assert post["matcher"] == "mcp__ccd_turn__update_plan|TodoWrite"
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



def test_merge_updates_moved_repo_path():
    """repo 搬了位置或換了電腦：認得是我們的 hook（檔名），把舊路徑換成新的，不另外加一條。"""
    settings = {}
    install.merge_hooks(settings)
    stop = settings["hooks"]["Stop"][0]["hooks"][0]
    stop["command"] = '"/old/place/.venv/bin/python" "/old/place/hooks/stop_hook.py" || true'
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
