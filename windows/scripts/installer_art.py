"""畫安裝精靈要用的圖：背景（左邊一塊品牌色）、按鈕和進度條。顏色跟 App 的「柔光」風格一樣。由 package-windows.sh 執行。

用法：python windows/scripts/installer_art.py <圖示.png> <版本> <輸出資料夾>
按鈕的字畫在圖裡：安裝精靈的元件沒辦法自己畫漸層和圓角。要改字，installer.iss 裡的檔名對照也要改。
"""

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

SHADE, DEEP, BASE, INK = (0x86, 0x8C, 0xFF), (0x43, 0x18, 0xFF), (0xF1, 0xF4, 0xFE), (0x1B, 0x25, 0x4B)
PANEL, WIDE, HIGH = 200, 596, 432  # 視窗在 100% 縮放時的大小，左邊那塊佔 200
SCALES = (100, 125, 150, 200, 250)
MAIN = {"install": "安裝", "update": "更新", "finish": "完成"}
PLAIN = {"cancel": "取消", "browse": "換位置"}


def font(size: float, bold: bool = False) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(f"C:/Windows/Fonts/{'msjhbd' if bold else 'msjh'}.ttc", round(size), index=1)  # index 1 是 UI 版


def gradient(wide: int, high: int) -> Image.Image:
    """左上到右下的漸層。"""
    small = Image.new("RGB", (64, 64))
    small.putdata([tuple(round(a + (b - a) * (x + y) / 126) for a, b in zip(SHADE, DEEP)) for y in range(64) for x in range(64)])
    return small.resize((wide, high), Image.Resampling.BICUBIC)


def rounded(wide: int, high: int, radius: float) -> Image.Image:
    mask = Image.new("L", (wide * 4, high * 4))
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, wide * 4 - 1, high * 4 - 1), radius * 4, fill=255)
    return mask.resize((wide, high), Image.Resampling.LANCZOS)


def back(icon: Image.Image, version: str, scale: float) -> Image.Image:
    wide, high, panel = round(WIDE * scale), round(HIGH * scale), round(PANEL * scale)
    image = Image.new("RGB", (wide, high), BASE)
    side = gradient(panel, high)
    glow = Image.new("L", (panel * 4, high * 4))
    pen = ImageDraw.Draw(glow)
    for x, y, r in ((0.05, 0.02, 0.62), (1.0, 0.98, 0.78)):  # 兩個淡淡的圓，不要太平
        pen.ellipse([panel * 4 * (x - r), high * 4 * y - panel * 4 * r, panel * 4 * (x + r), high * 4 * y + panel * 4 * r], fill=26)
    side.paste((255, 255, 255), mask=glow.resize((panel, high), Image.Resampling.LANCZOS))
    size = round(88 * scale)
    side.paste(icon.convert("RGB").resize((size, size), Image.Resampling.LANCZOS), ((panel - size) // 2, round(112 * scale)), rounded(size, size, 20 * scale))
    pen = ImageDraw.Draw(side)
    pen.text((panel / 2, 236 * scale), "語音助教", (255, 255, 255), font(21 * scale, True), "mm")
    pen.text((panel / 2, 264 * scale), f"版本 {version}", (226, 224, 255), font(12.5 * scale), "mm")
    image.paste(side, (0, 0))
    return image


def button(text: str, main: bool, scale: float) -> Image.Image:
    wide, high = round((104 if main else 84) * scale), round(36 * scale)
    image = Image.new("RGBA", (wide, high), (*BASE, 0))
    image.paste(gradient(wide, high) if main else Image.new("RGB", (wide, high), (0xE1, 0xE5, 0xF6)), mask=rounded(wide, high, high / 2))
    ImageDraw.Draw(image).text((wide / 2, high / 2), text, (255, 255, 255, 255) if main else (*INK, 255), font(14 * scale, main), "mm")
    return image


def bar(scale: float, filled: bool) -> Image.Image:
    wide, high = round(332 * scale), round(10 * scale)
    image = Image.new("RGBA", (wide, high), (*BASE, 0))
    image.paste(gradient(wide, high) if filled else Image.new("RGB", (wide, high), (0xDD, 0xE2, 0xF5)), mask=rounded(wide, high, high / 2))
    return image


def main(icon: str, version: str, folder: str) -> None:
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    picture = Image.open(icon)
    for scale in SCALES:
        back(picture, version, scale / 100).save(out / f"back-{scale}.png")
        bar(scale / 100, False).save(out / f"track-{scale}.png")
        bar(scale / 100, True).save(out / f"filled-{scale}.png")
        for names, kind in ((MAIN, True), (PLAIN, False)):
            for name, text in names.items():
                button(text, kind, scale / 100).save(out / f"{name}-{scale}.png")


if __name__ == "__main__":
    main(*sys.argv[1:])
