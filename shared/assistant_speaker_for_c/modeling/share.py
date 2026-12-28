"""把一個角色存成一個檔案（.asfcm），傳給別人匯入就能用。Mac 和 Windows 讀同一種。

檔案其實是 zip，裡面只有固定的四樣：
- manifest.json   格式版本、配的是哪個聲音。聲音只記名稱：語音檔不能轉送，對方用自己的金鑰或自己下載
- character.p2lrt 角色本體
- profile.json    名字、個性、表情設定
- portrait.jpg    頭像
參考圖、生圖的提示詞、畫風規格、金鑰都不放。

匯入的檔案可能來自任何人，所以只拿認得的名稱、限制大小，個性檔逐欄檢查後重寫一份，頭像重新存一份小的，都不直接照抄。
"""

from __future__ import annotations

import io
import json
import re
import shutil
import struct
import tempfile
import time
import uuid
import zipfile
import zlib
from pathlib import Path

from assistant_speaker_for_c import avatar, sections, state, voices
from assistant_speaker_for_c.modeling import characters, pictures

EXTENSION = ".asfcm"
FORMAT = 1  # 舊版讀不懂的改動才加一
KIND = "assistant-speaker-for-c character"  # 前面是哪個程式做的，匯入時只看後面
MODEL, PROFILE, PORTRAIT, MANIFEST = "character.p2lrt", "profile.json", "portrait.jpg", "manifest.json"
LIMITS = {MODEL: 200_000_000, PORTRAIT: 10_000_000, PROFILE: 1_000_000, MANIFEST: 100_000}
BROKEN = "這個檔案壞掉了，或不是語音助教匯出的模型，沒有匯入。"
TOO_BIG = "這個檔案太大了，沒有匯入。"
SIDE, PIXELS = 8192, 4 * 8192 * 8192  # 一張貼圖最長的邊、全部貼圖加起來的大小。自動綁定做出來的是幾張 4096 見方
FACE_SIDE, FACE_KEPT = 4096, 600  # 頭像最長的邊：收多大的、存成多大。自己做的就是 600
_PNG = re.compile(rb"\x89PNG\r\n\x1a\n.{4}IHDR(.{4})(.{4})", re.S)


# ---- 匯出 ----

def export(character: str) -> bytes:
    path = characters.folder(character)
    if not (path / MODEL).is_file():
        raise ValueError("沒有這個角色。")
    voice = voices.known(voices.by_character().get(character, "")) if voices.by_character().get(character) else None
    manifest = {"kind": KIND, "format": FORMAT, "voice": {"id": voice.id, "name": voice.name} if voice else None}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(MANIFEST, _dump(manifest))
        archive.writestr(PROFILE, _dump(_clean(characters.profile(path), character)))
        for name in (MODEL, PORTRAIT):
            if (path / name).is_file():
                archive.write(path / name, name)
    return buffer.getvalue()


def _dump(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1)


# ---- 匯入 ----

def bring_in(file: str) -> dict:
    """加成一個新的角色，不會蓋掉已經有的。回傳代號、名字，和要告訴使用者的話。"""
    source = Path(file)
    if not source.is_file():
        raise ValueError("找不到這個檔案。")
    try:
        with zipfile.ZipFile(source) as archive:
            manifest = _json(_read(archive, MANIFEST))
            if not str(manifest.get("kind")).endswith(" character"):
                raise ValueError(BROKEN)
            if not isinstance(manifest.get("format"), int) or manifest["format"] > FORMAT:
                raise ValueError("這個檔案是比較新的版本匯出的，請先更新語音助教再匯入。")
            model, profile = _read(archive, MODEL), _json(_read(archive, PROFILE))
            portrait = _read(archive, PORTRAIT) if PORTRAIT in archive.namelist() else b""
    except (zipfile.BadZipFile, KeyError, RuntimeError, NotImplementedError, EOFError, UnicodeDecodeError, zlib.error) as error:
        raise ValueError(BROKEN) from error
    if not model.startswith(b"P2LRT"):
        raise ValueError(BROKEN)
    _check_model(model)
    portrait = portrait and _small(portrait)
    profile = _clean(profile, source.stem)
    # 表情名稱會寫進給 Claude 的提醒，別人自創的名稱裡可能藏著一句話，所以只收內建的
    known = set(sections.FACES)
    own = profile["expressions"].keys() - known
    profile["expressions"] = {name: face for name, face in profile["expressions"].items() if name in known}
    profile["replace"] = {name: use for name, use in profile["replace"].items() if {name, use} <= known}
    wanted, profile["name"] = profile["name"], _free_name(profile["name"])
    character = f"{time.strftime('%Y%m%d')}-{uuid.uuid4().hex[:6]}"
    target = characters.folder(character)
    fresh = target.with_name(f".{character}.new")  # 先放好再換過去，中途失敗不會留下半個角色
    fresh.mkdir(parents=True)
    try:
        (fresh / MODEL).write_bytes(model)
        if portrait:
            (fresh / PORTRAIT).write_bytes(portrait)
        state.write_atomic(fresh / PROFILE, _dump(profile))
        fresh.replace(target)
    except OSError:
        shutil.rmtree(fresh, ignore_errors=True)
        raise
    notes = [f"「{wanted}」已經有了，這個改叫「{profile['name']}」。"] if wanted != profile["name"] else []
    if own:
        notes.append("這個角色自創的表情沒有收進來，只用內建的。")
    notes += _match_voice(character, manifest.get("voice"))
    avatar.reload()
    return {"id": character, "name": profile["name"], "note": "".join(notes)}


