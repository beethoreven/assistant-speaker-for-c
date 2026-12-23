import json
import subprocess
import sys
from pathlib import Path

from assistant_arthur.sections import extract

ROOT = Path(__file__).resolve().parent.parent

REPLY = """先看了一下設定檔，跑了幾個指令確認狀態。這段是過程，不用念。

## 我做了什麼

把朗讀改成只念固定區段。

```bash
# 這是 shell 註解，不是標題
uv run pytest
```

### 細節

小標題底下也算在區段裡。

## 測試紀錄

這段不念。

## 我沒做什麼

沒有建 repo，因為公開或私人還沒決定。

## 需要你做什麼

開一個新 session 試 /speak on。
"""


def test_titles_are_shown_but_not_spoken():
    """標題寫在畫面上就好，朗讀只念內容；交接紀錄仍要看得出是哪一段。"""
    spoken = extract(REPLY)
    assert spoken.startswith("把朗讀改成只念固定區段。")
    for title in ("我做了什麼", "我沒做什麼", "需要你做什麼"):
        assert title not in spoken
    assert "沒有建 repo" in spoken and "試 /speak on" in spoken


def test_extract_only_fixed_sections_in_order():
    text = extract(REPLY, titles=True)
    assert text.startswith("我做了什麼。")
    assert "只念固定區段" in text and "小標題底下" in text
    assert "這是 shell 註解" in text  # 程式碼區塊內的 # 不會切斷區段（念的時候會被略過）
    assert "過程，不用念" not in text and "這段不念" not in text
    assert text.index("我沒做什麼。") < text.index("需要你做什麼。")
    assert text.rstrip().endswith("試 /speak on。")


def test_no_sections_means_nothing_to_speak():
    assert extract("一般的回覆，沒有固定標題。\n## 其他標題\n內容") == ""


def _run_prompt_hook(tmp_path, session_id, mode):
    import os

    env = dict(os.environ, XDG_STATE_HOME=str(tmp_path))
    if mode:
        folder = tmp_path / "assistant-arthur" / "speak"
        folder.mkdir(parents=True)
        (folder / session_id).write_text(mode, encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(ROOT / "hooks" / "prompt_hook.py")],
        input=json.dumps({"session_id": session_id, "prompt": "hi"}),
        capture_output=True, text=True, env=env,
    )


def test_prompt_hook_adds_instruction_only_when_speaking(tmp_path):
    on = _run_prompt_hook(tmp_path / "a", "s1", "on")
    assert on.returncode == 0
    context = json.loads(on.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "## 我做了什麼" in context and "## 需要你做什麼" in context

    off = _run_prompt_hook(tmp_path / "b", "s1", None)
    assert off.returncode == 0 and off.stdout.strip() == ""


def test_prompt_hook_never_blocks_on_bad_input(tmp_path):
    import os

    res = subprocess.run(
        [sys.executable, str(ROOT / "hooks" / "prompt_hook.py")],
        input="not json", capture_output=True, text=True,
        env=dict(os.environ, XDG_STATE_HOME=str(tmp_path)),
    )
    assert res.returncode == 0 and res.stdout.strip() == ""
