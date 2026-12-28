"""本機聲音的文字處理：把要念的文字變成模型吃的音素。只用標準函式庫。

中文斷詞後查台灣讀音的注音字典（McBopomofo，MIT），英文查 CMU 發音字典（BSD），查不到的英文逐字母念。
"""

from __future__ import annotations

import functools
import json
import math
import re
from pathlib import Path

_ZHUYIN = [chr(c) for c in range(0x3105, 0x312A)]
_ARPA = ("AA AE AH AO AW AY B CH D DH EH ER EY F G HH IH IY JH K L M N NG OW OY P R S SH T TH UH UW V W Y Z ZH").split()
# 順序就是模型訓練時的編號，不能動
_SYMBOLS = ["_blank", "_pad", "UNK", "SP", *_ZHUYIN, *_ARPA, ",", ".", "?", "!", "…", "-", "'", "ㄭ"]
_ID = {symbol: i for i, symbol in enumerate(_SYMBOLS)}
_PUNCT = {"，": ",", "、": ",", "；": ",", "：": ",", ",": ",", ";": ",", ":": ",", "（": ",", "）": ",", "(": ",", ")": ",",
          "。": ".", ".": ".", "！": "!", "!": "!", "？": "?", "?": "?", "…": "…", "—": "-"}
_DIGITS = "零一二三四五六七八九"
_HAN = "\u3400-\u9fff"
MAX_HAN = 60  # 一次最多念幾個字：模型訓練時每句不超過 15 秒，太長會含糊


# ---- 數字 ----

def _number(n: int) -> str:
    if n >= 10**12:
        return "".join(_DIGITS[int(c)] for c in str(n))
    for size, unit in ((10**8, "億"), (10**4, "萬"), (1000, "千"), (100, "百"), (10, "十")):
        if n >= size:
            head, rest = divmod(n, size)
            out = _number(head) + unit
            if not rest:
                return out
            gap = "零" if rest < size // 10 else ""
            return out + gap + _number(rest)
    return _DIGITS[n]


def number(n: int) -> str:
    text = _number(n)
    return text[1:] if text.startswith("一十") else text


def _each(digits: str) -> str:
    return "".join(_DIGITS[int(c)] for c in digits)


def _fraction(match: re.Match) -> str:
    """3/4 念成四分之三；12/24 這種看起來是日期的不動。"""
    top, bottom = int(match[1]), int(match[2])
    if top >= bottom or 10 < bottom <= 31 and top <= 12:
        return match[0]
    return f"{bottom}分之{top}"


def normalize(text: str) -> str:
    """阿拉伯數字換成國字。"""
    text = re.sub(rf"(?<=\d)\s+(?=[{_HAN}])|(?<=[{_HAN}])\s+(?=\d)", "", text)
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text)
    text = re.sub(r"(?<!\d)(\d{4})([-/])(0?[1-9]|1[0-2])\2(0?[1-9]|[12]\d|3[01])(?!\d)", lambda m: f"{m[1]}年{int(m[3])}月{int(m[4])}日", text)
    text = re.sub(r"(?<![\d/])(\d+)/(\d+)(?=\s*(?:的|以上|以下|左右))", _fraction, text)
    # 冒號後面只有一位數的是比例，時間的分鐘一定是兩位數
    text = re.sub(r"(?<![\d:])(\d+):(?=\d(?![\d:])|\d+\s*的?比例)", r"\1比", text)
    text = re.sub(r"(比例[^\d，。、；\n]{0,4}\d+):(?=\d)", r"\1比", text)
    text = re.sub(r"(\d{4})(?=\s*年)", lambda m: _each(m[1]), text)
    text = re.sub(r"(\d{1,2})[:：](\d{2})(?!\d)", lambda m: f"{number(int(m[1]))}點" + (f"{'零' if m[2][0] == '0' else ''}{number(int(m[2]))}分" if int(m[2]) else ""), text)
    text = re.sub(r"(\d+)(?:\.(\d+))?\s*[%％]", lambda m: "百分之" + number(int(m[1])) + (f"點{_each(m[2])}" if m[2] else ""), text)
    text = re.sub(r"\d+(?:\.\d+)+", lambda m: "點".join(number(int(p)) if i == 0 else _each(p) for i, p in enumerate(m[0].split("."))), text)
    text = re.sub(r"(?<![\d第])2(?=\s*[個次張種支隻本件則位台段句天週條項組份])", "兩", text)
    return re.sub(r"\d+", lambda m: _each(m[0]) if len(m[0]) > 1 and m[0][0] == "0" else number(int(m[0])), text)


# ---- 切句 ----

