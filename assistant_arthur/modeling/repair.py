"""用原圖修正切好的圖層。

切圖是把看不到的地方也猜出來，難免有錯：前後順序顛倒、整塊頭髮或脖子不見、線條變糊。
原圖上看得見的地方一定是對的，所以：
1. 該在前面卻被蓋住的手臂往前移，披風蓋住上臂的那塊再疊回去。
2. 整塊遺失的頭髮、脖子從原圖補回來。
3. 看得見的地方貼回原圖的顏色與清晰度。

最後加上原圖沒有的一層：臉頰的紅暈，平常看不見，害羞時才出現。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PIL import Image
from scipy import ndimage
from scipy.spatial import cKDTree

from assistant_arthur.modeling import mouth as mouths

NEEDED = ("face", "front hair", "back hair", "topwear", "mouth")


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
    def __init__(self, original: Image.Image, layers: list[tuple[str, Image.Image]], mouth_open: bool | None = None):
        """mouth_open：有人看過圖就告訴它嘴巴有沒有張開；None 是不知道，自己判斷。"""
        self.mouth_open = mouth_open
        self.original = np.asarray(original.convert("RGB")).astype(np.float32)
        self.size = self.original.shape[0]
        self.layers = [Layer(name, self._fit(image)) for name, image in layers]
        self.log: list[str] = []
        missing = [name for name in NEEDED if self.find(name) is None]
        if missing:
            raise ValueError("切好的圖少了這些部分：" + "、".join(missing) + "。通常是臉被擋住，或不是正面。")
        self._learn_colors()

    def _fit(self, image: Image.Image) -> np.ndarray:
        image = image.convert("RGBA")
        image.putalpha(image.getchannel("A").point(lambda v: 0 if v < 16 else v))
        image = image.convert("RGBa").resize((self.size, self.size), Image.LANCZOS).convert("RGBA")
        return np.asarray(image).astype(np.float32)

    def find(self, name: str) -> int | None:
        return next((i for i, layer in enumerate(self.layers) if layer.name == name), None)

    def layer(self, name: str) -> Layer:
        return self.layers[self.find(name)]

    def off(self, colors: np.ndarray) -> np.ndarray:
        """每個點跟原圖差多少。"""
        return np.abs(colors - self.original).mean(2)

    def composite(self) -> tuple[np.ndarray, np.ndarray]:
        colors = np.zeros((self.size, self.size, 3), np.float32)
        alpha = np.zeros((self.size, self.size), np.float32)
        for layer in self.layers:
            a = layer.alpha[..., None]
            colors = colors * (1 - a) + layer.pixels[..., :3] * a
            alpha = alpha * (1 - a[..., 0]) + a[..., 0]
        return colors, alpha

    def _learn_colors(self) -> None:
        """頭髮和皮膚各取一批原圖上的顏色，看每塊比較像哪一邊。只比平均色會把金髮當成膚色。"""
        random = np.random.default_rng(0)

        def tree(mask: np.ndarray) -> cKDTree:
            colors = self.original[mask]
            if len(colors) < 20:
                raise ValueError("切好的圖跟原圖對不起來，請確認兩張是同一張圖。")
            return cKDTree(colors[random.choice(len(colors), min(4000, len(colors)), replace=False)])

        hair, face = self.layer("front hair"), self.layer("face")
        self.hair_colors = tree((hair.alpha > .97) & (self.off(hair.pixels[..., :3]) < 30))
        self.skin_colors = tree((face.alpha > .97) & (hair.alpha < .03) & (self.off(face.pixels[..., :3]) < 25))

    def run(self) -> list[tuple[str, Image.Image]]:
        self.arms()
        self.hair_and_neck()
        self.colors()
        self.mouth()
        self.edges()
        return with_blush([(layer.name, Image.fromarray(np.clip(layer.pixels, 0, 255).astype(np.uint8), "RGBA")) for layer in self.layers])

    # ---- 1. 手臂 ----

    def arms(self) -> None:
        area = self.size ** 2
        for name in ("handwear-r", "handwear-l"):
            at, top = self.find(name), self.find("topwear")
            if at is None or at > top:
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
        if len(colors):
            result[mask] = self.hair_colors.query(colors)[0] + 3 < self.skin_colors.query(colors)[0]
        return result

    # ---- 2. 頭髮與脖子 ----

    def hair_and_neck(self) -> None:
        size, area = self.size, self.size ** 2
        colors, alpha = self.composite()
        shown = colors * alpha[..., None] + (1 - alpha[..., None]) * self.original
        wrong = large(self.off(shown) > 42, area * .0006)
        face = self.layer("face")
        ys, xs = np.where(face.alpha > .5)
        chin, middle = int(np.percentile(ys, 99.8)), int(np.median(xs))
        width = int(np.percentile(xs, 99) - np.percentile(xs, 1))
        skin = np.median(face.pixels[face.alpha > .9][:, :3], 0)
        behind = np.maximum(self.layer("back hair").alpha, self.layer("front hair").alpha)
        found: dict[str, list[np.ndarray]] = {"r": [], "l": []}
        labels, count = ndimage.label(wrong)
        for number in range(1, count + 1):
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
        left, right = int(middle - width * .36), int(middle + width * .36)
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

    # ---- 3. 顏色 ----

    def colors(self) -> None:
        uncovered = np.ones((self.size, self.size), np.float32)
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
            if layer.name != "mouth":  # 臉上原本的嘴角陰影會跟著貼回來，嘴巴沿用切好的
                share = share[..., None]
                pixels[..., :3] = pixels[..., :3] * (1 - share) + self.original * share
            uncovered = uncovered * (1 - alpha)

    # ---- 4. 嘴巴與邊緣 ----

    def mouth(self) -> None:
        layer = self.layer("mouth")
        image = Image.fromarray(np.clip(layer.pixels, 0, 255).astype(np.uint8), "RGBA")
        if not (mouths.is_open(image) if self.mouth_open is None else self.mouth_open):
            layer.pixels = np.asarray(mouths.opened(image)).astype(np.float32)
            self.log.append("嘴巴是閉著的，換成張開的")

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
