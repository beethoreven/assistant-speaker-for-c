"""畫一張張開的嘴。綁定工具把圖上的嘴當成「張到最大」，閉嘴是把它壓扁，所以圖上的嘴一定要是張開的。"""

from __future__ import annotations

from PIL import Image, ImageDraw, ImageFilter

SCALE = 8
MARGIN = 24
DARK = 100  # 口腔內部的亮度
OPEN_SHARE = 0.12  # 深色至少佔嘴巴這麼多，才算張開


def _box(layer: Image.Image) -> tuple[int, int, int, int] | None:
    """嘴巴的範圍；切圖常在別處留下很淡的雜點，不算。"""
    return layer.getchannel("A").point(lambda v: 255 if v > 60 else 0).getbbox()


def is_open(layer: Image.Image) -> bool:
    """沒有人看過圖時的判斷：看得到深色的口腔就是張開的。形狀不可靠，閉著的嘴也會切出整片嘴唇。"""
    pixels = [(r + g + b) / 3 for r, g, b, a in layer.crop(_box(layer) or (0, 0, 1, 1)).get_flattened_data() if a > 128]
    return bool(pixels) and sum(value < DARK for value in pixels) / len(pixels) >= OPEN_SHARE


def draw(size: int, x: float, y: float, w: float, h: float) -> Image.Image:
    """中心在 (x, y)、寬 w 高 h 的嘴，畫在 size×size 的透明圖上。"""
    width, height = int((w + 2 * MARGIN) * SCALE), int((h + 2 * MARGIN) * SCALE)

    def at(u: float, v: float) -> tuple[float, float]:
        return (MARGIN + w * u) * SCALE, (MARGIN + h * v) * SCALE

    def curve(*points, steps: int = 40):
        a, b, c, d = (at(*p) for p in points)
        for i in range(steps + 1):
            t = i / steps
            yield tuple((1 - t) ** 3 * p + 3 * (1 - t) ** 2 * t * q + 3 * (1 - t) * t * t * r + t ** 3 * s for p, q, r, s in zip(a, b, c, d))

    # 上緣中間略凹（上唇弓），下緣圓一點
    top = [*curve((0, .22), (.18, -.02), (.40, -.04), (.5, .06)), *curve((.5, .06), (.60, -.04), (.82, -.02), (1, .22))]
    bottom = [*curve((1, .22), (.92, .86), (.70, 1), (.5, 1)), *curve((.5, 1), (.30, 1), (.08, .86), (0, .22))]
    shape = top + bottom
    mask = Image.new("L", (width, height), 0)
    ImageDraw.Draw(mask).polygon(shape, fill=255)
    inner = Image.new("RGBA", (width, height), (112, 38, 44, 255))
    paint = ImageDraw.Draw(inner)
    paint.ellipse((*at(.16, .58), *at(.84, 1.35)), fill=(214, 112, 112, 255))
    paint.ellipse((*at(.24, .64), *at(.76, 1.1)), fill=(226, 132, 130, 255))
    paint.polygon([*top, at(.90, .30), at(.5, .36), at(.10, .30)], fill=(250, 247, 245, 255))  # 上排牙齒
    mouth = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    mouth.paste(inner, (0, 0), mask)
    ImageDraw.Draw(mouth).line([*shape, shape[0]], fill=(104, 52, 46, 255), width=int(1.5 * SCALE), joint="curve")
    lips = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    paint = ImageDraw.Draw(lips)
    paint.line(top, fill=(214, 132, 126, 255), width=int(3.4 * SCALE), joint="curve")
    paint.line([*curve((.80, .93), (.62, 1.10), (.38, 1.10), (.20, .93))], fill=(226, 146, 138, 230), width=int(3.2 * SCALE), joint="curve")
    lips = lips.filter(ImageFilter.GaussianBlur(SCALE * .5))
    mouth = Image.alpha_composite(lips, mouth).resize((int(w + 2 * MARGIN), int(h + 2 * MARGIN)), Image.LANCZOS)
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    layer.paste(mouth, (int(x - w / 2 - MARGIN), int(y - h / 2 - MARGIN)))
    return layer


def opened(layer: Image.Image) -> Image.Image:
    """照閉著的嘴的位置和寬度，畫一張張開的。"""
    box = _box(layer)
    if not box:
        raise ValueError("切好的圖裡沒有嘴巴。")
    left, top, right, bottom = box
    width = right - left
    height = width * .7
    return draw(layer.width, (left + right) / 2, (top + bottom) / 2 + height * .22, width, height)
