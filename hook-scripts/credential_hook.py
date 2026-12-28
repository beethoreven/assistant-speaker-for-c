"""Claude Code 的全域 PreToolUse hook：金鑰檔防護（見 assistant_speaker_for_c/credential_guard.py）。

打開這個功能才會寫進 Claude Code 的設定檔，每個動作之前都會跑。放行時什麼都不輸出。
看不懂送來的內容、或程式自己出錯時，改成問使用者，不能放行。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> None:
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        from assistant_speaker_for_c import credential_guard

        answer = credential_guard.decide(data)
    except Exception as error:
        answer = ("ask", f"金鑰檔防護沒辦法檢查這個動作（{type(error).__name__}），要你同意才會執行。")
    if not answer:
        return
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": answer[0], "permissionDecisionReason": answer[1]}}), flush=True)
    if answer[0] == "deny":
        from assistant_speaker_for_c import features

        features.mark_run(credential_guard.KEY)  # 只記時間，不記是哪個指令


if __name__ == "__main__":
    try:
        main()
    except Exception:  # 已經回答完了，只剩記時間沒做成
        pass
    sys.exit(0)