def _match_voice(character: str, wanted) -> list[str]:
    """配上原本的聲音。選單上沒有也先記著，之後加進來就會自動用它。"""
    voice = voices.known(str(wanted.get("id") or "")) if isinstance(wanted, dict) else None
    if not voice:
        return []
    voices.remember(character, voice)
    if voices.find(voice.id):
        return []
    return [f"他原本配的聲音是「{voice.name}」，你的選單上沒有，先用你目前的。到「互動」頁的「管理聲音」加進來，就會換成它。"]


def _read(archive: zipfile.ZipFile, name: str) -> bytes:
    info = archive.getinfo(name)
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) or info.header_offset < 0:  # 匯出不會用別的壓縮方式；目錄壞掉時位置會變成負的
        raise ValueError(BROKEN)
    with archive.open(name) as entry:  # 檔頭寫的大小可以造假，所以實際讀的時候也要限制
        data = entry.read(LIMITS[name] + 1)
    if len(data) > LIMITS[name]:
        raise ValueError(TOO_BIG)
    return data


def _check_model(model: bytes) -> None:
    """桌面人物會把角色本體裡壓縮的區塊和貼圖整個解開，很小的檔案就能讓它用掉好幾 GB 記憶體，所以先確定解開後的大小合理，而且跟寫的一樣。

    第 2 版的格式：檔頭 32 位元組，第 8、9 個是版本（後面兩個寫什麼都照樣載入，不能一起比），第 16 個開始是區塊數；
    接著每個區塊 40 位元組，依序是名稱、版本、旗標、位置、長度、解開後的長度、檢查碼。
    旗標右移兩位再取兩位是壓縮方式：0 沒有壓縮、1 是 zlib、2 是 zstd。第 1 版沒有壓縮。"""
    if model[8:10] != b"\2\0":
        return _check_pictures([model])
    count, stored, unpacked, parts = int.from_bytes(model[16:20], "little"), 0, 0, []
    try:
        for flags, start, length, size in struct.iter_unpack("<6xHQQQ8x", model[32:32 + 40 * count]):
            stored, unpacked = stored + length, unpacked + size
            if unpacked > LIMITS[MODEL]:
                raise ValueError(TOO_BIG)
            kind = flags >> 2 & 3
            part = model[start:start + length]
            if stored > len(model) or (kind and (part := _unpack(kind, part, size)) is None):
                raise ValueError(BROKEN)
            parts.append(part)
    except struct.error as error:
        raise ValueError(BROKEN) from error
    _check_pictures(parts)


def _check_pictures(parts: list[bytes]) -> None:
    """貼圖是內嵌的 PNG，寬高寫在開頭：全部同一個顏色的圖，幾 KB 就能寫成幾萬像素見方。"""
    total = 0
    for part in parts:
        for found in _PNG.finditer(part):
            width, height = (int.from_bytes(number, "big") for number in found.groups())
            total += width * height
            if max(width, height) > SIDE or total > PIXELS:
                raise ValueError(TOO_BIG)


