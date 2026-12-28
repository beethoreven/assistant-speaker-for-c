import json
import os
import time
from datetime import datetime, timedelta

from assistant_speaker_for_c import handoff, state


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
    from assistant_speaker_for_c import transcript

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
    assert out.startswith(handoff.RECORD) and handoff.RECORD not in handoff.latest(cwd).read_text(encoding="utf-8")  # 說明是印的時候才加的


def test_journal_across_projects_and_limit(tmp_path, monkeypatch):
    import time as _t

    from assistant_speaker_for_c import handoff as h

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = h.state.state_dir() / "handoffs"
    for name in ("my-project-aaaa1111", "other-tool-bbbb2222"):
        (root / name).mkdir(parents=True)
        (root / name / "s1.md").write_text(f"# {name} 的紀錄\n", encoding="utf-8")
    (root / "other-tool-bbbb2222" / "todo.md").write_text("- 待辦\n", encoding="utf-8")
    today = _t.strftime("%Y-%m-%d")
    out = h.journal(today)
    assert out.startswith(h.RECORD) and "專案：my-project" in out and "專案：other-tool" in out and "待辦" not in out
    monkeypatch.setattr(h, "JOURNAL_LIMIT", 5)
    assert "超過上限" in h.journal(today) and "--all" in h.journal(today)
    assert "專案：other-tool" in h.journal(today, force=True)
    assert "沒有任何" in h.journal("2000-01-01")


def test_a_newer_todo_list_does_not_hide_the_last_record(tmp_path, monkeypatch, capsys):
    """勾掉一項待辦之後，待辦清單比交接紀錄新。"""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "new-session")
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.chdir(proj)
    record = handoff.save("old-session", _transcript(tmp_path, str(proj), 2), str(proj))
    os.utime(record, (time.time() - 60, time.time() - 60))
    handoff.main(["todo", "add", "補上退款測試", "更新說明"])
    handoff.main(["todo", "done", "更新說明"])
    capsys.readouterr()
    assert handoff.main(["latest"]) == 0
    out = capsys.readouterr().out
    assert "完成第 1 步" in out and out.count("補上退款測試") == 1
    handoff.main(["list"])
    assert capsys.readouterr().out.count(" 字") == 1


def test_compact_summary_is_not_something_the_user_asked_for(tmp_path):
    entries = [
        {"type": "user", "message": {"content": "幫我重構結帳頁，紀錄裡的 <task-notification> 不用管"}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "好，開始做。"}]}},
        {"type": "user", "isCompactSummary": True, "isVisibleInTranscriptOnly": True, "message": {"content": "This session is being continued"}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "## 我做了什麼\n\n結帳頁改好了。"}]}},
        {"type": "user", "message": {"content": "<task-notification>\n<summary>Background command completed</summary>\n</task-notification>"}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "背景的測試也過了。"}]}},
    ]
    path = tmp_path / "t.jsonl"
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries), encoding="utf-8")
    doc = handoff.build(str(path), str(tmp_path / "proj"))
    assert "- 幫我重構結帳頁" in doc and "結帳頁改好了" in doc
    assert "being continued" not in doc and "Background command" not in doc


def _added(prompt, kind="human"):
    """在 Claude 做事途中送出的訊息：記成附件，不是一般的使用者訊息。"""
    return {"type": "attachment", "attachment": {"type": "queued_command", "commandMode": "prompt", "prompt": prompt, "origin": {"kind": kind}}}


def test_what_the_user_adds_while_claude_is_working_is_kept(tmp_path):
    from assistant_speaker_for_c import transcript

    path = tmp_path / "t.jsonl"
    entries = [
        {"type": "user", "message": {"content": "幫我重構結帳頁"}, "timestamp": "2026-01-01T00:00:00Z"},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "先看程式。"}, {"type": "tool_use", "name": "Read", "input": {}}]}},
        _added("順便把運費改成免運<system-reminder>系統的話</system-reminder>"),
        _added([{"type": "image", "source": {}}, {"type": "text", "text": "照這張圖排"}]),
        _added("<cross-session-message>別的對話說的</cross-session-message>", "peer"),
        _added("<task-notification>測試跑完了</task-notification>", "task-notification"),
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "結帳頁改好了。"}]}},
    ]
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries), encoding="utf-8")
    doc = handoff.build(str(path), str(tmp_path / "proj"))
    asked = [line for line in doc.splitlines() if line.startswith("- ")]
    assert asked == ["- 幫我重構結帳頁", "- 順便把運費改成免運", "- 照這張圖排"]
    # 還是同一輪：朗讀和進度取到的回覆不變
    (turn,) = transcript.turns(str(path))
    assert transcript.final_text(turn["blocks"]) == "結帳頁改好了。"
    # 背景通知開始的那一輪，途中說的也算
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in [
        {"type": "user", "message": {"content": "<task-notification>測試跑完了</task-notification>"}}, _added("先不要發布")]), encoding="utf-8")
    assert transcript.last_user_prompt(str(path)) == "先不要發布"
    # 壓縮過的對話，開頭就是途中說的話
    path.write_text(json.dumps(_added("先不要發布"), ensure_ascii=False), encoding="utf-8")
    assert transcript.last_user_prompt(str(path)) == "先不要發布"


