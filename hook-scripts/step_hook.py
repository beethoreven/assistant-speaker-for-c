"""Claude Code 的全域 PostToolUse hook（只掛在任務清單工具上）：任務清單換到下一步時念出步驟名稱。

要同時滿足才念：總開關的「念步驟名稱」與「朗讀」都開著，而且這個 session 用 /speak on 開了朗讀。
只念步驟名稱，不念過程說明。任何錯誤都一律放行（exit 0、不輸出）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> None:
    data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    from assistant_speaker_for_c import features, speech, state, steps

    session_id = str(data.get("session_id") or "")
    tool_input = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    if not session_id or not features.switched_on("step_announce"):
        return
    # 就算現在不念（朗讀關著）也要更新清單，之後開朗讀時 advance 才算得出是第幾步
    step = steps.next_step(session_id, str(data.get("tool_name") or ""), tool_input, data.get("tool_response"))
    if step and features.enabled("step_announce") and state.speak_mode(session_id) == "on":
        features.mark_run("step_announce")
        speech.speak_async(steps.announcement(step), session_id)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        try:
            from assistant_speaker_for_c import state

            state.log_error("step_hook", error)
        except Exception:
            pass
    sys.exit(0)
