"""朗讀可以選的聲音，以及「目前用哪個聲音」「每個人物上次用哪個聲音」。

選單上有哪些聲音由使用者自己新增、刪除，存在狀態資料夾的 voices.json；還沒動過時是 VOICES 全部。
LOCAL 是在這台電腦上執行的聲音，加入時才下載檔案，刪到一個都不剩時連檔案一起刪。
VOICES 是目錄：提供中文名稱、個性和分組。之後在 VOICES 加的聲音，動過清單的人要自己從「可以加的」加入。
加新的來源（例如在本機跑的模型）：寫一個模組並登記在 SOURCES，要有
  NAME          畫面上顯示的來源名稱
  MISSING       還不能用時要告訴使用者的話
  load_config() 能用就回傳設定，不能用回傳 None
  要下載檔案的來源另外要有 SIZE（畫面上顯示的大小）、install()、uninstall()
  split_chunks(text)、synthesize(text, config, 聲音代號, 語速, 停頓毫秒) -> 音檔、file_suffix()

設定存在狀態資料夾的 voice.json，所有 session 共用：
  {"current": 目前的聲音, "character": 目前的人物, "by_character": {人物代號: 那個人物最後用的聲音},
   "sample": 使用者自己寫的試聽內容，空字串就用預設的範例}
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import asdict, dataclass

from assistant_arthur import azure_tts, prime_tts, state

SOURCES = {"azure": azure_tts, "prime": prime_tts}


@dataclass(frozen=True)
class Voice:
    id: str  # 存進設定檔的代號，也是交給來源的聲音名稱
    name: str
    note: str
    source: str  # SOURCES 的 key
    group: str = ""  # 選單上的分組


def _multilingual(group: str, gender: str, rows: str) -> tuple[Voice, ...]:
    """微軟的多語聲音，官方標明會講台灣國語（zh-TW）。每列是：代號前半、名稱、個性（翻自微軟語音資源庫）。
    只收正式版的標準神經語音：預覽版、HD、OpenAI 的聲音只有部分區域能用，也不在免費額度裡。"""
    out = []
    for row in rows.strip().splitlines():
        prefix, name, note = row.split()
        out.append(Voice(f"{prefix}MultilingualNeural", name, f"{gender}・{note}", "azure", group))
    return tuple(out)


VOICES: tuple[Voice, ...] = (
    Voice("zh-TW-HsiaoYuNeural", "曉雨", "女聲", "azure", "台灣聲音"),
    Voice("zh-TW-HsiaoChenNeural", "曉臻", "女聲", "azure", "台灣聲音"),
    Voice("zh-TW-YunJheNeural", "雲哲", "男聲", "azure", "台灣聲音"),
    Voice("zh-CN-XiaoxiaoDialectsNeural", "曉曉方言版", "女聲・溫暖生動", "azure", "中文聲音，講台灣國語"),
    *_multilingual("中文聲音，講台灣國語", "女聲", """
        zh-CN-Xiaoxiao 曉曉 溫暖生動
        zh-CN-Xiaochen 曉辰 友善活潑
        zh-CN-Xiaoyu 曉宇 低沉自信
    """),
    *_multilingual("中文聲音，講台灣國語", "童聲", """
        zh-CN-Xiaoshuang 曉雙 小女孩
        zh-CN-Xiaoyou 曉悠 小女孩
    """),
    *_multilingual("中文聲音，講台灣國語", "男聲", """
        zh-CN-Yunyi 雲逸 溫柔友善
        zh-CN-Yunxiao Yunxiao 平靜隨性
        zh-CN-Yunfan Yunfan 清楚平靜
    """),
    *_multilingual("外國女聲，講台灣國語", "女聲", """
        en-US-Ava Ava 親切體貼
        en-US-Emma Emma 開朗輕鬆
        en-US-Jenny Jenny 真誠好親近
        en-US-Phoebe Phoebe 年輕活潑
        en-US-Evelyn Evelyn 年輕清脆
        en-US-Amanda Amanda 明亮年輕
        en-US-Nancy Nancy 隨性年輕
        en-US-Serena Serena 成熟正式
        en-US-Lola Lola 沉穩溫暖
        en-US-Cora Cora 正式有同理心
        en-GB-Ada Ada 開朗溫柔
        de-DE-Seraphina Seraphina 隨性
        fr-FR-Vivienne Vivienne 溫暖隨性
        es-ES-Ximena Ximena 清脆開朗
        es-ES-Isidora Isidora 開朗溫暖
        es-ES-Arabella Arabella 開朗友善
        es-MX-Dalia Dalia 隨性沉思
        it-IT-Isabella Isabella 溫暖開朗
        pt-BR-Thalita Thalita 自信溫暖
    """),
    *_multilingual("外國男聲，講台灣國語", "男聲", """
        en-US-Andrew Andrew 自信溫暖
        en-US-Brian Brian 真誠沉著
        en-US-Christopher Christopher 低沉溫暖
        en-US-Adam Adam 低沉溫暖
        en-US-Davis Davis 平靜滑順
        en-US-Derek Derek 自信正式
        en-US-Dustin Dustin 年輕清楚
        en-US-Brandon Brandon 溫暖有感染力
        en-US-Lewis Lewis 博學正式
        en-US-Ryan Ryan 專業真誠
        en-US-Samuel Samuel 真誠有表情
        en-US-Steffan Steffan 隨性沉思
        en-AU-William William 官方沒有描述
        en-GB-Ollie Ollie 溫暖開朗
        de-DE-Florian Florian 開朗溫暖
        fr-FR-Remy Remy 明亮開朗
        fr-FR-Lucien Lucien 溫暖正式
        es-ES-Tristan Tristan 正式可靠
        es-MX-Jorge Jorge 低沉自信
        it-IT-Alessio Alessio 開朗溫柔
        it-IT-Giuseppe Giuseppe 活潑年輕
        it-IT-Marcello Marcello 開朗友善
        ko-KR-Hyunsu Hyunsu 正式清楚
        pt-BR-Macerio Macerio 清楚有活力
    """),
)
LOCAL: tuple[Voice, ...] = (
    Voice("prime:xinran", "欣然", "女聲・免費可商用", "prime", prime_tts.NAME),
    Voice("prime:anchen", "安辰", "男聲・免費可商用", "prime", prime_tts.NAME),
    Voice("prime:bowen", "博文", "男聲・免費可商用", "prime", prime_tts.NAME),
)
DEFAULT = VOICES[0]  # 台灣華語專用的聲音，不用像多語聲音那樣另外標語言


def _match(name: str, among) -> Voice | None:
    name = name.strip().lower()
    return next((v for v in among if name in (v.id.lower(), v.name.lower())), None)


def find(name: str) -> Voice | None:
    """用代號或名稱找選單上的聲音，不分大小寫。"""
    return _match(name, menu())


def known(voice_id: str) -> Voice | None:
    """選單上沒有的也找得到（試聽還沒加入的、紀錄裡已經刪除的），不連網路。不像聲音代號的回傳 None。"""
    if voice := _match(voice_id, menu()) or _match(voice_id, catalog()):
        return voice
    return Voice(voice_id, voice_id, "", "azure") if _VOICE_ID.fullmatch(voice_id) else None


def label(source: str | None, voice_id: str) -> str:
    """畫面上怎麼稱呼念出來的聲音；不是登記過的來源就是系統內建聲音。"""
    if source not in SOURCES:
        return "系統內建聲音"
    voice = known(voice_id)
    return "・".join(part for part in (SOURCES[source].NAME, voice.name if voice else voice_id) if part)


SAMPLE_LIMIT = 5000  # 試聽內容最多幾個字：中文一個字算兩個計費字，免費額度每月 50 萬


def sample(voice: Voice) -> str:
    """試聽要念的內容：使用者自己寫的，沒寫就用範例。"""
    return custom_sample() or f"你好，我是{voice.name}。今天改好了三個檔案，測試全部通過，也已經推上 GitHub 了。"


# ---- 選單上的聲音 ----

_VOICE_ID = re.compile(r"[a-z]{2,3}-[A-Z]{2}(?:-[A-Za-z]+)?-[A-Za-z0-9]+Neural")  # 會放進送給微軟的 SSML，不能有別的字元
_GROUPS = list(dict.fromkeys(v.group for v in (*VOICES, *LOCAL)))
_CHECK_SECONDS = 600
_checked: dict = {"time": 0.0, "rows": [], "error": ""}  # 跟來源查到的聲音，留 10 分鐘；error 是上一次查不到的原因
_downloading = threading.Event()  # 正在下載本機聲音的檔案


def catalog() -> tuple[Voice, ...]:
    """程式認得的全部聲音。"""
    return (*VOICES, *LOCAL)


def menu() -> list[Voice]:
    """選單上的聲音。"""
    try:
        rows = json.loads(state.read_text(state.state_dir() / "voices.json"))
        voices = [_match(row["id"], catalog()) or Voice(**row) for row in rows]
    except (FileNotFoundError, ValueError, TypeError, KeyError):
        voices = []
    return [v for v in voices if v.source in SOURCES] or list(VOICES)


def _save_menu(voices: list[Voice]) -> None:
    order = {v.id: i for i, v in enumerate(catalog())}
    group = lambda v: _GROUPS.index(v.group) if v.group in _GROUPS else len(_GROUPS)
    voices = sorted(voices, key=lambda v: (group(v), order.get(v.id, len(order)), v.name))
    state.write_atomic(state.state_dir() / "voices.json",
                       json.dumps([asdict(v) for v in voices], ensure_ascii=False, indent=2))


def _available() -> list[dict]:
    if time.time() - _checked["time"] > _CHECK_SECONDS:
        config = azure_tts.load_config()
        if not config:
            raise RuntimeError(azure_tts.MISSING)
        if _downloading.is_set() and _checked["error"]:  # 下載時畫面每兩秒重讀一次看進度，查不到不能每次都重查
            raise RuntimeError(_checked["error"])
        try:
            rows = azure_tts.list_voices(config)
            if not any(row["taiwanese"] for row in rows):
                raise RuntimeError("微軟回傳的清單裡沒有會講台灣國語的聲音")
        except Exception as error:
            _checked["error"] = str(error) or type(error).__name__
            raise
        _checked.update(time=time.time(), rows=rows, error="")
    return _checked["rows"]


def _from_row(row: dict) -> Voice:
    locale = row["id"].split("-")[0]
    group = {"zh": _GROUPS[1]}.get(locale) or (_GROUPS[3] if row["gender"] == "男聲" else _GROUPS[2])
    if row["id"].startswith("zh-TW-"):
        group = _GROUPS[0]
    return Voice(row["id"], row["name"], row["gender"], "azure", group)


def offered() -> tuple[list[Voice], str]:
    """可以加進選單的聲音，和要告訴使用者的話。會連網路，查不到就只給目錄裡的。"""
    now = menu()
    mine = {v.id for v in now}
    local = [v for v in LOCAL if v.id not in mine]
    try:
        rows = _available()
    except Exception as error:  # 沒金鑰、連不上、格式變了：照樣讓使用者加回目錄裡的
        return [*(v for v in VOICES if v.id not in mine), *local], f"現在查不到微軟的聲音清單，下面是程式裡記錄的，不保證每個都能用。原因：{error}"
    here = {row["id"] for row in rows}
    extra = [_from_row(r) for r in rows if r["taiwanese"] and not _match(r["id"], VOICES) and _VOICE_ID.fullmatch(r["id"])]
    missing = [v.name for v in now if v.source == "azure" and v.id not in here]
    note = f"微軟在你的區域沒有這些聲音，留在選單上也念不出來：{'、'.join(missing)}。" if missing else ""
    return [*(v for v in (*VOICES, *extra) if v.id not in mine and v.id in here), *local], note


def download_size(voice: Voice) -> str:
    """加入這個聲音要先下載多少；不用下載就是空字串。"""
    source = SOURCES[voice.source]
    return source.SIZE if hasattr(source, "install") and not source.load_config() else ""


def add(voice: Voice) -> None:
    """加進選單；要下載檔案的會先下載完（可能要一兩分鐘），失敗時拋出例外、選單不變。"""
    if download_size(voice):
        _downloading.set()
        try:
            SOURCES[voice.source].install()
        finally:
            _downloading.clear()
    with state.FileLock("voice.lock", wait=5):
        now = menu()
        if voice.id not in {v.id for v in now}:
            _save_menu([*now, voice])
            data = _read()
            if data["by_character"].get(data["character"]) == voice.id:  # 目前的人物就在等這個聲音
                state.write_atomic(state.state_dir() / "voice.json", json.dumps(data | {"current": voice.id}, ensure_ascii=False, indent=2))


def remove(voice: Voice) -> Voice:
    """從選單刪掉，並清掉所有記著它的設定（目前的聲音、人物記住的聲音）；那個來源一個都不剩時，下載的檔案也刪掉。
    回傳刪除後用的聲音。"""

    def change(data: dict) -> None:
        rest = [v for v in menu() if v.id != voice.id]
        if not rest:
            raise ValueError("至少要留一個聲音。")
        _save_menu(rest)
        if data["current"] == voice.id:
            data["current"] = rest[0].id
        data["by_character"] = {who: v for who, v in data["by_character"].items() if v != voice.id}

    now = _update(change)
    source = SOURCES[voice.source]
    if hasattr(source, "uninstall") and all(v.source != voice.source for v in menu()):
        source.uninstall()
    return now


# ---- 設定 ----

def _read() -> dict:
    try:
        data = json.loads(state.read_text(state.state_dir() / "voice.json"))
    except (FileNotFoundError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    remembered = data.get("by_character")
    return {
        "current": str(data.get("current") or ""),
        "character": str(data.get("character") or ""),
        "by_character": remembered if isinstance(remembered, dict) else {},
        "sample": str(data.get("sample") or ""),
    }


def _waiting(data: dict) -> bool:
    """目前的人物配的聲音不在選單上（例如從別人那裡匯入的角色）：先用別的，但要記得原本配的。"""
    wanted = str(data["by_character"].get(data["character"], ""))
    return bool(wanted and not find(wanted) and known(wanted))


def _update(change, chosen: bool = False) -> Voice:
    """chosen：使用者自己選了聲音，不管原本配的是什麼都換掉。"""
    with state.FileLock("voice.lock", wait=5):
        data = _read()
        change(data)
        if data["character"] and (chosen or not _waiting(data)):  # 目前的人物最後用的，就是現在這個聲音
            data["by_character"][data["character"]] = _saved(data).id
        state.write_atomic(state.state_dir() / "voice.json", json.dumps(data, ensure_ascii=False, indent=2))
    return _saved(data)


def _saved(data: dict) -> Voice:
    return find(data["current"]) or menu()[0]  # 選單上沒有的聲音退回第一個


def saved() -> Voice:
    """使用者選的聲音。"""
    return _saved(_read())


def override() -> Voice | None:
    """環境變數指定的微軟聲音，可以是清單以外的；只影響設了它的那個 session。"""
    name = os.environ.get("ASSISTANT_ARTHUR_AZURE_VOICE", "").strip()
    return (known(name) or Voice(name, name, "", "azure")) if name else None


def current() -> Voice:
    """朗讀實際要用的聲音。"""
    return override() or saved()


def character() -> str:
    """聲音目前跟著哪個人物；空字串是沒有。"""
    return _read()["character"]


def set_voice(voice: Voice) -> None:
    """換聲音，並記成目前這個人物最後用的。"""
    _update(lambda data: data.update(current=voice.id), chosen=True)


def by_character() -> dict[str, str]:
    """每個人物配的聲音代號。"""
    return dict(_read()["by_character"])


def remember(character: str, voice: Voice) -> None:
    """替某個人物配聲音；它就是目前的人物時，馬上換過去。"""

    def change(data: dict) -> None:
        data["by_character"][character] = voice.id
        if data["character"] == character:
            data["current"] = voice.id

    _update(change)


def custom_sample() -> str:
    return _read()["sample"]


def set_sample(text: str) -> None:
    """記住使用者寫的試聽內容；空白就恢復預設的範例。"""
    _update(lambda data: data.update(sample=text.strip()))


def select_character(character: str) -> Voice:
    """換人物：自動切到那個人物上次用的聲音，沒有紀錄就維持目前的。空字串是不用人物。回傳切換後的聲音。"""

    def change(data: dict) -> None:
        data["character"] = character
        remembered = find(str(data["by_character"].get(character, "")))
        if remembered:
            data["current"] = remembered.id

    return _update(change)
