from assistant_arthur.langcheck import analyze, verdict

TRADITIONAL_TECH = """這次改了 `hooks/stop_hook.py`，Stop hook 會讀 last_assistant_message。
語言檢查只看說明文字，程式碼和網址 https://code.claude.com/docs/en/hooks 不算。
台灣的使用者看得懂，了解之後再決定要不要開啟 Remote Control 和 MCP server。

```python
print("this whole block is English and should be ignored by the checker")
```

Sources:
- [Claude Code hooks reference documentation page](https://code.claude.com/docs/en/hooks)
- [Another English source title with many words](https://example.com)
"""

ENGLISH = (
    "I found the Stop hook documentation. The hook receives last_assistant_message "
    "and stop_hook_active, and it can block stopping by printing a JSON object with "
    "decision set to block. Multiple hooks run in parallel and the default timeout "
    "is six hundred seconds."
)

SIMPLIFIED = "这个问题我们已经处理好了，接下来会把软件的设定写进专案里面，然后再测试一次语音输出的效果。"


def test_traditional_with_tech_terms_passes():
    assert verdict(TRADITIONAL_TECH, "幫我看一下") is None


def test_single_english_words_do_not_count():
    assert verdict("好，我用 Claude Code 的 Stop hook 做，OK。", "") is None


def test_english_reply_is_blocked():
    reason = verdict(ENGLISH, "幫我查 hook 的規格")
    assert reason and "英文" in reason


def test_english_allowed_when_user_asks():
    assert verdict(ENGLISH, "請用英文寫這段說明") is None
    assert verdict(ENGLISH, "Please summarize the Stop hook docs for me in a few lines.") is None


def test_simplified_reply_is_blocked():
    reason = verdict(SIMPLIFIED, "")
    assert reason and "簡體" in reason


def test_simplified_allowed_when_user_asks_or_project_opts_out():
    assert verdict(SIMPLIFIED, "請給我簡體版") is None
    assert verdict(SIMPLIFIED, "", mode="no-simplified") is None
    assert verdict(ENGLISH, "", mode="no-simplified") is not None
    assert verdict(ENGLISH, "", mode="off") is None


def test_taiwan_specific_characters_are_not_simplified():
    stats = analyze("台灣、了解、干擾、皇后、裡面、只有、乾淨" * 3)
    assert stats.simplified_chars == 0


def test_short_reply_is_not_checked():
    assert verdict("Done. Pushed to main.", "") is None


def test_merely_mentioning_english_does_not_exempt():
    assert verdict(ENGLISH, "回應突然變英文的問題要怎麼處理") is not None
