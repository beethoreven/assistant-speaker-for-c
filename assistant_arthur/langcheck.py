"""檢查 Claude 的回覆是不是「該用繁體中文卻變成英文或簡體」。

判斷只看說明文字：程式碼、網址、路徑、Sources 清單這些本來就會是英文的部分先拿掉。
"""

from __future__ import annotations

import json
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
# 短的簡體回覆裡，台灣也在用的字（几、于、群）常常佔一大半。一個繁體字都沒有時才把它們一起算，
# 而且只有簡體才用的字至少要這麼多：在繁體裡引用幾個簡體字不算。
MIN_ONLY_SIMPLIFIED = 3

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
    simplified_chars: int  # 只有簡體才用的字
    traditional_chars: int
    shared_chars: int = 0  # 台灣也在用，但也是簡體寫法的字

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


# OpenCC 會把這些字轉成別的繁體字，但它們在台灣的繁體文章裡本來就有在用，不算簡體。
# 找法：Big5 常用字（第一級）裡會被 s2t 轉掉的 63 個字逐字判斷，加上次常用字裡台灣常見的幾個。
# 沒有放進來的是「儿扑并虫听杠挂荐腌」，台灣用兒、撲、並、蟲、聽、槓、掛、薦、醃。
_TW_VALID = set(
    "台干后里吃范冲余征准丑斗伙划云舍朴咸涂熏姜"
    "床灶皂唇峰秘痴群粽岩晒霉雇佣占凶游采"  # 台灣的一般寫法：雇主、佣金、占領、游泳、風采
    "几么于尸丰仆吁夸岳郁咨辟愿"  # 用在特定的詞：茶几、老么、于（姓）、尸位素餐、丰采、前仆後繼、氣喘吁吁、夸父、岳父、濃郁、咨文、復辟、鄉愿
    "杰筑涌虱肴帘坏"  # 人名、地名、物名：周杰倫、筑波、東涌、虱目魚、菜肴、暖帘、拉坏
    "庄厘胜炖膻沄"  # 次常用字：客家庄、厘清、胜肽、清炖、膻中、沄（人名）。据（拮据）不會重複出現到被退回，照樣算簡體
)


@lru_cache(maxsize=8192)
def _char_kind(ch: str) -> int:
    """1 = 像簡體（轉繁會變）、-1 = 像繁體（轉簡會變）、2 = 台灣也在用的簡體寫法、0 = 兩邊通用。"""
    if ch in _TW_VALID:
        return 2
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
    kinds = [_char_kind(ch) for ch in han]
    return LangStats(
        english_words=len(_EN_WORD.findall(prose)),
        han_chars=len(han),
        simplified_chars=kinds.count(1),
        traditional_chars=kinds.count(-1),
        shared_chars=kinds.count(2),
    )


def is_mostly_english(stats: LangStats) -> bool:
    return stats.units >= MIN_UNITS and stats.english_ratio >= ENGLISH_RATIO_THRESHOLD


def is_mostly_simplified(stats: LangStats) -> bool:
    count = stats.simplified_chars
    if count >= MIN_ONLY_SIMPLIFIED and not stats.traditional_chars:
        count += stats.shared_chars
    return count >= MIN_SIMPLIFIED_CHARS and stats.simplified_score >= SIMPLIFIED_SCORE_THRESHOLD


# 只認明確要英文的說法；單純提到「英文」（例如在討論回覆變英文）不算。
_WANTS_ENGLISH = re.compile(
    r"(用|寫|翻成|翻譯成|改成|換成|回|出|給我)\s*"
    r"([一兩幾]?[封篇段份則句](.{0,8}的)?)?\s*(英文|英語)"  # 中間可以夾「一封」「一篇 200 字的」
    r"|(英文|英語)(版|信(?!箱)|稿|履歷|郵件|摘要|作文)|in english",
    re.I,
)
_WANTS_SIMPLIFIED = re.compile(r"簡體|简体|簡中|简中")


def user_wants_english(user_prompt: str) -> bool:
    if _WANTS_ENGLISH.search(user_prompt):
        return True
    stats = analyze(user_prompt)  # 使用者自己用英文提問，也就接受英文回覆
    return stats.english_words >= 5 and stats.english_ratio >= ENGLISH_RATIO_THRESHOLD


def user_wants_simplified(user_prompt: str) -> bool:
    return bool(_WANTS_SIMPLIFIED.search(user_prompt))


def _is_json(reply: str) -> bool:
    """整則就是 JSON：是給程式讀的，重寫會讓對方讀不懂。"""
    try:
        json.loads(reply)
    except ValueError:
        return False
    return True


def verdict(reply: str, user_prompt: str = "", mode: str = "on") -> str | None:
    """回傳要退回重寫的理由；不用退回就回傳 None。

    mode："on" 全部檢查；"no-simplified" 只檢查英文（給會合法引用簡體的專案）；"off" 不檢查。
    """
    if mode == "off" or _is_json(reply):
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
