"""檢查 Claude 的回覆是不是「該用繁體中文卻變成英文或簡體」。

判斷只看說明文字：程式碼、網址、路徑、Sources 清單這些本來就會是英文的部分先拿掉。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

# 英文說明文字佔比達到這個門檻才算「回覆變英文」。
ENGLISH_RATIO_THRESHOLD = 0.70
# 說明文字太短（例如只回一個指令或 OK）不檢查。
MIN_UNITS = 30
# 簡體分數達到這個門檻、且簡體特徵字夠多，才算「回覆變簡體」。
SIMPLIFIED_SCORE_THRESHOLD = 0.30
MIN_SIMPLIFIED_CHARS = 5

_FENCE = re.compile(r"^(```|~~~).*?^\1[^\n]*$", re.S | re.M)
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_URL = re.compile(r"https?://\S+|www\.\S+")
_EMAIL = re.compile(r"\S+@\S+\.\S+")
_HTML_TAG = re.compile(r"<[^>\n]+>")
_PATH = re.compile(r"(?:~|\.{1,2})?(?:/[\w.@~+-]+)+/?|\b[\w-]+(?:\.[A-Za-z0-9]{1,5})+\b", re.ASCII)
_SOURCES = re.compile(r"^\s*(?:Sources|資料來源|參考資料)\s*[:：].*\Z", re.S | re.M)
_EN_WORD = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")
_HAN = re.compile(r"[㐀-䶿一-鿿豈-﫿]")


def prose_only(text: str) -> str:
    """拿掉不算數的部分，只留說明文字。"""
    text = _SOURCES.sub("", text)
    text = _FENCE.sub(" ", text)
    text = _INLINE_CODE.sub(" ", text)
    text = _MD_LINK.sub(r"\1", text)
    text = _URL.sub(" ", text)
    text = _EMAIL.sub(" ", text)
    text = _HTML_TAG.sub(" ", text)
    text = _PATH.sub(" ", text)
    return text


@dataclass(frozen=True)
class LangStats:
    english_words: int
    han_chars: int
    simplified_chars: int
    traditional_chars: int

    @property
    def units(self) -> int:
        return self.english_words + self.han_chars

    @property
    def english_ratio(self) -> float:
        return self.english_words / self.units if self.units else 0.0

    @property
    def simplified_score(self) -> float:
        total = self.simplified_chars + self.traditional_chars
        return self.simplified_chars / total if total else 0.0


@lru_cache(maxsize=1)
def _converters():
    import opencc

    return opencc.OpenCC("s2t"), opencc.OpenCC("t2s")


# OpenCC 會把這些字轉成別的繁體字，但它們在台灣的繁體文章裡本來就常用，不算簡體。
_TW_VALID = set("台干后里吃范冲余征准丑斗伙划云舍朴咸涂熏姜")


@lru_cache(maxsize=8192)
def _char_kind(ch: str) -> int:
    """1 = 像簡體（轉繁會變）、-1 = 像繁體（轉簡會變）、0 = 兩邊通用。"""
    if ch in _TW_VALID:
        return 0
    s2t, t2s = _converters()
    to_trad = s2t.convert(ch) != ch
    to_simp = t2s.convert(ch) != ch
    if to_trad and not to_simp:
        return 1
    if to_simp and not to_trad:
        return -1
    return 0


def analyze(text: str) -> LangStats:
    prose = prose_only(text)
    han = _HAN.findall(prose)
    simp = trad = 0
    for ch in han:
        kind = _char_kind(ch)
        if kind > 0:
            simp += 1
        elif kind < 0:
            trad += 1
    return LangStats(
        english_words=len(_EN_WORD.findall(prose)),
        han_chars=len(han),
        simplified_chars=simp,
        traditional_chars=trad,
    )


def is_mostly_english(stats: LangStats) -> bool:
    return stats.units >= MIN_UNITS and stats.english_ratio >= ENGLISH_RATIO_THRESHOLD


def is_mostly_simplified(stats: LangStats) -> bool:
    return (
        stats.simplified_chars >= MIN_SIMPLIFIED_CHARS
        and stats.simplified_score >= SIMPLIFIED_SCORE_THRESHOLD
    )


# 只認明確要英文的說法；單純提到「英文」（例如在討論回覆變英文）不算。
_WANTS_ENGLISH = re.compile(r"(用|寫|翻成|翻譯成|改成|換成|回|出|給我)\s*(英文|英語)|英文版|英語版|in english", re.I)
_WANTS_SIMPLIFIED = re.compile(r"簡體|简体|簡中|简中")


def user_wants_english(user_prompt: str) -> bool:
    if _WANTS_ENGLISH.search(user_prompt):
        return True
    stats = analyze(user_prompt)  # 使用者自己用英文提問，也就接受英文回覆
    return stats.english_words >= 5 and stats.english_ratio >= ENGLISH_RATIO_THRESHOLD


def user_wants_simplified(user_prompt: str) -> bool:
    return bool(_WANTS_SIMPLIFIED.search(user_prompt))


def verdict(reply: str, user_prompt: str = "", mode: str = "on") -> str | None:
    """回傳要退回重寫的理由；不用退回就回傳 None。

    mode："on" 全部檢查；"no-simplified" 只檢查英文（給會合法引用簡體的專案）；"off" 不檢查。
    """
    if mode == "off":
        return None
    stats = analyze(reply)
    if is_mostly_english(stats) and not user_wants_english(user_prompt):
        return (
            f"語言檢查：上一則回覆的說明文字約 {stats.english_ratio:.0%} 是英文。"
            "請用繁體中文（台灣用語）把上一則回覆完整重寫一次，"
            "程式碼、指令、檔名、專有名詞維持原樣，不要說明你為什麼重寫。"
            "如果使用者這次要的本來就是英文內容（例如英文稿、英文信），"
            "就只用一句繁體中文說明保留英文，不要重寫。"
        )
    if (
        mode != "no-simplified"
        and is_mostly_simplified(stats)
        and not user_wants_simplified(user_prompt)
    ):
        return (
            f"語言檢查：上一則回覆有 {stats.simplified_chars} 個簡體字。"
            "請用繁體中文（台灣用語）把上一則回覆完整重寫一次，"
            "程式碼、指令、檔名、專有名詞維持原樣，不要說明你為什麼重寫。"
        )
    return None