def _small(portrait: bytes) -> bytes:
    """把頭像重新存成一份小的。尺寸很大、內容單調的 JPEG 檔案可以很小，照抄的話，每次打開有它的頁面都會卡住。"""
    size = _jpeg_size(portrait)
    if not size or 0 in size:
        raise ValueError(BROKEN)
    if max(size) > FACE_SIDE:
        raise ValueError(TOO_BIG)
    with tempfile.TemporaryDirectory() as folder:
        given, kept = Path(folder) / "given.jpg", Path(folder) / "kept.jpg"
        given.write_bytes(portrait)
        if not pictures.convert(given, kept, "jpeg", FACE_KEPT):
            raise ValueError(BROKEN)
        return kept.read_bytes()


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    """JPEG 開頭寫的寬、高，不用解開圖。看不懂就是 None。"""
    at = 2 if data.startswith(b"\xff\xd8\xff") else len(data)
    while at + 9 <= len(data) and data[at] == 0xFF:
        kind = data[at + 1]
        if kind == 0xFF:  # 多補的
            at += 1
        elif 0xC0 <= kind <= 0xCF and kind not in (0xC4, 0xC8, 0xCC):  # 各種畫面的開頭；另外三個是別的表格
            return int.from_bytes(data[at + 7:at + 9], "big"), int.from_bytes(data[at + 5:at + 7], "big")
        elif kind in (0x01, *range(0xD0, 0xD9)):  # 後面沒有內容的
            at += 2
        elif kind in (0xD9, 0xDA):  # 圖都要開始了，還沒說有多大
            break
        else:
            at += 2 + int.from_bytes(data[at + 2:at + 4], "big")
    return None


def _unpack(kind: int, data: bytes, size: int) -> bytes | None:
    """解開後要剛好是 size 這麼大，不是就回傳 None。寫的跟實際的不一樣時，最多只多解一個位元組。"""
    from compression import zstd

    worker = zlib.decompressobj() if kind == 1 else zstd.ZstdDecompressor()
    try:
        content = worker.decompress(data, size + 1)
    except (zlib.error, zstd.ZstdError):
        return None
    return content if len(content) == size and not worker.unused_data else None


def _json(data: bytes) -> dict:
    try:
        found = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError) as error:
        raise ValueError(BROKEN) from error
    if not isinstance(found, dict):
        raise ValueError(BROKEN)
    return found


def _free_name(name: str) -> str:
    """重名就在後面加編號：赤鬼、赤鬼 2、赤鬼 3。"""
    taken = {item["name"] for item in characters.listing()}
    number, free = 1, name
    while free in taken:
        number += 1
        free = f"{name[:characters.NAME_LIMIT - len(str(number)) - 1]} {number}"
    return free


# ---- 個性檔 ----

def _text(value, limit: int) -> str:
    return " ".join("".join(c for c in str(value or "") if c.isprintable() or c.isspace()).split())[:limit]


def _table(value) -> dict:
    return dict(list(value.items())[:200]) if isinstance(value, dict) else {}


def _clean(profile: dict, fallback: str) -> dict:
    """只留桌面人物認得的欄位和型別：有一欄寫錯，整份個性就會退回預設。"""
    style = _table(profile.get("style"))
    result = {
        "name": _text(profile.get("name"), characters.NAME_LIMIT) or _text(fallback, characters.NAME_LIMIT) or "新角色",
        "front_only": profile.get("front_only") is not False,
        "description": _text(profile.get("description"), 1000),
        "style": {key: min(high, max(low, default if (n := characters.number(style.get(key))) is None else n)) for key, (low, high, default) in characters.STYLE.items()},
        "replace": {_text(k, 40): _text(v, 40) for k, v in _table(profile.get("replace")).items() if _text(k, 40) and _text(v, 40)},
        "limits": {},
        "expressions": {},
    }
    for name, pair in _table(profile.get("limits")).items():
        if isinstance(pair, list) and len(pair) == 2 and None not in (found := [characters.number(n) for n in pair]):
            result["limits"][_text(name, 80)] = sorted(found)
    for name, face in _table(profile.get("expressions")).items():
        result["expressions"][_text(name, 40)] = {_text(k, 80): n for k, v in _table(face).items() if (n := characters.number(v)) is not None}
    return result
