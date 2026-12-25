"""讀寫 PSD 的圖層。只處理切圖和綁定工具會用到的部分：8 位元 RGBA、沒有群組。"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

import numpy as np
from PIL import Image

SIDE = 8192  # 畫布和每個圖層最長的邊
PIXELS = 2 ** 29  # 所有圖層加起來。每一層都要一張跟畫布一樣大的圖；切圖網站給的是 768 見方、十幾層
TOO_BIG = "這個 PSD 太大了，請用切圖網站原本給的檔案。"


def read(path: Path) -> list[tuple[str, Image.Image]]:
    """由下往上的（名稱, 跟畫布一樣大的 RGBA 圖）。"""
    data = path.read_bytes()
    if data[:4] != b"8BPS":
        raise ValueError("這不是 PSD 檔。")
    height, width = struct.unpack(">II", data[14:22])
    at = 26
    for _ in range(2):  # 色彩模式、影像資源
        at += 4 + struct.unpack(">I", data[at:at + 4])[0]
    at += 8
    count = abs(struct.unpack(">h", data[at:at + 2])[0])
    if max(width, height) > SIDE or width * height * count > PIXELS:
        raise ValueError(TOO_BIG)
    at += 2
    records = []
    for _ in range(count):
        top, left, bottom, right, channels = struct.unpack(">4iH", data[at:at + 18])
        at += 18
        sizes = [struct.unpack(">hI", data[at + 6 * i:at + 6 * i + 6]) for i in range(channels)]
        at += 6 * channels + 12
        extra = struct.unpack(">I", data[at:at + 4])[0]
        at += 4
        name_at = at
        for _ in range(2):  # 遮罩、混合範圍
            name_at += 4 + struct.unpack(">I", data[name_at:name_at + 4])[0]
        name = data[name_at + 1:name_at + 1 + data[name_at]].decode("utf-8", "replace")
        at += extra
        records.append((name, top, left, bottom, right, sizes))
    layers = []
    for name, top, left, bottom, right, sizes in records:
        w, h = right - left, bottom - top
        if max(w, h) > SIDE:
            raise ValueError(TOO_BIG)
        planes = {}
        for channel, size in sizes:
            if w > 0 and h > 0:
                planes[channel] = _plane(data[at:at + size], w, h)
            at += size
        if not planes:
            continue
        alpha = planes.get(-1, np.full((h, w), 255, np.uint8))
        piece = Image.fromarray(np.dstack([planes[0], planes[1], planes[2], alpha]), "RGBA")
        canvas = Image.new("RGBA", (width, height))
        canvas.paste(piece, (left, top))
        layers.append((name, canvas))
    return layers


def _plane(data: bytes, w: int, h: int) -> np.ndarray:
    kind = struct.unpack(">H", data[:2])[0]
    if kind == 0:
        raw = data[2:2 + w * h]
    elif kind == 1:
        lengths = struct.unpack(f">{h}H", data[2:2 + 2 * h])
        at, rows = 2 + 2 * h, []
        for length in lengths:
            rows.append(_unpack_bits(data[at:at + length], w))
            at += length
        raw = b"".join(rows)
    elif kind in (2, 3):
        raw = zlib.decompressobj().decompress(data[2:], w * h + 1)  # 寫的大小和實際解開的可能差很多，最多只多解一個位元組
        if kind == 3:  # 每列存的是跟左邊的差
            return np.cumsum(np.frombuffer(raw, np.uint8).reshape(h, w), axis=1, dtype=np.uint8)
    else:
        raise ValueError(f"看不懂的 PSD 壓縮方式：{kind}")
    return np.frombuffer(raw, np.uint8).reshape(h, w)


def _unpack_bits(data: bytes, width: int) -> bytes:
    out, at = bytearray(), 0
    while at < len(data) and len(out) < width:
        code = data[at]
        at += 1
        if code < 128:
            out += data[at:at + code + 1]
            at += code + 1
        elif code > 128:
            out += data[at:at + 1] * (257 - code)
            at += 1
    return bytes(out[:width]).ljust(width, b"\0")


def write(path: Path, layers: list[tuple[str, Image.Image]], size: int) -> None:
    """layers 由下往上，每張都跟畫布一樣大。"""
    records, pixels, flat, count = b"", b"", Image.new("RGBA", (size, size)), 0
    for name, image in layers:
        box = image.getchannel("A").point(lambda v: 255 if v > 6 else 0).getbbox()
        if not box:
            continue
        left, top, right, bottom = box
        image = image.crop(box)
        flat.alpha_composite(image, (left, top))
        red, green, blue, alpha = image.split()
        planes = [(-1, alpha), (0, red), (1, green), (2, blue)]
        length = (right - left) * (bottom - top) + 2
        count += 1
        extra = _names(name, count + 1)
        records += struct.pack(">4iH", top, left, bottom, right, 4) + b"".join(struct.pack(">hI", i, length) for i, _ in planes)
        records += b"8BIMnorm" + bytes([255, 0, 0, 0]) + struct.pack(">I", len(extra)) + extra
        pixels += b"".join(b"\0\0" + plane.tobytes() for _, plane in planes)
    info = struct.pack(">h", count) + records + pixels
    info += b"\0" * (-len(info) % 2)
    section = struct.pack(">I", len(info)) + info + struct.pack(">I", 0)
    path.write_bytes(
        b"8BPS" + struct.pack(">H6xHIIHH", 1, 4, size, size, 8, 3) + struct.pack(">II", 0, 0)
        + struct.pack(">I", len(section)) + section + b"\0\0" + b"".join(plane.tobytes() for plane in flat.split())
    )


def _names(name: str, number: int) -> bytes:
    """圖層名稱（含 Unicode）與圖層編號：綁定工具靠編號對應圖層。"""
    short = name.encode()
    short = bytes([len(short)]) + short
    short += b"\0" * (-len(short) % 4)
    wide = struct.pack(">I", len(name)) + name.encode("utf-16-be")
    wide += b"\0" * (-len(wide) % 4)
    return (struct.pack(">II", 0, 0) + short + b"8BIMluni" + struct.pack(">I", len(wide)) + wide
            + b"8BIMlyid" + struct.pack(">II", 4, number))