def sentences(text: str) -> list[str]:
    """切成一句一句；太長的在逗號再切，沒有逗號就硬切。"""
    out = []
    for sentence in re.findall(r"[^。！？!?；;\n]+[。！？!?；;]*", text):
        part = ""
        for piece in re.findall(r"[^，、,：:]+[，、,：:]*|[，、,：:]+", sentence):
            if part and len(part) + len(piece) > MAX_HAN:
                out.append(part)
                part = ""
            while len(piece) > MAX_HAN:
                # 不要切在英文單字中間
                cut = MAX_HAN
                while cut > 1 and piece[cut - 1].isascii() and piece[cut - 1].isalnum() and piece[cut].isascii() and piece[cut].isalnum():
                    cut -= 1
                cut = cut if cut > 1 else MAX_HAN
                out.append(piece[:cut])
                piece = piece[cut:]
            part += piece
        out.append(part)
    return [s.strip() for s in out if s.strip()]


# ---- 音素 ----

class Phonemizer:
    def __init__(self, folder: Path):
        data = json.loads((folder / "lexicon.json").read_text(encoding="utf-8"))
        self.phrases, self.characters, self.frequencies = data["phrases"], data["characters"], data["frequencies"]
        self.total = sum(v for v in self.frequencies.values() if v > 0) or 1
        self.longest = max(map(len, self.phrases), default=1)
        self.folder = folder

    @functools.cached_property
    def english_words(self) -> dict[str, list[str]]:
        words: dict[str, list[str]] = {}
        for line in (self.folder / "cmudict.dict").read_text(encoding="utf-8").splitlines():
            line = line.split("#")[0].strip()
            if line and not line.startswith(";;;"):
                word, *phones = line.split()
                words.setdefault(re.sub(r"\(\d\)$", "", word), phones)
        return words

    def _segment(self, text: str) -> list[str]:
        """最可能的斷詞：每個詞的分數是詞頻的對數，取總分最高的切法。"""
        n = len(text)
        best, back = [0.0] + [-math.inf] * n, [0] * (n + 1)
        for i in range(n):
            for j in range(i + 1, min(n, i + self.longest) + 1):
                word = text[i:j]
                if j - i > 1 and word not in self.phrases:
                    continue
                score = best[i] + math.log((max(self.frequencies.get(word, 0), 0) + (0.5 if j - i > 1 else 0.1)) / self.total)
                if score > best[j]:
                    best[j], back[j] = score, i
        out = []
        while n:
            out.append(text[back[n]:n])
            n = back[n]
        return out[::-1]

    def _english(self, word: str) -> list[list[str]]:
        words = self.english_words
        spelled = lambda w: [words.get(c.lower() + ".") or words[c.lower()] for c in w]
        if word.lower() in words and not (word.isupper() and 1 < len(word) <= 4):
            return [words[word.lower()]]
        out: list[list[str]] = []
        for part in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+", word) or [word]:  # GitHub -> Git、Hub
            out += [words[part.lower()]] if part.lower() in words and not part.isupper() else spelled(part)
        return out

    def ids(self, text: str) -> tuple[list[int], list[int], list[int]]:
        """回傳（音素、聲調、語言）三串編號；沒有念得出來的字就是空的。"""
        phones: list[int] = []
        tones: list[int] = []
        langs: list[int] = []

        def put(symbol: str, tone: int, lang: int) -> None:
            phones.append(_ID[symbol])
            tones.append(tone)
            langs.append(lang)

        spoken = False
        for token in re.findall(rf"[{_HAN}]+|[A-Za-z]+|\s+|.", normalize(text)):
            if re.match(rf"[{_HAN}]", token):
                for word in self._segment(token):
                    reading = self.phrases.get(word) if len(word) > 1 else None
                    for bopomofo in reading or [self.characters.get(c, "") for c in word]:
                        if not bopomofo:
                            continue
                        units = [u for u in bopomofo[:-1] if u in _ID]
                        if len(units) == 1 and units[0] in "ㄓㄔㄕㄖㄗㄘㄙ":
                            units.append("ㄭ")
                        for unit in units:
                            put(unit, int(bopomofo[-1]), 0)
                        spoken = True
            elif token[0].isascii() and token[0].isalpha():
                for word_phones in self._english(token):
                    for phone in word_phones:
                        put(phone.rstrip("012"), int(phone[-1]) if phone[-1].isdigit() else 0, 1)
                    put("SP", 0, 1)
                spoken = True
            elif token in _PUNCT:
                put(_PUNCT[token], 0, 0)
            elif token.isspace() and phones and phones[-1] != _ID["SP"]:
                put("SP", 0, 0)
        return (phones, tones, langs) if spoken else ([], [], [])
