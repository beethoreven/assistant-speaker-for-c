from assistant_arthur.speech import to_speech_text


def test_strips_markdown_code_tables_and_links():
    reply = """## 結果

**做好了**，請看 [說明文件](https://example.com/docs)。

```bash
rm -rf build
```

| 欄位 | 值 |
|---|---|
| a | b |

- 第一點：設定檔在 `~/.claude/settings.json`
- 第二點：網址 https://example.com 不用念

Sources:
- [Some English title](https://example.com)
"""
    text = to_speech_text(reply)
    assert "做好了" in text and "說明文件" in text
    assert "rm -rf" not in text and "程式碼略過" in text
    assert "表格略過" in text and "| a |" not in text
    assert "http" not in text and "Sources" not in text
    assert "**" not in text and "#" not in text and "`" not in text
    assert ".claude/settings.json" not in text


def test_empty_when_only_code():
    assert to_speech_text("```\nls\n```") == "（程式碼略過。）"


def test_disk_error_falls_back_instead_of_hanging(tmp_path, monkeypatch):
    from assistant_arthur import azure_tts, speech, voices

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(azure_tts, "synthesize", lambda *a: b"audio")
    monkeypatch.setattr(speech.tempfile, "mkstemp", lambda **kw: (_ for _ in ()).throw(OSError("磁碟滿了")))
    spoken = []
    monkeypatch.setattr(speech, "_say", lambda text: spoken.append(text) or 0)
    assert speech._play_voice("要念的內容。", voices.DEFAULT, {}) == 0 and spoken == ["要念的內容。"]


def test_speak_on_says_when_the_main_switch_is_off(tmp_path, monkeypatch, capsys):
    from assistant_arthur import features, speakctl

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s1")
    speakctl.main(["on"])
    assert "總開關" not in capsys.readouterr().out
    features.set_enabled("speak", False)
    speakctl.main(["on"])
    speakctl.main(["status"])
    assert capsys.readouterr().out.count("總開關現在是關的") == 2


def test_cleanup_removes_old_files_but_keeps_todos(tmp_path, monkeypatch):
    import os
    import time

    from assistant_arthur import state

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = state.state_dir()

    def make(name, days):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
        os.utime(path, (time.time() - days * 86400,) * 2)
        return path

    gone = [make("steps/old.json", 20), make("handoffs/a-1/s.md", 91), make("speak-x.mp3", 1), make("runs.json.abc.tmp", 1)]
    kept = [make("steps/new.json", 1), make("handoffs/b-1/s.md", 89), make("handoffs/b-1/todo.md", 400), make("features.json", 400)]
    state.set_speak_mode("s1", "on")
    os.utime(root / "speak" / "s1", (0, 0))
    state.keep_speak_mode("s1")  # 還在用的開關不能被清掉
    state.cleanup()
    assert not any(p.exists() for p in gone) and all(p.exists() for p in kept)
    assert not (root / "handoffs/a-1").exists() and state.speak_mode("s1") == "on"
