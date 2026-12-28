"""使用者自己的畫風規格（Style DNA）：一份文件，加上幾張示範畫法的成品圖。所有角色共用，內容原封不動，不交給 Claude 改寫。

存在狀態資料夾的 style-dna/。它只管畫法；角色的長相看參考圖，姿勢和構圖看建模的要求。
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from assistant_speaker_for_c import state
from assistant_speaker_for_c.modeling.pictures import KINDS as PICTURE_KINDS, convert

KINDS = (".md", ".markdown", ".txt")
LARGEST = 200_000
MOST_PICTURES = 4


def folder() -> Path:
    return state.state_dir() / "style-dna"


def document() -> Path | None:
    return next((path for path in sorted(folder().glob("*")) if path.suffix.lower() in KINDS), None)


def pictures() -> list[Path]:
    return sorted(folder().glob("*.jpg"))


def current() -> dict:
    path = document()
    title = ""
    if path:
        lines = path.read_text(encoding="utf-8").splitlines()
        title = next((line.lstrip("# ").strip() for line in lines if line.strip()), "")[:80]
    return {"name": path.name if path else "", "title": title, "pictures": [str(picture) for picture in pictures()]}


def put(source: str) -> None:
    """文件就換掉原本那份，圖片就加進示範圖。"""
    path = Path(source).expanduser()
    if not path.is_file():
        raise ValueError("找不到這個檔案。")
    folder().mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() not in KINDS:
        if len(pictures()) >= MOST_PICTURES:
            raise ValueError(f"示範圖最多 {MOST_PICTURES} 張，先拿掉一張再加。")
        copy_picture(source, folder() / f"{max([int(p.stem) for p in pictures() if p.stem.isdigit()], default=0) + 1}.jpg", "jpeg")
        return
    data = path.read_bytes()
    try:
        empty = not data.decode("utf-8").strip()
    except UnicodeDecodeError as error:
        raise ValueError("這份文件不是 UTF-8 的文字檔。") from error
    if empty or len(data) > LARGEST:
        raise ValueError("這份文件是空的，或太大了。")
    if (old := document()) and old.read_bytes() != data:  # 換掉的留著，使用者那邊可能已經沒有了
        (folder() / "old").mkdir(exist_ok=True)
        old.replace(folder() / "old" / old.name)
    fresh = folder() / (path.name + ".new")
    fresh.write_bytes(data)
    if old := document():
        old.unlink()
    fresh.replace(folder() / path.name)


def remove_picture(name: str) -> None:
    found = next((picture for picture in pictures() if picture.name == name), None)
    if not found:
        raise ValueError("找不到這張圖。")
    found.unlink()


def copy_picture(source: str | Path, target: Path, kind: str) -> None:
    path = Path(source).expanduser()
    if not path.is_file():
        raise ValueError("找不到這張圖。")
    if not convert(path, target, kind):  # 順便確認它真的是圖片
        raise ValueError(f"讀不懂這個檔案，請用 {PICTURE_KINDS} 圖片。")


def pack(target: Path, name: str, reference: Path) -> list[Path]:
    """把要一起拖進 ChatGPT 的檔案放在同一個資料夾；檔名跟提示詞裡說的一樣。"""
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    files = [(reference, reference_name(name))]
    if path := document():
        files += [(path, path.name)] + [(picture, picture_name(index)) for index, picture in enumerate(pictures(), 1)]
    for source, called in files:
        shutil.copyfile(source, target / called)
    return [target / called for _, called in files]


def reference_name(name: str) -> str:
    safe = re.sub(r'[/:\\*?"<>|]', "-", name)  # 檔名不能有的字，Windows 比 Mac 多
    return f"{safe.strip('. ') or '新角色'}-角色參考圖.jpg"


def picture_name(index: int) -> str:
    return f"畫風示範-{index}.jpg"
