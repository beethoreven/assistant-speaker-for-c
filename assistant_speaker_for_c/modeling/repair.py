"""用原圖修正切好的圖層。

切圖是把看不到的地方也猜出來，難免有錯：前後順序顛倒、整塊頭髮或脖子不見、線條變糊。
原圖上看得見的地方一定是對的，所以：
1. 該在前面卻被蓋住的手臂往前移，披風蓋住上臂的那塊再疊回去。
2. 整塊遺失的頭髮、脖子、睫毛從原圖補回來；原圖有、所有圖層都沒有的地方也補上。
3. 看得見的地方貼回原圖的顏色與清晰度。

有沒有缺東西是看像素，不是看圖層名稱：短髮沒有後髮、打赤膊沒有上衣，都是正常的。

最後加上原圖沒有的：臉頰的紅暈（害羞時才出現），以及使用者給的第二張圖上閉著的眼睛和嘴巴。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PIL import Image
from scipy import ndimage
from scipy.spatial import cKDTree

from assistant_speaker_for_c.modeling import closed, mouth as mouths

NEEDED = {"face": "臉", "mouth": "嘴巴"}  # 沒有這兩個就沒辦法說話和做表情；其他的少了都補得回來
EYES = ("eyewhite", "irides", "eyelash")
BODY = ("topwear", "neck", "bottomwear", "legwear", "footwear", "handwear")
FEW = 20  # 顏色少於這麼多點就不能拿來比


class Missing(ValueError):
    """這張圖切不出一定要有的部分，換一張圖才有用。"""


@dataclass
class Layer:
    name: str
    pixels: np.ndarray  # 高×寬×4，0～255

    @property
    def alpha(self) -> np.ndarray:
        return self.pixels[..., 3] / 255


def soft(mask: np.ndarray, sigma: float = 1.0) -> np.ndarray:
    return ndimage.gaussian_filter(mask.astype(np.float32), sigma)


def grow(mask: np.ndarray, steps: int) -> np.ndarray:
    return ndimage.binary_dilation(mask, iterations=steps) if steps > 0 else mask


def shrink(mask: np.ndarray, steps: int) -> np.ndarray:
    return ndimage.binary_erosion(mask, iterations=steps)


def large(mask: np.ndarray, pixels: float, opening: int = 2) -> np.ndarray:
    """只留下夠大的區塊，細線和雜點不算。"""
    mask = ndimage.binary_opening(mask, iterations=opening)
    labels, count = ndimage.label(mask)
    sizes = ndimage.sum(mask, labels, range(1, count + 1))
    return np.isin(labels, [i + 1 for i, size in enumerate(sizes) if size > pixels])


def painted(colors: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    return np.dstack([colors, np.clip(alpha, 0, 1) * 255]).astype(np.float32)


BLUSH = "blush"  # 綁定工具認得這個名稱；沒有這一層的角色，害羞時會整張臉染紅
BLUSH_COLOR = (238, 104, 104)


def with_blush(layers: list[tuple[str, Image.Image]]) -> list[tuple[str, Image.Image]]:
    """在臉的上面、五官的下面加一層紅暈，位置照眼睛和嘴巴推算。"""
    boxes = {name: image.getchannel("A").point(lambda v: 255 if v > 60 else 0).getbbox() for name, image in layers}
    eyes = [boxes.get(f"eyewhite-{side}") or boxes.get(f"irides-{side}") for side in "rl"]
    mouth, face = boxes.get("mouth"), boxes.get("face")
    if boxes.get(BLUSH) or not (mouth and face and all(eyes)):
        return layers
    size = layers[0][1].width
    y, x = np.mgrid[0:size, 0:size].astype(np.float32)
    middle = (eyes[0][0] + eyes[0][2] + eyes[1][0] + eyes[1][2]) / 4
    alpha = np.zeros((size, size), np.float32)
    for left, top, right, bottom in eyes:
        wide = (right - left) * .62
        center = (left + right) / 2
        center += (center - middle) * .12  # 比眼睛再往外一點
        level = bottom + ((mouth[1] + mouth[3]) / 2 - bottom) * .36
        away = ((x - center) / wide) ** 2 + ((y - level) / (wide * .5)) ** 2
        alpha = np.maximum(alpha, np.exp(-away * 1.6))
    skin = np.asarray(next(image for name, image in layers if name == "face").getchannel("A")) / 255
    alpha = np.where(alpha < .03, 0, alpha) * skin * .62  # 不畫到臉的外面
    image = Image.fromarray(painted(np.full((size, size, 3), BLUSH_COLOR, np.float32), alpha).astype(np.uint8), "RGBA")
    at = next(i for i, (name, _) in enumerate(layers) if name == "face") + 1
    return [*layers[:at], (BLUSH, image), *layers[at:]]


class Repair:
    def __init__(self, original: Image.Image, layers: list[tuple[str, Image.Image]], mouth_open: bool | None = None,
                 second: Image.Image | None = None, use: tuple[str, ...] = ("eyes", "mouth")):
        """mouth_open：有人看過圖就告訴它嘴巴有沒有張開；None 是不知道，自己判斷。
        second：同一張圖、眼睛和嘴巴閉著的樣子；use 是裡面真的閉著、可以用的部分。"""
        self.mouth_open, self.second, self.use = mouth_open, second, use
        self.original = np.asarray(original.convert("RGB")).astype(np.float32)
        self.size = self.original.shape[0]
        self.layers = [Layer(name, self._fit(image)) for name, image in layers]
        self.log: list[str] = []
        if missing := [said for name, said in NEEDED.items() if self.find(name) is None]:
            raise Missing("、".join(missing))
        self._learn_colors()
        self._measure()

    def _fit(self, image: Image.Image) -> np.ndarray:
        image = image.convert("RGBA")
        image.putalpha(image.getchannel("A").point(lambda v: 0 if v < 16 else v))
        image = image.convert("RGBa").resize((self.size, self.size), Image.LANCZOS).convert("RGBA")
        return np.asarray(image).astype(np.float32)

    def find(self, name: str) -> int | None:
        return next((i for i, layer in enumerate(self.layers) if layer.name == name), None)

    def layer(self, name: str) -> Layer:
        """沒有這一層就給一張空的。"""
        at = self.find(name)
        return Layer(name, np.zeros((self.size, self.size, 4), np.float32)) if at is None else self.layers[at]

    def cover(self, *names: str) -> np.ndarray:
        """這些開頭的圖層合起來遮住的地方。"""
        return np.max([np.zeros((self.size, self.size)), *(layer.alpha for layer in self.layers if layer.name.startswith(names))], 0)

    def off(self, colors: np.ndarray) -> np.ndarray:
        """每個點跟原圖差多少。"""
        return np.abs(colors - self.original).mean(2)

    def composite(self) -> tuple[np.ndarray, np.ndarray]:
        colors = np.zeros((self.size, self.size, 3), np.float32)
        alpha = np.zeros((self.size, self.size), np.float32)
        for layer in self.layers:
            rows, across = (np.flatnonzero(layer.pixels[..., 3].any(axis)) for axis in (1, 0))
            if not len(rows):
                continue
            part = slice(rows[0], rows[-1] + 1), slice(across[0], across[-1] + 1)  # 多數圖層只佔一小塊，整張算很慢
            a = layer.pixels[part][..., 3] / 255
            colors[part] = colors[part] * (1 - a[..., None]) + layer.pixels[part][..., :3] * a[..., None]
            alpha[part] = alpha[part] * (1 - a) + a
        return colors, alpha

    def _learn_colors(self) -> None:
        """頭髮和皮膚各取一批原圖上的顏色，看每塊比較像哪一邊。只比平均色會把金髮當成膚色。"""
        random = np.random.default_rng(0)

        def tree(mask: np.ndarray) -> cKDTree:
            colors = self.original[mask]
            return cKDTree(colors[random.choice(len(colors), min(4000, len(colors)), replace=False)])

        def seen(layer: Layer, near: float) -> np.ndarray:
            return (layer.alpha > .97) & (self.off(layer.pixels[..., :3]) < near)

        front, back, face = self.layer("front hair"), self.layer("back hair"), self.layer("face")
        # 頭髮往後梳的，前面沒有頭髮或只有一點雜點，改看後面的；都沒有就是光頭，或整個包在帽子裡
        hair = [seen(front, 30), seen(back, 30) & (face.alpha < .03)]
        self.hair_colors = next((tree(mask) for mask in hair if mask.sum() >= FEW), None)
        skin = seen(face, 25) & (front.alpha < .03)
        if skin.sum() < FEW:
            raise ValueError("切好的圖跟原圖對不起來，請確認兩張是同一張圖。")
        self.skin_colors = tree(skin)

    def _measure(self) -> None:
        """臉的位置與大小、膚色，還有哪裡是背景。"""
        face = self.layer("face")
        ys, xs = np.where(face.alpha > .5)
        self.chin, self.middle = int(np.percentile(ys, 99.8)), int(np.median(xs))
        self.width = int(np.percentile(xs, 99) - np.percentile(xs, 1))
        self.skin = np.median(face.pixels[face.alpha > .9][:, :3], 0)
        edge = np.concatenate([self.original[:3].reshape(-1, 3), self.original[:, :3].reshape(-1, 3), self.original[:, -3:].reshape(-1, 3)])
        color = np.median(edge, 0)
        self.background = None  # 背景不是單一顏色，分不出哪裡是人
        spread = np.abs(edge - color).max(1)
        if (spread < 24).mean() > .6:
            # 只放寬到背景本身的雜訊：灰頭髮、灰衣服配灰背景時，差一點點就會被當成背景
            near = float(np.clip(np.percentile(spread[spread < 24], 95) * 1.5 + 6, 9, 24))
            away = np.abs(self.original - color).max(2)
            self.empty = away < near * 1.6  # 不管多小、有沒有被髮絲圍住，顏色像背景的就不是人
            labels, _ = ndimage.label(away < near)
            outside = np.unique(np.concatenate([labels[0], labels[:, 0], labels[:, -1]]))
            self.background = np.isin(labels, outside[outside > 0]) | large(away < near * .7, self.size ** 2 * .0002)  # 手臂和身體中間的空隙
            # 貼著背景、混到背景色的邊緣也算，不然人物旁邊會留下一圈背景的顏色
            tint, gray = color - color.mean(), self.original.mean(2, keepdims=True)
            tinted = ((self.original - gray) @ tint) / max(float(tint @ tint), 1) > .3 if np.abs(tint).max() > 30 else np.zeros_like(self.background)
            self.background |= grow(self.background, max(3, int(self.size * .006))) & (away < 40) | grow(self.background, max(6, int(self.size * .015))) & tinted

    def run(self) -> list[tuple[str, Image.Image]]:
        self.arms()
        self.hair_and_neck()
        self.uncover_neck()
        self.holes()
        self.lashes()
        self.colors()
        self.mouth()
        if self.second is not None:
            self.add_closed()
        self.edges()
        return with_blush([(layer.name, Image.fromarray(np.clip(layer.pixels, 0, 255).astype(np.uint8), "RGBA")) for layer in self.layers])

    # ---- 1. 手臂 ----

    def arms(self) -> None:
        area = self.size ** 2
        for name in ("handwear-r", "handwear-l"):
            at, top = self.find(name), self.find("topwear")
            if at is None or top is None or at > top:
                continue
            arm, clothes = self.layers[at], self.layers[top]
            seen = large((arm.alpha > .5) & (self.off(arm.pixels[..., :3]) < 45) & (self.off(clothes.pixels[..., :3]) > 40)
                         & (clothes.alpha > .3), area * .0004)
            # 金髮跟膚色接近，先排除頭髮
            seen &= ~grow(large(self._like_hair(seen), area * .0001), 3)
            seen = large(seen, area * .0008)
            if not seen.any():
                continue
            reach = grow(arm.alpha > .05, 14)
            solid = shrink(grow(seen, 2), 1)
            cover = reach & ~solid & (clothes.alpha > .05)
            # 藏在衣服底下的手臂只留一小段當重疊，其餘裁掉，身體動的時候才不會從披風透出來
            hidden = int(self.size * .018)
            arm.pixels[..., 3] *= soft(grow(seen, hidden), 1.5)
            near = grow(large((arm.alpha > .3) & ~grow(seen, 2), area * .0001), int(hidden * .7))  # 只蓋手臂被衣服遮住的那一端
            self.layers.insert(top, self.layers.pop(at))
            piece = painted(clothes.pixels[..., :3], soft(cover & near, .8) * clothes.alpha)
            self.layers.insert(top + 1, Layer("topwear " + name[-1], piece))
            self.log.append(f"{name} 移到衣服前面")

    def _like_hair(self, mask: np.ndarray) -> np.ndarray:
        colors = self.original[mask]
        result = np.zeros((self.size, self.size), bool)
        if len(colors) and self.hair_colors:
            result[mask] = self.hair_colors.query(colors)[0] + 3 < self.skin_colors.query(colors)[0]
        return result

    # ---- 2. 頭髮與脖子 ----

    def hair_and_neck(self) -> None:
        size, area = self.size, self.size ** 2
        colors, alpha = self.composite()
        shown = colors * alpha[..., None] + (1 - alpha[..., None]) * self.original
        wrong = large(self.off(shown) > 42, area * .0006)
        chin, middle, width, skin = self.chin, self.middle, self.width, self.skin
        behind = np.maximum(self.layer("back hair").alpha, self.layer("front hair").alpha)
        found: dict[str, list[np.ndarray]] = {"r": [], "l": []}
        labels, count = ndimage.label(wrong)
        for number in range(1, count + 1 if self.hair_colors else 1):
            piece = labels == number
            y, x = np.where(piece)
            some = self.original[piece][::7]
            hairy = self.hair_colors.query(some)[0].mean() < self.skin_colors.query(some)[0].mean()
            if chin - width * .2 < y.mean() < chin + width * .35 and abs(x.mean() - middle) < width * .4:
                continue  # 脖子另外處理
            if not hairy or y.min() <= chin - width * .3:
                continue
            strand = np.clip((self.off(colors) - 14) / 34, 0, 1) * grow(piece, 5)
            strand = np.maximum(strand, soft(shrink(piece, 1), .8))
            # 髮根往上延伸一段，跟頭上的頭髮重疊，擺動時才不會露縫
            start = y.min()
            columns = np.zeros(size, bool)
            columns[np.unique(x[y < start + 12])] = True
            up = int(width * .55)
            if (behind[max(0, start - up):start + 12, columns] > .5).sum() < columns.sum():
                continue  # 上面沒有頭髮接著：顏色像頭髮的刺青或衣服，不是頭髮
            for step in range(1, min(up, start + 1)):
                row = start - step
                strand[row] = np.maximum(strand[row], columns * behind[row] * min(1, (up - step) / (up * .5)))
            strand[start:start + 3] = np.maximum(strand[start:start + 3], columns * 1.0)
            side = "l" if x.mean() > middle else "r"
            found[side].append(strand)
            self.log.append(f"補回胸前長髮 {side}（{len(y)} 像素）")
        for side, strands in found.items():
            if strands:
                self.layers.insert(self.find("face"), Layer("front hair side-" + side, painted(self.original, np.max(strands, 0))))
        if self.find("neck") is None:
            self._neck(chin, middle, width, skin)

    def _neck(self, chin: int, middle: int, width: int, skin: np.ndarray) -> None:
        size, original = self.size, self.original
        clothes, face = self.layer("topwear"), self.layer("face")
        left, right = max(0, int(middle - width * .36)), int(middle + width * .36)
        rows = np.where(clothes.alpha[:, middle] > .5)[0]
        if not len(rows):
            return
        collar = int(rows.min())
        skinny = (np.abs(original - skin).mean(2) < 58) & (original[..., 0] > original[..., 2] + 18)
        zone = np.zeros((size, size), bool)
        zone[chin - int(width * .18):collar + int(width * .30), left:right] = True
        # 原圖那裡是皮膚、衣服圖層卻多畫的地方（領口後緣的細線）清掉
        wipe = np.zeros((size, size), bool)
        wipe[collar - int(width * .12):collar + int(width * .35), left:right] = True
        wipe = grow(large(wipe & skinny, 60, 1), 2) & (self.off(clothes.pixels[..., :3]) > 12)
        clothes.pixels[..., 3] *= 1 - soft(ndimage.binary_closing(wipe, iterations=2), .7)
        neck = large(zone & skinny & (face.alpha < .4), 60, 1)
        rows = np.where(neck.any(1))[0]
        if not len(rows):
            return
        alpha = soft(ndimage.binary_closing(neck, iterations=6), 1)
        colors = original.copy()
        below = rows[rows > chin + 2]
        reference = int(below[0]) if len(below) else int(rows[0])
        across = np.where(neck[reference])[0]
        wide = len(across) > 8
        first, last = (across.min(), across.max()) if wide else (int(middle - width * .2), int(middle + width * .2))
        shade = np.median(original[reference][across], 0) if len(across) else skin * .85
        fill = np.zeros(size, bool)
        fill[first:last] = True
        for row in range(chin - int(width * .30), min(size, collar + int(width * .28))):  # 下巴後面與領口裡面都多畫一點
            colors[row][fill & ~neck[row]] = shade
            alpha[row] = np.maximum(alpha[row], fill)
        self.layers.insert(1, Layer("neck", painted(colors, ndimage.gaussian_filter(alpha, 1.0))))
        self.log.append("補回脖子")

    def uncover_neck(self) -> None:
        """衣服圖層常把領口裡面也塗滿，蓋住原圖上看得見的脖子。"""
        neck, clothes, face = self.layer("neck"), self.layer("topwear"), self.layer("face")
        zone = np.zeros((self.size, self.size), bool)
        zone[max(0, self.chin - int(self.width * .4)):self.chin + int(self.width * 1.2), max(0, self.middle - int(self.width * .5)):self.middle + int(self.width * .5)] = True
        zone &= (neck.alpha > .9) & (clothes.alpha > .05)
        skinny = self.off(neck.pixels[..., :3]) + 12 < self.off(clothes.pixels[..., :3])
        wrong = large(zone & skinny & (face.alpha < .5) & (self.off(clothes.pixels[..., :3]) > 30), 60, 1)
        if not wrong.any():
            return
        # 藏在下巴後面的同一塊也要拿掉，頭動的時候才不會露出來
        color = np.median(clothes.pixels[wrong][:, :3], 0)
        same = zone & ((np.abs(clothes.pixels[..., :3] - color).mean(2) < 30) & (face.alpha > .5) | wrong)
        labels, _ = ndimage.label(grow(same, 2))
        gone = np.isin(labels, np.unique(labels[wrong])) & zone & (same | grow(wrong, 2))
        clothes.pixels[..., 3] *= 1 - soft(ndimage.binary_closing(gone, iterations=2), .7)
        self.log.append("露出被衣服蓋住的脖子")

    def holes(self) -> None:
        """原圖看得到、所有圖層都沒有的地方：推剪的鬢角、沒有切出來的後髮或衣服。"""
        if self.background is None:
            return
        area = self.size ** 2
        empty = large(~grow(self.background, 2) & ~self.empty & (self.composite()[1] < .5), area * .00025)
        labels, count = ndimage.label(empty)
        for number in range(1, count + 1):
            piece = labels == number
            some = self.original[piece][::5]
            y = np.where(piece)[0].mean()
            hairy = self.hair_colors is not None and np.median(self.hair_colors.query(some)[0]) < min(16, np.median(self.skin_colors.query(some)[0]))
            if hairy:
                name = "back hair"
            elif y < self.chin:
                name = "face"
            else:  # 接在哪一層旁邊就算哪一層的
                near = grow(piece, 4)
                touching = {layer.name: (layer.alpha[near] > .5).sum() for layer in self.layers if layer.name.startswith(BODY)}
                name = max(touching, key=touching.get, default="topwear")
                if self.find("topwear") is None and piece.sum() > area * .02 or not touching.get(name):
                    name = "topwear"
            if self.find(name) is None:
                self.layers.insert(0 if hairy else self.find("face"), Layer(name, np.zeros((self.size, self.size, 4), np.float32)))
            self._put_under(self.layer(name), piece)
            self.log.append(f"從原圖補回 {name}（{int(piece.sum())} 像素）")

    def _put_under(self, layer: Layer, piece: np.ndarray) -> None:
        """把原圖的這一塊墊在圖層下面，往旁邊多鋪一點（顏色取最近的），動的時候才不會露縫。"""
        reach = max(4, int(self.size * .008))
        nearest = ndimage.distance_transform_edt(~piece, return_distances=False, return_indices=True)
        extra = soft(grow(piece, reach) & ~self.background | piece, .8)
        alpha = layer.alpha
        total = alpha + extra * (1 - alpha)
        colors = layer.pixels[..., :3] * alpha[..., None] + self.original[tuple(nearest)] * (extra * (1 - alpha))[..., None]
        layer.pixels[..., :3] = colors / np.maximum(total, 1e-3)[..., None]
        layer.pixels[..., 3] = total * 255

    def lashes(self) -> None:
        """細長的眼睛常常沒有切出睫毛。沒有這一層的話，上眼線會消失，閉眼時整個眼睛不見。"""
        light = self.original @ np.array([.299, .587, .114], np.float32)
        skin = float(self.skin @ np.array([.299, .587, .114]))
        brows = grow(self.cover("eyebrow") > .3, max(2, int(self.width * .012)))
        for side in "rl":
            inside = np.maximum(self.layer(f"eyewhite-{side}").alpha, self.layer(f"irides-{side}").alpha) > .3
            if self.find(f"eyelash-{side}") is not None or self.find("eyelash") is not None or inside.sum() < 30:
                continue
            ys, xs = np.where(inside)
            left, right, top, bottom = xs.min(), xs.max(), ys.min(), ys.max()
            w, h = right - left, bottom - top
            # 每一欄只取眼睛上半部以上的，下睫毛不要
            limit = np.interp(np.arange(self.size), [left, right], [top + h * .6] * 2)
            for x in range(left, right + 1):
                if (column := np.where(inside[:, x])[0]).size:
                    limit[x] = column.min() + max(3, h * .3)
            limit = ndimage.gaussian_filter1d(limit, max(2, w * .05))  # 不然線的下緣會是鋸齒狀，閉眼時很明顯
            row = np.arange(self.size)[:, None]
            zone = (row <= limit[None, :]) & (row >= top - max(w * .3, h * .8))
            zone[:, :max(0, int(left - w * .35))] = zone[:, int(right + w * .35):] = False
            dark = zone & (light < skin * .62) & ~brows
            labels, _ = ndimage.label(grow(dark, 1))
            touching = np.unique(labels[grow(inside, 5) & dark])
            line = np.isin(labels, touching[touching > 0]) & dark
            if line.sum() < w * .8:
                continue
            strength = np.clip((skin * .8 - light) / (skin * .35), 0, 1) * soft(grow(line, 2) & zone & ~brows, .6)
            color = np.median(self.original[line & (light <= np.median(light[line]))], 0)
            solid = np.where((strength > .9)[..., None], self.original, color)
            at = max(i for i, layer in enumerate(self.layers) if layer.name in (f"eyewhite-{side}", f"irides-{side}"))
            self.layers.insert(at + 1, Layer(f"eyelash-{side}", painted(solid, strength)))
            self.log.append(f"補回睫毛 {side}")

    # ---- 3. 顏色 ----

    def colors(self) -> None:
        uncovered = np.ones((self.size, self.size), np.float32)
        # 臉上緊貼五官的地方不貼：貼了會留下眼線和嘴角的輪廓，閉眼、閉嘴時看得到
        features = grow(self.cover(*EYES, "eyebrow", "mouth", "nose") > .05, max(3, int(self.width * .016)))
        person = np.ones((self.size, self.size), np.float32) if self.background is None else 1 - soft(grow(self.background, 1), .7)
        for layer in reversed(self.layers):
            alpha, pixels = layer.alpha, layer.pixels
            if layer.name.startswith("irides"):  # 瞳孔很小：整片校正成原圖的顏色，看得見的地方直接用原圖
                seen = uncovered * alpha > .6
                if seen.sum() > 20:
                    pixels[..., :3] += np.median(self.original[seen] - pixels[..., :3][seen], 0)
                share = np.clip((uncovered * alpha - .6) / .3, 0, 1)
            elif layer.name.startswith(("eye", "ears", "nose")):  # 五官線條細，門檻放低才貼得回清楚的線
                share = np.clip((uncovered * alpha - .3) / .35, 0, 1)
            else:  # 差太多代表原圖那裡是別的東西，不貼
                share = soft(shrink((uncovered > .97) & (alpha > .97), 1), .7) * np.clip((70 - self.off(pixels[..., :3])) / 25, 0, 1)
            share = share * person  # 邊緣沾到的背景色不要貼進來
            if layer.name == "face":
                share = share * (1 - soft(features, 1.5))
                self._match(pixels, share)
            if layer.name != "mouth":  # 臉上原本的嘴角陰影會跟著貼回來，嘴巴沿用切好的
                share = share[..., None]
                pixels[..., :3] = pixels[..., :3] * (1 - share) + self.original * share
            uncovered = uncovered * (1 - alpha)
        self._repaint(features)

    def _match(self, pixels: np.ndarray, share: np.ndarray) -> None:
        """沒有貼到原圖的地方，顏色照旁邊貼到的調整，不然嘴巴閉起來會看到一塊顏色不同的皮膚。"""
        sigma = max(6.0, self.width * .06)
        weight = ndimage.gaussian_filter(share, sigma)
        shift = np.dstack([ndimage.gaussian_filter((self.original[..., i] - pixels[..., i]) * share, sigma) for i in range(3)])
        pixels[..., :3] += shift / np.maximum(weight, 1e-3)[..., None] * np.clip(weight / .02, 0, 1)[..., None]

    def _repaint(self, features: np.ndarray) -> None:
        """臉和身體上看得見、顏色卻還是差很多的地方直接用原圖：缺的圖層前面都補過了，剩下的是切圖畫錯，
        或是貼著臉的鬢角、頭髮沒有切出來。五官旁邊的不算，不然閉眼、閉嘴時會看到輪廓。"""
        wrong = large(self.off(self.composite()[0]) > 45, self.size ** 2 * .00012, 1)
        if self.background is not None:
            wrong &= ~grow(self.background, 2)
        uncovered = np.ones((self.size, self.size), np.float32)
        for layer in reversed(self.layers):
            alpha = layer.alpha
            if layer.name.startswith((*BODY, "face")):
                here = wrong & (uncovered * alpha > .9)
                if layer.name == "face":
                    here = large(here & ~features, self.size ** 2 * .0002)
                share = soft(grow(here, 1), .8)[..., None] * (alpha > .9)[..., None]
                layer.pixels[..., :3] = layer.pixels[..., :3] * (1 - share) + self.original * share
            uncovered = uncovered * (1 - alpha)

    # ---- 4. 嘴巴與邊緣 ----

    def mouth(self) -> None:
        layer = self.layer("mouth")
        image = Image.fromarray(np.clip(layer.pixels, 0, 255).astype(np.uint8), "RGBA")
        if not (mouths.is_open(image) if self.mouth_open is None else self.mouth_open):
            layer.pixels = np.asarray(mouths.opened(image)).astype(np.float32)
            self.log.append("嘴巴是閉著的，換成張開的")
        elif (own := self._own_mouth(layer)) is not None:
            layer.pixels = own
            self.log.append("嘴巴去掉多切的皮膚")

    def _own_mouth(self, layer: Layer) -> np.ndarray | None:
        """張開的嘴用原圖的，只留嘴唇以內。切好的嘴連著一圈皮膚：綁定工具會沿著外緣描唇線、取那裡的顏色，
        說話時外面就多一圈，閉起來的線又淡又細。分不出嘴唇的邊緣就回傳 None，照切好的用。"""
        ys, xs = np.where(layer.alpha > .3)
        if not len(ys):
            return None
        wide = xs.max() - xs.min()
        zone = np.zeros((self.size, self.size), bool)
        margin = max(2, int(wide * .08))
        zone[max(0, ys.min() - margin):ys.max() + margin, max(0, xs.min() - margin):xs.max() + margin] = True
        rim = zone & ~(layer.alpha > .3) & (self.layer("face").alpha > .9)
        skin = np.median(self.original[rim], 0) if rim.sum() > 30 else self.skin
        light = self.original.mean(2)
        contrast = max(14.0, 34 * min(1.0, float(skin.max()) / 240))  # 膚色越深，嘴唇跟皮膚差得越少
        differs = zone & (np.abs(self.original - skin).max(2) > contrast)
        differs = zone & ndimage.binary_closing(differs, iterations=2)  # 牙齒和口腔交界的顏色可能剛好像皮膚，不能斷成兩塊
        labels, _ = ndimage.label(differs)
        inside = differs & (layer.alpha > .5) & (light < mouths.DARK)
        if inside.sum() < 20:
            return None
        main = np.bincount(labels[inside]).argmax()  # 口腔所在的那一塊；嘴唇下面的陰影是另一塊，留給臉
        shape = ndimage.binary_fill_holes(labels == main)
        across = np.where(shape.any(0))[0]
        if across[-1] - across[0] < wide * .5:
            return None
        return painted(self.original, soft(shape, .7))

    def add_closed(self) -> None:
        """第二張圖上閉著的眼睛和嘴巴各做成一層，綁定工具會在閉上的時候換成它們。"""
        parts = self.cover(*EYES, "mouth")
        top = max(0, self.chin - int(self.width * 1.9))
        box = (max(0, self.middle - self.width), top, min(self.size, self.middle + self.width), min(self.size, self.chin + int(self.width * .3)))
        ignore = grow(parts > .05, int(self.width * .05))
        picture = closed.align(self.original, self.second, box, ignore)
        if picture is None and self.background is not None:  # 可能只是背景不一樣，只拿人物再比一次
            picture = closed.align(self.original, self.second, box, ignore | self.background)
        if picture is None:
            self.log.append(closed.DIFFERENT)
            return
        face = self.layer("face")
        brows = grow(self.cover("eyebrow", "nose") > .2, 2)
        wanted = [(f"eye_close-{side}", tuple(f"{part}-{side}" for part in EYES), .3, .35) for side in "rl"] if "eyes" in self.use else []
        wanted += [("mouth_close", ("mouth",), .25, .2)] if "mouth" in self.use else []
        for name, names, wide, high in wanted:
            covered = self.cover(*names) > .2
            if not covered.any():
                continue
            ys, xs = np.where(covered)
            w = xs.max() - xs.min()
            zone = np.zeros_like(covered)
            zone[max(0, int(ys.min() - w * high)):int(ys.max() + w * high), max(0, int(xs.min() - w * wide)):int(xs.max() + w * wide)] = True
            made = closed.lift(face.pixels[..., :3], picture, zone & ~brows & (face.alpha > .95))
            if made is None:
                self.log.append(f"第二張圖上找不到 {name}")
                continue
            at = max(i for i, layer in enumerate(self.layers) if layer.name.startswith(names))
            self.layers.insert(at + 1, Layer(name, made))
            self.log.append(f"加上 {name}")

    def edges(self) -> None:
        """圖片左右補成正方形的邊不要：補的邊是整列同色。"""
        flat = np.abs(np.diff(self.original, axis=1)).sum((0, 2)) < 1e-3
        left, right = 0, self.size - 1
        while left < self.size // 4 and flat[left]:
            left += 1
        while right > self.size * 3 // 4 and flat[right - 1]:
            right -= 1
        for layer in self.layers:
            layer.pixels[:, :left, 3] = 0
            layer.pixels[:, right:, 3] = 0
