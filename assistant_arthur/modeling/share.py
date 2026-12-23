"""把一個角色存成一個檔案（.asfcm），傳給別人匯入就能用。Mac 和 Windows 讀同一種。

檔案其實是 zip，裡面只有固定的四樣：
- manifest.json   格式版本、配的是哪個聲音。聲音只記名稱：語音檔不能轉送，對方用自己的金鑰或自己下載
- character.p2lrt 角色本體
- profile.json    名字、個性、表情設定
- portrait.jpg    頭像
參考圖、生圖的提示詞、畫風規格、金鑰都不放。

匯入的檔案可能來自任何人，所以只拿認得的名稱、限制大小，個性檔逐欄檢查後重寫一份，不直接照抄。
"""

from __future__ import annotations

import io
import json
import math
import shutil
import time
import uuid
import zipfile
import zlib
from pathlib import Path

from assistant_arthur import avatar, state, voices
from assistant_arthur.modeling import characters

EXTENSION = ".asfcm"
FORMAT = 1  # 舊版讀不懂的改動才加一
KIND = "assistant-speaker-for-c character"
MODEL, PROFILE, PORTRAIT, MANIFEST = "character.p2lrt", "profile.json", "portrait.jpg", "manifest.json"
LIMITS = {MODEL: 200_000_000, PORTRAIT: 10_000_000, PROFILE: 1_000_000, MANIFEST: 100_000}
BROKEN = "這個檔案壞掉了，或不是助教阿蛇匯出的模型，沒有匯入。"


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
            if manifest.get("kind") != KIND:
                raise ValueError(BROKEN)
            if not isinstance(manifest.get("format"), int) or manifest["format"] > FORMAT:
                raise ValueError("這個檔案是比較新的版本匯出的，請先更新助教阿蛇再匯入。")
            model, profile = _read(archive, MODEL), _json(_read(archive, PROFILE))
            portrait = _read(archive, PORTRAIT) if PORTRAIT in archive.namelist() else b""
    except (zipfile.BadZipFile, KeyError, RuntimeError, NotImplementedError, EOFError, zlib.error) as error:
        raise ValueError(BROKEN) from error
    if not model.startswith(b"P2LRT") or (portrait and not portrait.startswith(b"\xff\xd8\xff")):
        raise ValueError(BROKEN)
    profile = _clean(profile, source.stem)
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
    with archive.open(name) as entry:  # 檔頭寫的大小可以造假，所以實際讀的時候也要限制
        data = entry.read(LIMITS[name] + 1)
    if len(data) > LIMITS[name]:
        raise ValueError("這個檔案太大了，沒有匯入。")
    return data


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


def _number(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _table(value) -> dict:
    return dict(list(value.items())[:200]) if isinstance(value, dict) else {}


def _clean(profile: dict, fallback: str) -> dict:
    """只留桌面人物認得的欄位和型別：有一欄寫錯，整份個性就會退回預設。"""
    style = _table(profile.get("style"))
    result = {
        "name": _text(profile.get("name"), characters.NAME_LIMIT) or _text(fallback, characters.NAME_LIMIT) or "新角色",
        "front_only": profile.get("front_only") is not False,
        "description": _text(profile.get("description"), 1000),
        "style": {key: min(high, max(low, default if (n := _number(style.get(key))) is None else n)) for key, (low, high, default) in characters.STYLE.items()},
        "replace": {_text(k, 40): _text(v, 40) for k, v in _table(profile.get("replace")).items() if _text(k, 40) and _text(v, 40)},
        "limits": {},
        "expressions": {},
    }
    for name, pair in _table(profile.get("limits")).items():
        if isinstance(pair, list) and len(pair) == 2 and None not in (found := [_number(n) for n in pair]):
            result["limits"][_text(name, 80)] = sorted(found)
    for name, face in _table(profile.get("expressions")).items():
        result["expressions"][_text(name, 40)] = {_text(k, 80): n for k, v in _table(face).items() if (n := _number(v)) is not None}
    return result
