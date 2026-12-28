"""影像處理的步驟，由 pictures 開成子程序執行：做完就結束，用掉的幾百 MB 記憶體一起還回去。

python -m assistant_speaker_for_c.modeling.build convert 圖 輸出 jpeg|png 長邊（0 是不縮）
python -m assistant_speaker_for_c.modeling.build prepare 圖 輸出.png
python -m assistant_speaker_for_c.modeling.build repair 圖.png 切好的.psd 輸出.psd yes|no|unknown [閉著的圖 eyes,mouth]
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from assistant_speaker_for_c.modeling.pictures import MISSING

SIZE = 1344
CLEAR = (128, 128, 128, 255)  # 去背的圖補上的背景


def convert(source: Path, target: Path, kind: str, longest: int) -> None:
    """Windows 的轉檔（Mac 用系統的 sips）。JPEG 沒有透明，透明的地方變成白色。"""
    image = ImageOps.exif_transpose(Image.open(source))
    image = image.convert("RGBA" if image.has_transparency_data else "RGB")
    if longest:
        image.thumbnail((longest, longest), Image.LANCZOS)
    if kind == "jpeg" and image.mode == "RGBA":
        paper = Image.new("RGB", image.size, "white")
        paper.paste(image, mask=image.getchannel("A"))
        image = paper
    image.save(target, kind, **({"quality": 90} if kind == "jpeg" else {}))


def prepare(source: Path, target: Path) -> None:
    with Image.open(source) as image:
        if min(image.size) < 512:
            raise ValueError("圖太小了，短邊至少要 512。")
    squared(source).save(target)


def squared(source: Path) -> Image.Image:
    """補成正方形並調整大小。補的顏色取自圖片邊緣，才不會多出一條界線。"""
    with Image.open(source) as opened:
        image = ImageOps.exif_transpose(opened)
        if image.has_transparency_data:  # 去背的圖：透明的地方底下常是黑的，直接拿掉透明會跟黑頭髮混在一起
            image = image.convert("RGBA")
            image = Image.alpha_composite(Image.new("RGBA", image.size, CLEAR), image)
        image = image.convert("RGB")
    side = max(image.size)
    pixels = np.asarray(image)
    edge = np.concatenate([pixels[0], pixels[:, 0], pixels[:, -1]])
    canvas = Image.new("RGB", (side, side), tuple(int(v) for v in np.median(edge, 0)))
    canvas.paste(image, ((side - image.width) // 2, side - image.height))  # 上下不夠時補在上面，下面本來就會裁掉
    return canvas.resize((SIZE, SIZE), Image.LANCZOS)


def _whole(path: Path) -> Image.Image:
    """整張讀進記憶體，檔案馬上放開：修圖要好一陣子，Windows 上檔案開著的時候使用者換不了圖。"""
    with Image.open(path) as image:
        return image.convert("RGB")


def repair(source: Path, cut: Path, target: Path, mouth: str, second: str = "", use: str = "") -> None:
    from assistant_speaker_for_c.modeling import psd  # scipy 載入要一陣子，只有這一步用得到
    from assistant_speaker_for_c.modeling.repair import Repair

    work = Repair(_whole(source), psd.read(cut), {"yes": True, "no": False}.get(mouth), squared(Path(second)) if second else None, tuple(use.split(",")))
    layers = work.run()
    psd.write(target, layers, work.size)
    target.with_suffix(".layers").write_text("\n".join(name for name, _ in layers), encoding="utf-8")
    print("、".join(work.log) or "不用修")


if __name__ == "__main__":
    try:
        if sys.argv[1] == "convert":
            convert(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], int(sys.argv[5]))
        elif sys.argv[1] == "prepare":
            prepare(Path(sys.argv[2]), Path(sys.argv[3]))
        else:
            repair(Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]), *sys.argv[5:])
    except (ValueError, OSError) as error:  # 圖本身的問題，說明原因就好
        print(error, file=sys.stderr)
        sys.exit(MISSING if type(error).__name__ == "Missing" else 2)
