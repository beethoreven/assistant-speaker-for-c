import json

from assistant_arthur import handoff


def _transcript(tmp_path, cwd, n_turns=40):
    entries = []
    for i in range(n_turns):
        entries.append({"type": "user", "message": {"content": f"第 {i} 個要求：" + "請幫我處理這件事情。" * 30}})
        entries.append({
            "type": "assistant",
            "message": {"content": [
                {"type": "tool_use", "name": "Edit", "input": {"file_path": f"{cwd}/src/file{i % 5}.py"}},
                {"type": "tool_use", "name": "Write", "input": {"file_path": "/elsewhere/secret/notes.md"}},
            ]},
        })
        entries.append({
            "type": "assistant",
            "message": {"content": [{"type": "text", "text": f"過程說明不收錄 {i}。\n\n## 我做了什麼\n\n完成第 {i} 步。\n\n## 需要你做什麼\n\n確認第 {i} 步。"}]},
        })
    path = tmp_path / "t.jsonl"
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries), encoding="utf-8")
    return str(path)


def test_build_is_capped_and_keeps_recent_progress(tmp_path):
    cwd = str(tmp_path / "proj")
    doc = handoff.build(_transcript(tmp_path, cwd), cwd)
    assert len(doc) <= handoff.MAX_CHARS
    assert "完成第 39 步" in doc and "過程說明不收錄" not in doc
    assert "第 39 個要求" in doc and "第 0 個要求" not in doc
    assert "src/file0.py" in doc
    assert "/elsewhere" not in doc and "notes.md" in doc  # 專案外的檔案只留檔名


def test_latest_reply_not_yet_in_transcript_is_included(tmp_path):
    cwd = str(tmp_path / "proj")
    doc = handoff.build(_transcript(tmp_path, cwd, 2), cwd, "## 我做了什麼\n\n剛剛才完成的最後一步。")
    assert "剛剛才完成的最後一步" in doc


def test_save_and_latest_exclude_current_session(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    cwd = str(tmp_path / "proj")
    t = _transcript(tmp_path, cwd, 3)
    assert handoff.save("old-session", t, cwd)
    assert handoff.save("current", t, cwd)
    assert handoff.latest(cwd, exclude_session="current").stem == "old-session"
    assert handoff.latest(str(tmp_path / "other")) is None


def test_slash_command_shown_as_typed(tmp_path):
    from assistant_arthur import transcript

    path = tmp_path / "t.jsonl"
    path.write_text(json.dumps({"type": "user", "message": {"content": "<command-message>speak</command-message>\n<command-name>/speak</command-name>\n<command-args>stop</command-args>"}}), encoding="utf-8")
    assert transcript.turns(str(path))[0]["user"] == "/speak stop"


def test_todo_add_done_and_shown_in_latest(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "new-session")
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.chdir(proj)
    cwd = str(proj)

    assert handoff.main(["todo", "add", "做控制台", "做安裝程式", "做控制台"]) == 0
    assert handoff.todos(cwd) == ["做控制台", "做安裝程式"]
    assert handoff.main(["todo", "done", "1"]) == 1  # 不收編號
    assert handoff.main(["todo", "done", "做"]) == 1
    assert handoff.todos(cwd) == ["做控制台", "做安裝程式"]
    assert handoff.main(["todo", "done", "控制台"]) == 0
    assert handoff.todos(cwd) == ["做安裝程式"]
    assert handoff.main(["todo", "done", "已經被別人標掉的"]) == 1

    capsys.readouterr()
    assert handoff.main(["latest"]) == 0  # 沒有上一份紀錄，但有待辦也要讀得到
    assert "做安裝程式" in capsys.readouterr().out

    handoff.save("old-session", _transcript(tmp_path, cwd, 2), cwd)
    capsys.readouterr()
    handoff.main(["latest"])
    out = capsys.readouterr().out
    assert "交接紀錄" in out and "做安裝程式" in out


def test_journal_across_projects_and_limit(tmp_path, monkeypatch):
    import time as _t

    from assistant_arthur import handoff as h

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = h.state.state_dir() / "handoffs"
    for name in ("my-project-aaaa1111", "other-tool-bbbb2222"):
        (root / name).mkdir(parents=True)
        (root / name / "s1.md").write_text(f"# {name} 的紀錄\n", encoding="utf-8")
    (root / "other-tool-bbbb2222" / "todo.md").write_text("- 待辦\n", encoding="utf-8")
    today = _t.strftime("%Y-%m-%d")
    out = h.journal(today)
    assert "專案：my-project" in out and "專案：other-tool" in out and "待辦" not in out
    monkeypatch.setattr(h, "JOURNAL_LIMIT", 5)
    assert "超過上限" in h.journal(today) and "--all" in h.journal(today)
    assert "專案：other-tool" in h.journal(today, force=True)
    assert "沒有任何" in h.journal("2000-01-01")
