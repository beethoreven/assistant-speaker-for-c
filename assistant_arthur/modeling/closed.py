"""第二張圖：同一個角色、同一個姿勢，只有眼睛和嘴巴閉著。

生圖的服務重畫時，人物的大小和位置會差一點，所以先照臉和頭髮對齊，再把眼睛、嘴巴那一塊跟臉不一樣的地方取下來。
"""

from __future__ import annotations

import numpy as np
from PIL import Image
from scipy import ndimage
from scipy.signal import fftconvolve

DIFFERENT = "第二張圖跟第一張對不起來，沒有用上"
ALIKE = .8  # 對齊之後，臉和頭髮至少要這麼像（1 是完全一樣）
SMALL = 80  # 先縮到臉的範圍這麼寬，找大概的位置


def _gray(pixels: np.ndarray) -> np.ndarray:
    return pixels @ np.array([.299, .587, .114], np.float32)


def _shrunk(gray: np.ndarray, scale: float) -> np.ndarray:
    size = (max(8, round(gray.shape[1] * scale)), max(8, round(gray.shape[0] * scale)))
    return np.asarray(Image.fromarray(gray.astype(np.float32), "F").resize(size, Image.BOX if scale < .5 else Image.BICUBIC, reducing_gap=None))


def _best(image: np.ndarray, part: np.ndarray, weight: np.ndarray) -> tuple[float, int, int]:
    """part 放在 image 的哪裡最像：（多像, x, y）。weight 是 0 的地方不比。"""
    if image.shape[0] < part.shape[0] or image.shape[1] < part.shape[1]:
        return -1, 0, 0
    total = weight.sum()
    centered = (part - (part * weight).sum() / total) * weight
    flip = (slice(None, None, -1),) * 2
    image = image - image.mean()
    cross = fftconvolve(image, centered[flip], "valid")
    mean = fftconvolve(image, weight[flip], "valid")
    square = fftconvolve(image ** 2, weight[flip], "valid")
    spread = np.maximum(square - mean ** 2 / total, 1e-3 * total)
    score = cross / np.sqrt(spread * max((centered ** 2 / np.maximum(weight, 1e-6)).sum(), 1e-6))
    y, x = np.unravel_index(int(score.argmax()), score.shape)
    return float(score[y, x]), int(x), int(y)


def align(first: np.ndarray, second: Image.Image, box: tuple[int, int, int, int], ignore: np.ndarray) -> np.ndarray | None:
    """把第二張縮放、平移到跟第一張一樣；box 是用來比對的頭部，ignore 是本來就不一樣的眼睛和嘴巴。對不起來回傳 None。"""
    size = first.shape[0]
    left, top, right, bottom = box
    picture = np.asarray(second.convert("RGB").resize((size, size), Image.LANCZOS)).astype(np.float32)
    target, other = _gray(first), _gray(picture)
    part, weight = target[top:bottom, left:right], 1 - ignore[top:bottom, left:right].astype(np.float32)
    zoom, x, y, score = 1.0, 0.0, 0.0, -1.0
    detail = SMALL / (right - left)
    around, step = [1.04 ** n for n in range(-12, 13)], .04
    while True:
        small, mask = _shrunk(part, detail), np.clip(_shrunk(weight, detail), 0, 1)
        tried = []
        for scale in around:
            image = _shrunk(other, detail * scale)
            if score < 0:
                near, far = 0, 0
            else:  # 已經知道大概在哪裡，只看附近
                margin = 6
                near = max(0, round(x * scale / zoom * detail) - margin)
                far = max(0, round(y * scale / zoom * detail) - margin)
                image = image[far:far + small.shape[0] + 2 * margin, near:near + small.shape[1] + 2 * margin]
            alike, at_x, at_y = _best(image, small, mask)
            tried.append((alike, scale, (at_x + near) / detail, (at_y + far) / detail))
        score, zoom, x, y = max(tried)
        if score < ALIKE - .25:
            return None
        if detail >= 1:
            break
        detail, step = min(1.0, detail * 2.2), step / 2.2
        around = [zoom * (1 + step * n) for n in range(-2, 3)]
    if score < ALIKE:
        return None
    # 第一張的 (left, top) 對到放大後第二張的 (x, y)
    move = (np.array([y - top, x - left])) / zoom
    return np.dstack([ndimage.affine_transform(picture[..., i], [1 / zoom, 1 / zoom], offset=move, order=1, mode="nearest") for i in range(3)])


def lift(face: np.ndarray, picture: np.ndarray, zone: np.ndarray) -> np.ndarray | None:
    """取下 zone 裡跟臉不一樣的部分，疊在臉上就是第二張圖的樣子。沒有東西回傳 None。"""
    if zone.sum() < 50:
        return None
    # 兩張的膚色會差一點，用這一塊裡最常見的差距校正
    picture = picture + np.median((face - picture)[zone], 0)
    away = np.abs(picture - face).max(2)
    fade = np.clip(ndimage.distance_transform_edt(zone) / 6, 0, 1)
    alpha = np.clip((away - 14) / 46, 0, 1) * fade
    solid = alpha > .5
    if solid.sum() < 20:
        return None
    # 只留跟主要線條連在一起的，零星的雜點不要
    labels, count = ndimage.label(alpha > .12, np.ones((3, 3)))
    sizes = ndimage.sum(solid, labels, range(1, count + 1))
    alpha = alpha * ndimage.gaussian_filter(np.isin(labels, [i + 1 for i, amount in enumerate(sizes) if amount >= max(8, sizes.max() * .04)]).astype(np.float32), .5)
    colors = face + (picture - face) / np.maximum(alpha, .15)[..., None]
    return np.dstack([np.clip(colors, 0, 255), np.clip(alpha, 0, 1) * 255]).astype(np.float32)
