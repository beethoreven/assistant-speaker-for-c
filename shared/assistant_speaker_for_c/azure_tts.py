"""微軟語音服務（Azure Speech）的文字轉語音。

金鑰放在這台機器的私人設定檔，不進 repo：
  $XDG_CONFIG_HOME/assistant-speaker-for-c/azure.env（預設 ~/.config/assistant-speaker-for-c/azure.env）
  內容兩行：AZURE_SPEECH_KEY=…、AZURE_SPEECH_REGION=…
金鑰只在這個程序裡用，不放進指令列參數，避免被 ps 看到。
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from http.client import HTTPException
from pathlib import Path
from xml.sax.saxutils import escape

NAME = "微軟神經語音"
MISSING = "這台還沒設定微軟語音服務的金鑰，步驟在 README 架設 SOP 的「放微軟語音金鑰」。"
# Mac 用 afplay 播 mp3；Windows 用內建的 winsound，只能播 WAV，所以要 RIFF 格式（檔案大一點，但不用另外裝播放器）
MP3_FORMAT = "audio-24khz-48kbitrate-mono-mp3"
WAV_FORMAT = "riff-24khz-16bit-mono-pcm"
OUTPUT_FORMAT = WAV_FORMAT if sys.platform == "win32" else MP3_FORMAT


def file_suffix() -> str:
    return ".wav" if OUTPUT_FORMAT == WAV_FORMAT else ".mp3"
TIMEOUT_SECONDS = 10  # 會重試，所以一次不能等太久：三次都逾時，加上間隔約半分鐘才輪到備用聲音
RETRY_WAITS = (0.5, 1.5)  # 第一次、第二次重試之前各等幾秒
LIST_TIMEOUT_SECONDS = 8


def _config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "assistant-speaker-for-c" / "azure.env"


def load_config() -> dict[str, str] | None:
    """讀金鑰檔；沒有檔案或欄位不齊就回傳 None（改用內建聲音）。"""
    try:
        return _parse(_config_path().read_bytes())
    except OSError:
        return None


def _parse(content: bytes) -> dict[str, str] | None:
    """Windows 的編輯器和 PowerShell 會在檔案開頭加 BOM，要去掉，不然第一行的名稱認不得。
    編碼不對時不拋例外：解碼失敗的例外帶著整個檔案的內容，會連金鑰一起寫進錯誤紀錄。"""
    config: dict[str, str] = {}
    for line in content.decode("utf-8-sig", errors="replace").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            config[key.strip()] = value.strip().strip("\"'")
    if config.get("AZURE_SPEECH_KEY") and config.get("AZURE_SPEECH_REGION"):
        return config
    return None


class SpeechError(RuntimeError):
    """產生失敗的原因，訊息會直接顯示給使用者。retry：過一下再試可能就好了。"""

    def __init__(self, message: str, retry: bool = False):
        super().__init__(message)
        self.retry = retry


def _explain(error: Exception) -> SpeechError:
    """把連線的錯誤分成：金鑰錯誤、超過用量（重試沒有用），和斷網、逾時、伺服器錯誤（可以重試）。"""
    if not isinstance(error, urllib.error.HTTPError):
        reason = getattr(error, "reason", error)
        if isinstance(reason, TimeoutError):
            return SpeechError("微軟語音服務太久沒有回應", retry=True)
        return SpeechError(f"連不上微軟語音服務，請檢查網路（{type(reason).__name__}）", retry=True)
    code = error.code
    try:  # 免費額度用完時也可能回 403，要看內容才分得出來；內容只拿來判斷，不顯示也不記錄
        quota = code == 429 or code == 403 and b"quota" in error.read(4096).lower()
    except (OSError, HTTPException):
        quota = False
    finally:
        error.close()
    if quota:
        return SpeechError(f"微軟語音服務超過用量：額度用完了，或短時間內用太多（HTTP {code}）")
    if code in (401, 403):
        return SpeechError(f"微軟語音金鑰錯誤：請檢查金鑰和區域是不是同一個語音資源的（HTTP {code}）")
    return SpeechError(f"微軟語音服務回報錯誤（HTTP {code}）", retry=code == 408 or code >= 500)


def _fetch(request: urllib.request.Request) -> bytes:
    """送出並收完整個音檔。收完才交出去，所以重試時不會有念到一半的內容。"""
    for wait in (*RETRY_WAITS, None):
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                return response.read()
        except (OSError, HTTPException) as error:
            problem = _explain(error)
            if wait is None or not problem.retry:
                raise problem from None
        time.sleep(wait)
    raise AssertionError("不會走到這裡")


def _endpoint(config: dict[str, str], path: str) -> str:
    region = re.sub(r"[^a-z0-9]", "", config["AZURE_SPEECH_REGION"].lower())
    return f"https://{region}.tts.speech.microsoft.com/cognitiveservices/{path}"


def _headers(config: dict[str, str]) -> dict[str, str]:
    """貼金鑰時可能夾到看不見的字元，連線前先擋下來：放進標頭才失敗的話，例外會帶著整把金鑰，會被寫進錯誤紀錄。"""
    key = config["AZURE_SPEECH_KEY"]
    if not (key.isascii() and key.isprintable()):
        raise SpeechError("微軟語音金鑰裡有不該出現的字元（可能看不見），請重新貼一次金鑰")
    return {"Ocp-Apim-Subscription-Key": key, "User-Agent": "assistant-speaker-for-c"}


def list_voices(config: dict[str, str]) -> list[dict]:
    """跟微軟查使用者的區域有哪些聲音：正式版的標準神經語音，taiwanese 是會不會講台灣國語（zh-TW）。
    預覽版、HD、OpenAI（Turbo）的聲音不列：只有部分區域能用，也不在免費額度裡。失敗時拋出例外。"""
    request = urllib.request.Request(_endpoint(config, "voices/list"), headers=_headers(config))
    with urllib.request.urlopen(request, timeout=LIST_TIMEOUT_SECONDS) as response:
        rows = json.load(response)
    return [
        {
            "id": row["ShortName"],
            "name": row.get("DisplayName") or row["ShortName"],
            "gender": {"Female": "女聲", "Male": "男聲"}.get(row.get("Gender", ""), "中性"),
            "taiwanese": row.get("Locale") == "zh-TW" or "zh-TW" in (row.get("SecondaryLocaleList") or []),
        }
        for row in rows
        if row.get("VoiceType") == "Neural" and row.get("Status") == "GA" and "Turbo" not in row["ShortName"]
    ]


_HAN = re.compile(r"[\u3400-\u9fff]")
_KANA_HANGUL = re.compile(r"[\u3040-\u30ff\uac00-\ud7a3]")
_CLAUSE = re.compile(r".+?(?:[，。！？；\n]+|[.!?;]+(?=\s)|$)", re.S)  # 英文逗號、「v2.0」中間的句點不切


def _is_foreign(clause: str) -> bool:
    """整句外文才算；中文裡夾幾個英文字、假名仍然算中文。"""
    han, other = len(_HAN.findall(clause)), len(_KANA_HANGUL.findall(clause))
    return other * 2 > han if other else not han and len(re.findall(r"[A-Za-z]{2,}", clause)) >= 3


def _spoken(text: str, voice: str, rate: str) -> str:
    """要念的內容。多語聲音的中文要標成台灣國語，不然會念成大陸口音；整句外文不標，由它自己判斷語言。
    規格不准 prosody 包住 lang，所以是 lang 在外、prosody 在內。"""
    prosody = lambda part: f"<prosody rate='{escape(rate)}'>{escape(part)}</prosody>"
    if "Multilingual" not in voice and "Dialects" not in voice:
        return prosody(text)
    parts: list[list] = []  # [是不是外文, 文字]
    for clause in filter(None, _CLAUSE.findall(text)):
        foreign = "Multilingual" in voice and _is_foreign(clause)
        if parts and parts[-1][0] == foreign:
            parts[-1][1] += clause
        else:
            parts.append([foreign, clause])
    return "".join(prosody(t) if foreign else f"<lang xml:lang='zh-TW'>{prosody(t)}</lang>" for foreign, t in parts)


def synthesize(
    text: str,
    config: dict[str, str],
    voice: str,
    rate: str = "+0%",
    pause_ms: int | None = None,
) -> bytes:
    """把一段文字轉成音檔（Mac：mp3，Windows：WAV）；暫時的問題會自己重試，還是失敗就拋出例外，由呼叫端決定退回哪個聲音。"""
    # 每段開頭、結尾的空白歸零：回覆是分段產生再接著播，不歸零的話段與段之間會多出將近一秒。
    silences = (
        "<mstts:silence type='Leading-exact' value='0ms'/>"
        "<mstts:silence type='Tailing-exact' value='0ms'/>"
    )
    if pause_ms is not None:  # 句子之間的停頓（微軟預設約 500 毫秒）
        silences += f"<mstts:silence type='Sentenceboundary-exact' value='{int(pause_ms)}ms'/>"
    locale = re.match(r"[a-z]{2,3}-[A-Z]{2}", voice)  # 最外層的語言要跟聲音自己的一致，不一致時微軟可能不出聲
    ssml = (
        "<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' "
        f"xmlns:mstts='https://www.w3.org/2001/mstts' xml:lang='{locale[0] if locale else 'zh-TW'}'>"
        f"<voice name='{escape(voice)}'>{silences}{_spoken(text, voice, rate)}</voice>"
        "</speak>"
    )
    request = urllib.request.Request(
        _endpoint(config, "v1"),
        data=ssml.encode("utf-8"),
        method="POST",
        headers=_headers(config) | {"Content-Type": "application/ssml+xml", "X-Microsoft-OutputFormat": OUTPUT_FORMAT},
    )
    audio = _fetch(request)
    if not audio:
        raise SpeechError("微軟語音服務回傳空的音檔")
    return audio


_SENTENCE_END = re.compile(r"(?<=[。！？!?；;])")


def _join_lines(text: str) -> str:
    """接成一行。清單項目的結尾常常沒有標點，補上句號才有停頓，前後的英文字也不會黏成一個字。"""
    out = ""
    for line in filter(None, map(str.strip, text.splitlines())):
        end = out.rstrip("）」』)\"")[-1:]  # 「（程式碼略過。）」這種，標點在括號裡面
        if end and end not in "，。、；：！？…":
            out += " " if end in ",.;:!?" else "。"
        out += line
    return out


def split_chunks(text: str, limit: int = 220) -> list[str]:
    """依句子切成小段：第一段短一點，讓聲音早點開始；之後每段不超過 limit 字。"""
    sentences = [s for s in _SENTENCE_END.split(_join_lines(text)) if s.strip()]
    chunks: list[str] = []
    current = ""
    for sentence in sentences:
        size = 80 if not chunks else limit
        if current and len(current) + len(sentence) > size:
            chunks.append(current)
            current = ""
        while len(sentence) > limit:  # 一句就超過上限（例如沒有標點的長段），硬切
            chunks.append(sentence[:limit])
            sentence = sentence[limit:]
        current += sentence if current else sentence.lstrip()
    if current:
        chunks.append(current)
    return chunks
