"""金鑰檔防護的開關。關掉和暫時開放只有使用者能做，由 App 的按鈕或使用者親手輸入的 /auto-block-credential 執行；Claude 執行會被防護擋下。

用法：credentialctl [open 90|open 2h|close|status|on|off]
  open    暫時開放：這段時間 Claude 要打開金鑰檔時會先問你。數字是分鐘，加 h 是小時，最長 24 小時，時間到自動關
  close   提早結束開放
  off     關掉整個防護。之後要再打開，用 /assistant-speaker-for-c on 金鑰檔防護，或在 App 的總覽頁打開
"""

from __future__ import annotations

import sys
import time

from assistant_speaker_for_c import credential_guard, features


def status() -> str:
    if not features.switched_on(features.GUARD):
        return "金鑰檔防護沒有打開。要打開的話，用 /assistant-speaker-for-c on 金鑰檔防護，或在語音助教的總覽頁打開。"
    if until := credential_guard.open_until():
        return f"暫時開放到 {time.strftime('%m/%d %H:%M', time.localtime(until))}，這段時間 Claude 要打開金鑰檔會先問你。"
    return "防護開著：Claude 可以找金鑰檔，不能打開。"


def main(argv: list[str]) -> int:
    command, *rest = argv or ["status"]
    if command == "open":
        if not features.switched_on(features.GUARD):
            print(status())
            return 1
        duration = credential_guard.seconds(rest[0] if rest else "60")
        if not duration:
            print("時間寫分鐘（例如 60）或小時（例如 2h），最長 24 小時。")
            return 1
        credential_guard.open_for(duration)
    elif command == "close":
        credential_guard.close()
    elif command in ("on", "off"):
        try:
            features.switch_guard(command == "on")
        except ValueError as error:
            print(error)
            return 1
        if command == "off":
            print("金鑰檔防護關掉了，Claude 打開金鑰檔不會再被擋。要再打開，用 /assistant-speaker-for-c on 金鑰檔防護，或在語音助教的總覽頁打開。")
            return 0
        print(status() + credential_guard.TURNED_ON)
        return 0
    elif command != "status":
        print(__doc__)
        return 1
    print(status())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
