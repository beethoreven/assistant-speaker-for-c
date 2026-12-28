"""做完之後留給使用者看的訊息：是新做好的還是重做的、跟原本的比有沒有不一樣、修正了什麼。"""

from __future__ import annotations

import hashlib
import re
import time

from assistant_speaker_for_c.modeling import characters

# 修圖紀錄裡的圖層名稱，換成使用者看得懂的部位
PARTS = {"front hair": "前面的頭髮", "back hair": "後面的頭髮", "face": "臉", "neck": "脖子", "neckwear": "領口", "topwear": "衣服", "bottomwear": "下半身的衣服",
         "legwear": "腿", "footwear": "鞋子", "handwear": "手", "headwear": "帽子和頭飾", "eyewear": "眼鏡", "ears": "耳朵", "earwear": "耳環", "tail": "尾巴", "wings": "翅膀"}
WORDS = (  # 修圖紀錄的開頭，和要告訴使用者的話
    ("補回胸前長髮", "補回胸前的長髮"), ("補回睫毛", "補回睫毛"), ("第二張圖上找不到 eye", "第二張圖上找不到閉著的眼睛"), ("第二張圖上找不到 mouth", "第二張圖上找不到閉著的嘴巴"),
    ("加上 eye_close", "眨眼改用第二張圖的眼睛"), ("加上 mouth_close", "閉嘴改用第二張圖的嘴巴"),
)


def plain(notes: str) -> list[str]:
    """修圖紀錄寫成使用者看得懂的幾句話，左右兩邊的合成一句。"""
    found = []
    for note in notes.split("、"):
        if not note or note == "不用修" or note.startswith("第二張圖跟"):  # 第二張圖沒用上的原因另外顯示
            continue
        said = next((said for start, said in WORDS if note.startswith(start)), note)
        if part := re.match(r"從原圖補回 ([a-z ]+)", note):
            said = f"補回{_part(part[1])}缺掉的地方"
        elif part := re.match(r"([a-z -]+) 移到衣服前面", note):
            said = f"{_part(part[1])}移到衣服前面"
        found.append(said)
    return list(dict.fromkeys(found))


def _part(layer: str) -> str:
    name = re.sub(r"[ -][rl]$", "", layer.strip())
    return PARTS.get(name, "身體")


def made(character: str) -> str:
    """現在這個角色檔的內容，用來判斷重做之後有沒有不一樣。沒有這個角色就是空的。"""
    try:
        return hashlib.sha256((characters.folder(character) / "character.p2lrt").read_bytes()).hexdigest()
    except OSError:
        return ""


def before(character: str, notes: str) -> dict:
    """重做之前記下來的，做完要跟它比。"""
    return {"made": made(character), "notes": notes}


def tell(character: str, notes: str, old: dict | None) -> dict:
    now, title, changes = plain(notes), "做好了，已經放進「我的角色」。", []
    if old and old["made"]:
        if old["made"] == made(character):
            title = "重做好了，結果跟原本的一模一樣，沒有需要改的地方。"
        else:
            more = [said for said in now if said not in plain(old["notes"])] if old["notes"] else []
            title, changes = "重做好了，已經換成新的樣子。" + ("這次多修正了：" if more else "修正了這些地方：" if now else ""), more or now
    return {"title": title, "changes": changes, "time": time.time()}