def test_a_transcript_that_starts_with_a_summary_is_still_saved(tmp_path, monkeypatch):
    """從壓縮過的對話分支出來的，紀錄檔開頭就是摘要，前面沒有使用者說的話。"""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    cwd = str(tmp_path / "shop")
    path = tmp_path / "t.jsonl"
    entries = [
        {"type": "user", "isCompactSummary": True, "message": {"content": "This session is being continued"}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "## 我做了什麼\n\n結帳頁改好了。"}]}},
    ]
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries), encoding="utf-8")
    doc = handoff.save("s1", str(path), cwd).read_text(encoding="utf-8")
    assert "結帳頁改好了" in doc and "being continued" not in doc
    # 沒有內容可以留的不存，不然它最新，會蓋住上一份真正的紀錄
    entries[1]["message"]["content"][0]["text"] = "好的。"
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries), encoding="utf-8")
    assert handoff.save("s2", str(path), cwd) is None and handoff.latest(cwd).stem == "s1"


def test_reading_waits_for_a_record_that_is_being_replaced(tmp_path, monkeypatch, capsys):
    """Windows 上別的對話正在換掉檔案的那一瞬間讀不到，等一下就好。"""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "new-session")
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.chdir(proj)
    handoff.save("s1", _transcript(tmp_path, str(proj), 2), str(proj))
    handoff.main(["todo", "add", "補測試"])
    real, seen = type(proj).read_text, set()

    def busy_once(self, *args, **kwargs):
        if self.suffix == ".md" and self.name not in seen:
            seen.add(self.name)
            raise PermissionError(13, "being replaced")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(type(proj), "read_text", busy_once)
    for command in (["latest"], ["list"], ["journal"], ["journal", "proj"], ["todo", "list"]):
        seen.clear()
        assert handoff.main(command) == 0
    assert "補測試" in capsys.readouterr().out


def test_worktrees_share_the_records_of_their_project(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "new-session")
    main = tmp_path / "shop"
    fox, owl = (main / ".claude" / "worktrees" / name for name in ("brave-fox", "calm-owl"))
    owl.mkdir(parents=True)
    saved = handoff.save("s1", _transcript(tmp_path, str(fox), 2), str(fox))
    assert saved.parent == handoff.project_dir(str(main)) and saved.parent.name.startswith("shop-")
    doc = saved.read_text(encoding="utf-8")
    assert doc.startswith("# 交接紀錄：shop（worktree：brave-fox）") and "- src/file0.py" in doc
    assert handoff.latest(str(main)) == handoff.latest(str(owl)) == saved
    # submodule、子資料夾自己一份，在 worktree 裡開的也對到同一份
    assert handoff.project_dir(str(fox / "backend")) == handoff.project_dir(str(main / "backend")) != saved.parent


def test_records_kept_under_a_worktree_name_are_still_found(tmp_path, monkeypatch, capsys):
    """以前每個 worktree 各有自己的資料夾，worktree 已經刪掉也要找得到。"""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "new-session")
    main = tmp_path / "shop"
    main.mkdir()
    monkeypatch.chdir(main)
    old = state.state_dir() / "handoffs" / handoff._folder_name(str(main / ".claude" / "worktrees" / "brave-fox"))
    other = state.state_dir() / "handoffs" / handoff._folder_name(str(tmp_path / "blog" / ".claude" / "worktrees" / "brave-fox"))
    for folder, text in ((old, "結帳頁"), (other, "別的專案")):
        folder.mkdir(parents=True)
        (folder / "s0.md").write_text(f"# {text}\n", encoding="utf-8")
        (folder / "todo.md").write_text(f"- {text}要測試\n- {text}要寫說明\n", encoding="utf-8")
    assert handoff.main(["latest"]) == 0
    out = capsys.readouterr().out
    assert "# 結帳頁" in out and "結帳頁要測試" in out and "別的專案" not in out
    assert handoff.main(["todo", "add", "新的一項"]) == 0
    assert handoff.main(["todo", "done", "結帳頁要測試", "新的一項"]) == 0
    assert handoff.todos(str(main)) == ["結帳頁要寫說明"]


