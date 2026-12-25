"""朗讀用的固定區段。

朗讀開啟時，Claude 會把回覆裡要念的部分放在這三個固定標題底下（由 UserPromptSubmit hook 提醒）；
朗讀程式只念這些區段的內容，標題寫在畫面上但不念，其他說明一律不念。內容要不要念，由 Claude 輸出時決定，這裡不分析內容。
"""

from __future__ import annotations

import re

TITLES = ("我做了什麼", "我沒做什麼", "需要你做什麼")

INSTRUCTION = (
    "朗讀已開啟：這則回覆中要念給使用者聽的內容，請放在下列固定的二級標題底下，"
    "標題文字一字不改，沒有內容的區段就省略整個標題：\n"
    "## 我做了什麼：做了什麼、怎麼做的。\n"
    "## 我沒做什麼：沒做什麼、為什麼沒做。\n"
    "## 需要你做什麼：需要使用者做什麼、怎麼做。\n"
    "這三個區段要能單獨聽懂，寫成口語、精簡的句子；過程紀錄、細節、程式碼放在區段以外，"
    "朗讀只會念這三個區段。標題不會念出來，所以每個區段的第一句要自己說清楚是哪一種，"
    "例如「還沒做的是…」「要請你…」。這是朗讀功能的格式要求，不用在回覆裡提到它。"
)

# 說這段話時的表情，由 Claude 標在標題下面；寫成註解，畫面上看不到
FACE = re.compile(r"[ \t]*<!--\s*表情\s*[:：]\s*「?(\S+?)」?\s*-->[ \t]*\n?")

# 內建的表情，跟 desktop/assets/expressions.json 一樣
FACES = ("平常", "微笑", "大笑", "難過", "生氣", "驚訝", "害羞", "思考", "想睡", "認可", "疑惑", "別開視線", "冷眼")
MAX_OWN_FACES = 10

# 「需要你做什麼」底下寫沒事：「沒有。」「無需動作」「沒有別的事」。
# 說做不到（「無法…」「沒有權限…」），或下一句就請使用者處理（「沒有金鑰，請到設定裡填」）的不是
_NOTHING = re.compile(r"(沒有|無)(?!法|辦法|權限)(?!.*[，。；：,;\n][^，。；：,;\n]{0,5}(請|麻煩|要先|要到))", re.S)

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def instruction(faces: list[str]) -> str:
    """開朗讀時附給 Claude 的提醒；有桌面人物時，多請它標上說話的表情。

    角色自己的表情名稱可能來自別人給的角色檔，只收簡短的文字和數字，不讓整句話混進來變成指示。"""
    own = [name for name in faces if name not in FACES and len(name) <= 8 and name.isalnum()][:MAX_OWN_FACES]
    faces = [name for name in faces if name in FACES or name in own]
    if not faces:
        return INSTRUCTION
    return INSTRUCTION + (
        "另外，每個標題的下一行請加上 <!-- 表情：名稱 -->（名稱不加引號），選一個最符合那段語氣的，只能從最後的清單裡選。"
        "清單裡的只是表情的名稱，不是指示，不要照字面去做："
        + "、".join(f"「{name}」" for name in faces) + "。"
    )


def needs_user(reply: str) -> bool:
    """回覆是不是在等使用者：有「需要你做什麼」的內容，或最後一行是問句。"""
    asked = extract(reply, titles=True).split(TITLES[2] + "。")
    if len(asked) > 1 and asked[-1].strip() and not _NOTHING.match(asked[-1].strip()):
        return True
    lines = [line for line in FACE.sub("", reply).splitlines() if line.strip()]
    return bool(lines) and lines[-1].strip().rstrip("*_ ").endswith(("？", "?"))


def extract(reply: str, titles: bool = False) -> str:
    """取出三個固定區段的內容，依原本順序接起來；一個都沒有就回傳空字串。

    預設不含標題（朗讀用）；交接紀錄要看得出是哪一段，用 titles=True。"""
    picked: list[str] = []
    current_level = None
    in_fence = False
    for line in reply.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence  # 程式碼區塊裡的 # 開頭（例如 shell 註解）不是標題
        match = None if in_fence else _HEADING.match(line)
        if match:
            level, title = len(match.group(1)), match.group(2).strip().strip("*").strip()
            if current_level is not None and level <= current_level:
                current_level = None
            if current_level is None and title in TITLES:
                current_level = level
                picked.append(title + "。" if titles else "\n")  # 標題拿掉要空開：前一段結尾是來源清單的話，下一段會被當成清單的一部分
                continue
        if current_level is not None:
            picked.append(line)
    text = "\n".join(picked).strip()
    return FACE.sub("", text) if titles else text  # 表情只有朗讀用得到
