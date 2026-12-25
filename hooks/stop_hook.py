"""Claude Code 的全域 Stop hook：Claude 每次回完話時執行。

1. 語言檢查：回覆主要是英文或簡體時，退回去請 Claude 用繁體中文重寫（最多一次）。
2. 交接紀錄：每次回完話覆寫這個 session 的精簡交接檔，和今天的那一份（見 assistant_arthur/handoff.py）。
3. 桌面人物：告訴它 Claude 做完了，或需要使用者處理（不花額度）。
4. 朗讀：這個 session 開了朗讀（/speak）就在背景念出回覆裡的三個固定區段。
   在人物旁邊問的，不管有沒有 /speak 都由人物說出來；朗讀的總開關關著時，只用字幕顯示。

任何錯誤都一律放行（exit 0、不輸出），絕不能因為這支程式壞掉而卡住每個 session。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


SHORT = 600  # 在人物旁邊問、回覆卻沒有分區段時，最多說這麼多字


def _debug_dump(raw: str) -> None:
    from assistant_arthur import state

    if (state.state_dir() / "debug").exists():
        (state.state_dir() / "last-stop-input.json").write_text(raw, encoding="utf-8")


def main() -> None:
    raw = sys.stdin.buffer.read().decode("utf-8")
    _debug_dump(raw)
    data = json.loads(raw)

    from assistant_arthur import avatar, features, handoff, langcheck, sections, speech, state, transcript

    session_id = str(data.get("session_id") or "")
    transcript_path = str(data.get("transcript_path") or "")
    reply = data.get("last_assistant_message") or ""
    if session_id and transcript_path:
        state.remember_transcript(session_id, transcript_path)

    # 已經是被退回後的重寫，就不再檢查，避免無限循環。沒有人在看的自動執行（claude -p）也不檢查：輸出是給腳本讀的。
    watched = os.environ.get("CLAUDE_CODE_SESSION_ATTENDED") != "0"
    if watched and not data.get("stop_hook_active") and features.enabled("langcheck"):
        features.mark_run("langcheck")
        reason = None
        try:
            mode = os.environ.get("ASSISTANT_ARTHUR_LANGCHECK", "on")
            reason = langcheck.verdict(reply, "", mode)
            if reason and transcript_path:  # 要擋時才讀對話紀錄，看使用者是不是本來就要英文／簡體
                prompt = transcript.last_user_prompt(transcript_path)
                reason = langcheck.verdict(reply, prompt, mode)
        except Exception as error:  # 語言檢查壞了不影響朗讀
            state.log_error("langcheck", error)
        if reason:
            print(json.dumps({"decision": "block", "reason": reason}))
            return  # 這一版不念，等重寫後的版本

    # 交接紀錄：純程式整理，每次回完話覆寫一份，不花額度
    try:
        if features.enabled("handoff"):
            features.mark_run("handoff")
            handoff.save(session_id, transcript_path, str(data.get("cwd") or ""), reply)
    except Exception as error:
        state.log_error("handoff", error)

    asked_here = False
    try:
        asked_here = avatar.work(session_id, "asking" if sections.needs_user(reply) else "done")
    except Exception as error:
        state.log_error("avatar", error)

    # 總開關關掉朗讀時，各 session 的 /speak on 都不生效（但 next 的狀態照常推進）
    speak = state.speak_mode(session_id) if session_id else "off"
    if asked_here and reply:
        spoken = sections.extract(reply) or reply[:SHORT]
        if features.enabled("speak"):
            features.mark_run("speak")
            speech.speak_async(spoken, session_id)
        else:
            avatar.caption(speech.plain(speech.to_speech_text(spoken)))
        if speak == "once":
            state.set_speak_mode(session_id, "off")
        return
    if not features.enabled("speak") and speak in ("on", "once"):
        return
    if speak == "next-pending":
        # /speak next 那一輪本身的回覆（「已設定…」）不念，從下一輪開始
        state.set_speak_mode(session_id, "once")
    elif speak in ("on", "once") and reply:
        if speak == "once":
            state.set_speak_mode(session_id, "off")
        else:
            state.keep_speak_mode(session_id)
        # 只念三個固定區段（我做了什麼／我沒做什麼／需要你做什麼）；沒有就不念
        spoken = sections.extract(reply)
        if spoken:
            features.mark_run("speak")
            speech.speak_async(spoken, session_id)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        try:
            from assistant_arthur import state

            state.log_error("stop_hook", error)
        except Exception:
            pass
    sys.exit(0)