def _day_transcript(tmp_path, turns):
    """turns：（幾天前, 使用者說的話, Claude 的回覆）。"""
    path = tmp_path / "days.jsonl"
    with path.open("w", encoding="utf-8") as fh:
        for days, said, reply in turns:
            stamp = (datetime.now().astimezone() - timedelta(days=days)).isoformat()
            fh.write(json.dumps({"type": "user", "timestamp": stamp, "message": {"content": said}}, ensure_ascii=False) + "\n")
            fh.write(json.dumps({"type": "assistant", "timestamp": stamp, "message": {"content": [{"type": "text", "text": reply}]}}, ensure_ascii=False) + "\n")
    return str(path)


def test_journal_keeps_each_day_of_a_long_conversation(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    cwd = str(tmp_path / "shop")
    today = datetime.now().date()
    yesterday = today - timedelta(days=1)

    class Yesterday(handoff.date):
        @classmethod
        def today(cls):
            return yesterday

    big = (1, "昨天的大功能", "## 我做了什麼\n\n結帳頁改好了。")
    with monkeypatch.context() as patch:
        patch.setattr(handoff, "date", Yesterday)
        saved = handoff.save("s1", _day_transcript(tmp_path, [big]), cwd)
    handoff.save("s1", _day_transcript(tmp_path, [big, (0, "再跑一次測試", "## 我做了什麼\n\n測試通過。")]), cwd)
    handoff.save("s1", _day_transcript(tmp_path, [big, (0, "再跑一次測試", "## 我做了什麼\n\n測試通過。"), (0, "寫說明", "好了。")]), cwd)

    assert [name for name, _ in handoff.day_records(yesterday.isoformat())] == ["shop"]
    before, now = handoff.journal(yesterday.isoformat()), handoff.journal(today.isoformat())
    assert "昨天的大功能" in before and "結帳頁改好了" in before and "測試通過" not in before
    assert "再跑一次測試" in now and "測試通過" in now and "寫說明" in now and "結帳頁" not in now and "大功能" not in now
    assert now.count("專案：shop") == 1  # 同一天只算一份
    # 接手用的還是整段對話
    assert handoff.latest(cwd) == saved and "昨天的大功能" in saved.read_text(encoding="utf-8")


def test_journal_still_reads_records_from_before_daily_copies(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    folder = state.state_dir() / "handoffs" / "shop-12345678"
    folder.mkdir(parents=True)
    (folder / "s1.md").write_text("舊的\n", encoding="utf-8")
    moment = time.mktime((2026, 12, 1, 15, 0, 0, 0, 0, -1))
    os.utime(folder / "s1.md", (moment, moment))
    assert [path.name for _, path in handoff.day_records("2026-12-01")] == ["s1.md"]


def test_a_turn_finished_after_midnight_belongs_to_the_new_day(tmp_path, monkeypatch):
    """最後一則回覆還沒寫進對話紀錄，前面的時間都是昨天。"""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    path = _day_transcript(tmp_path, [(1, "跑完整的測試", "開始跑。")])
    handoff.save("s1", path, str(tmp_path / "shop"), "## 我做了什麼\n\n測試全部通過。")
    assert "測試全部通過" in handoff.journal(datetime.now().date().isoformat())


def test_each_edited_file_is_resolved_once(tmp_path, monkeypatch):
    cwd = str(tmp_path / "proj")
    path, calls, real = _transcript(tmp_path, cwd, 40), [], handoff._relative
    monkeypatch.setattr(handoff, "_relative", lambda *args: calls.append(args) or real(*args))
    doc = handoff.build(path, cwd)
    assert len(calls) == 6
    assert doc.index("- src/file0.py") < doc.index("- notes.md") < doc.index("- src/file1.py")


def test_only_listed_todo_files_can_be_ticked_off(tmp_path, monkeypatch):
    """別的資料夾裡的 todo.md 可能有標題和說明，寫回去會不見。"""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    outside = tmp_path / "other"
    outside.mkdir()
    (outside / "todo.md").write_text("# 標題\n\n- 第一項\n- 第二項\n", encoding="utf-8")
    before = (outside / "todo.md").read_bytes()
    root = state.state_dir() / "handoffs"
    assert not handoff.finish_todo_at(root / str(outside) / "todo.md", 0, "第一項")
    assert not handoff.finish_todo_at(root / ".." / ".." / ".." / "other" / "todo.md", 0, "第一項")
    assert (outside / "todo.md").read_bytes() == before
    mine = handoff.project_dir(str(tmp_path / "proj")) / "todo.md"
    handoff.add_todos(mine, ["第一項", "第二項"])
    assert handoff.finish_todo_at(mine, 0, "第一項") and handoff._read_todos(mine) == ["第二項"]
