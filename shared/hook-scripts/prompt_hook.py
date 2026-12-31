"""Claude Code 的全域 UserPromptSubmit hook：使用者每次送出訊息時執行。

1. 這個 session 開了朗讀時，提醒 Claude 把要念的內容放在三個固定標題底下（見 assistant_speaker_for_c/sections.py）。
   沒開朗讀就什麼都不輸出，不增加任何 context。
2. 開了桌面人物時，告訴它 Claude 開始處理了（不花額度）。這句話是在人物旁邊輸入的，就一律請 Claude 分好區段，
   因為回覆要由人物說出來。

任何錯誤都一律放行（exit 0、不輸出），絕不能擋住使用者送出的訊息。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> None:
    data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    from assistant_speaker_for_c import avatar, features, sections, state

    session_id = str(data.get("session_id") or "")
    asked_here = False
    try:
        asked_here = avatar.work(session_id, "thinking", str(data.get("prompt") or ""))
    except Exception as error:  # 人物壞了不影響朗讀的提醒
        state.log_error("avatar", error)
    if session_id and state.speak_mode(session_id) == "silent":
        state.set_speak_mode(session_id, "off")  # 關掉的是上一輪
    speaking = session_id and features.enabled("speak") and state.speak_mode(session_id) in ("on", "once", "next-pending")
    if speaking or asked_here:
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "UserPromptSubmit",
                        "additionalContext": sections.instruction(avatar.faces()),
                    }
                }
            )
        )


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        try:
            from assistant_speaker_for_c import state

            state.log_error("prompt_hook", error)
        except Exception:
            pass
    sys.exit(0)
