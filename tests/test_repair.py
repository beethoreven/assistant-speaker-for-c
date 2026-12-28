"""修圖：不同樣子的角色，切圖漏掉或畫錯不同的部分，修好之後都要跟原圖一樣。角色用程式畫，不用真的圖。"""

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter
from scipy import ndimage

from assistant_speaker_for_c.modeling import build, closed, mouth, psd, repair

SIZE = 512
SKIN, HAIR, SHIRT, INK, GRAY = (240, 190, 160), (190, 30, 40), (60, 60, 90), (40, 25, 25), (128, 128, 128)
Part = list[tuple[str, tuple, tuple]]


def person(hair: str = "short", shirt: bool = True, shut: bool = False) -> dict[str, Part]:
    """由下往上的圖層。hair：short、shaved、long（垂在背後）、front（垂在胸前）、bald、hat。"""
    parts: dict[str, Part] = {}
    if hair in ("long", "front"):
        parts["back hair"] = [("ellipse", (170, 40, 342, 240), HAIR), ("rectangle", (172, 130, 340, 330), HAIR)]
    parts["neck"] = [("rectangle", (228, 210, 284, 300), SKIN)]
    body = SHIRT if shirt else SKIN
    parts["topwear"] = [("rounded_rectangle", (150, 280, 362, 540), body), ("ellipse", (228, 262, 284, 312), SKIN)]
    parts["handwear-r"] = [("rounded_rectangle", (110, 300, 146, 540), body)]
    parts["handwear-l"] = [("rounded_rectangle", (366, 300, 402, 540), body)]
    parts["face"] = [("ellipse", (190, 70, 322, 246), SKIN)]
    if hair == "shaved":
        parts["face"] += [("rectangle", (172, 110, 200, 160), (150, 125, 112)), ("rectangle", (312, 110, 340, 160), (150, 125, 112))]
    for side, x in (("r", 206), ("l", 268)):
        if shut:
            parts[f"lid-{side}"] = [("ellipse", (x, 154, x + 38, 164), INK), ("ellipse", (x, 150, x + 38, 160), SKIN)]
            continue
        parts[f"eyewhite-{side}"] = [("ellipse", (x + 2, 144, x + 36, 162), (252, 252, 252))]
        parts[f"irides-{side}"] = [("ellipse", (x + 12, 145, x + 27, 162), (70, 110, 150))]
        parts[f"eyelash-{side}"] = [("rounded_rectangle", (x, 141, x + 38, 146), INK)]
    parts["eyebrow-r"] = [("rounded_rectangle", (206, 120, 242, 126), (90, 30, 30))]
    parts["eyebrow-l"] = [("rounded_rectangle", (270, 120, 306, 126), (90, 30, 30))]
    parts["mouth"] = [("rounded_rectangle", (236, 208, 276, 212), INK)] if shut else [("ellipse", (236, 200, 276, 226), (110, 35, 45)), ("rectangle", (244, 203, 268, 208), (250, 247, 245))]
    if hair == "hat":
        parts["headwear"] = [("ellipse", (180, 30, 332, 120), (40, 90, 60))]
    elif hair != "bald":
        parts["front hair"] = [("pieslice", (184, 50, 328, 180, 180, 360), HAIR)]
        if hair == "front":
            parts["front hair"] += [("rectangle", (184, 110, 200, 400), HAIR)]
    return parts


def paint(image: Image.Image, value: Part) -> None:
    draw = ImageDraw.Draw(image)
    for kind, box, color in value:
        getattr(draw, kind)(box[:4], *box[4:], fill=color)


def picture(parts: dict[str, Part], background=GRAY) -> Image.Image:
    """像生圖那樣，邊緣是柔的。"""
    image = Image.new("RGB", (SIZE, SIZE), background)
    for value in parts.values():
        paint(image, value)
    return image.filter(ImageFilter.GaussianBlur(.6))


def layers(parts: dict[str, Part], without: tuple = ()) -> list[tuple[str, Image.Image]]:
    result = []
    for name, value in parts.items():
        if name not in without:
            image = Image.new("RGBA", (SIZE, SIZE))
            paint(image, value)
            result.append((name, image))
    return result


def wrong(away: np.ndarray) -> int:
    """跟原圖明顯不一樣的點數。邊緣的柔邊不算。"""
    return int(ndimage.binary_opening(away > 40, iterations=2).sum())


def fixed(original: Image.Image, cut: list, **more) -> tuple[list[str], dict[str, np.ndarray], np.ndarray]:
    """修好的圖層名稱、內容，以及疊起來跟原圖差多少（背景算 0）。"""
    work = repair.Repair(original, cut, True, **more)
    made = work.run()
    ground = Image.new("RGBA", original.size, original.getpixel((2, 2)))
    for name, image in made:
        if name != repair.BLUSH and "_close" not in name:
            ground.alpha_composite(image)
    away = np.abs(np.asarray(ground.convert("RGB")).astype(int) - np.asarray(original).astype(int)).mean(2)
    return [name for name, _ in made], {name: np.asarray(image) for name, image in made}, away


@pytest.mark.parametrize("hair, shirt, lost", [
    ("short", True, ()),  # 短髮本來就沒有後髮
    ("shaved", True, ()),
    ("long", True, ()),
    ("long", True, ("back hair",)),  # 真的切漏了
    ("bald", True, ()),
    ("hat", True, ()),
    ("short", False, ("topwear",)),  # 打赤膊，沒有衣服
    ("short", True, ("eyelash-r", "eyelash-l")),
    ("short", True, ("handwear-l",)),
])
def test_every_kind_of_character_ends_up_like_the_picture(hair, shirt, lost):
    parts = person(hair, shirt)
    names, made, away = fixed(picture(parts), layers(parts, lost))
    assert wrong(away) < 60, "看得見的地方跟原圖不一樣"
    assert ("back hair" in names) == (hair == "long")
    assert {"eyelash-r", "eyelash-l"} <= set(names)
    assert not any(name.startswith("front hair side") for name in names)


@pytest.mark.parametrize("hair", ["short", "shaved", "long", "front", "bald", "hat"])
def test_a_character_that_was_cut_well_is_left_alone(hair):
    """切得好的角色不能越修越壞：什麼都不補，五官和頭髮跟切好的一樣。"""
    parts = person(hair)
    work = repair.Repair(picture(parts), layers(parts), True)
    made = dict(work.run())
    assert not [line for line in work.log if "補回" in line or "露出" in line]
    for name, image in layers(parts):
        if name != "mouth":
            before, after = (np.asarray(one)[..., 3].astype(int) for one in (image, made[name]))
            assert (np.abs(before - after) > 60).sum() < 30, name


@pytest.mark.parametrize("hair, front", [
    ("long", None), ("long", 255),  # 頭髮全部往後梳
    ("bald", 255), ("bald", 90),
    ("hat", 255), ("hat", 90),
])
def test_a_character_with_little_or_no_hair_in_front_still_works(hair, front):
    """前面沒有頭髮，或只切出一點雜點，不能當成兩張圖對不起來。front 是雜點有多不透明。"""
    parts = person(hair)
    parts.pop("front hair", None)
    cut = layers(parts)
    if front:
        speck = Image.new("RGBA", (SIZE, SIZE))
        paint(speck, [("rectangle", (254, 60, 257, 63), (*HAIR, front))])
        cut.append(("front hair", speck))
    names, made, away = fixed(picture(parts), cut)
    assert wrong(away) < 60, "看得見的地方跟原圖不一樣"
    assert not any(name.startswith("front hair side") for name in names)


def test_a_picture_of_something_else_is_refused():
    parts = person()
    with pytest.raises(ValueError, match="對不起來"):
        repair.Repair(Image.new("RGB", (SIZE, SIZE), GRAY), layers(parts), True)


def test_background_between_loose_strands_is_not_a_hole():
    """細髮絲圍住的背景還是背景，不能補成一塊；生圖的背景不會完全同色。"""
    parts = person("long")
    original = picture(parts)
    draw = ImageDraw.Draw(original)
    for shift in range(0, 60, 9):
        draw.arc((60 + shift // 2, 120 + shift, 200, 300 - shift // 3), 90, 270, fill=HAIR, width=2)
    pixels = np.asarray(original).astype(int)
    empty = np.abs(pixels - 128).max(2) < 3
    row, column = np.mgrid[0:SIZE, 0:SIZE]
    pixels[empty] += (6 * np.sin(row / 17) + 6 * np.cos(column / 23)).astype(int)[empty][:, None]
    work = repair.Repair(Image.fromarray(pixels.astype(np.uint8)), layers(parts), True)
    covered = np.max([np.asarray(image)[..., 3] for name, image in work.run()], 0)
    assert (covered[ndimage.binary_erosion(empty, iterations=3)] > 60).sum() == 0


@pytest.mark.parametrize("skin, lips", [(SKIN, None), (SKIN, (214, 120, 118)), ((120, 82, 62), (150, 60, 62))])
def test_an_open_mouth_keeps_its_own_shape_without_the_skin_around_it(skin, lips):
    """切好的嘴會連著一圈皮膚；綁定工具沿著外緣描唇線，所以外緣一定要是嘴唇。"""
    parts = {name: [(kind, box, skin if color == SKIN else color) for kind, box, color in value] for name, value in person("short").items()}
    if lips:
        parts["mouth"] = [("ellipse", (232, 196, 280, 230), lips), *parts["mouth"]]
    left, top, right, bottom = parts["mouth"][0][1]
    cut = layers({**parts, "mouth": [("ellipse", (left - 12, top - 10, right + 12, bottom + 16), skin), *parts["mouth"]]})
    _, made, away = fixed(picture(parts), cut)
    ys, xs = np.where(made["mouth"][..., 3] > 128)
    assert max(abs(xs.min() - left), abs(xs.max() - right), abs(ys.min() - top), abs(ys.max() - bottom)) <= 3
    assert wrong(away) < 60


def test_a_closed_mouth_is_still_drawn_the_same_way():
    parts = person("short", shut=True)
    cut = layers({**person("short"), "mouth": parts["mouth"]})
    made = dict(repair.Repair(picture(parts), cut, False).run())
    expected = mouth.opened(dict(cut)["mouth"])
    assert np.abs(np.asarray(made["mouth"]).astype(int) - np.asarray(expected)).max() <= 1


def test_a_shaved_side_that_was_not_cut_belongs_to_the_head():
    parts = person("shaved")
    cut = layers({**parts, "face": parts["face"][:1]})
    names, made, away = fixed(picture(parts), cut)
    assert wrong(away) < 60 and "back hair" not in names
    assert made["face"][140, 180, 3] > 200


def test_no_background_colour_is_left_around_the_character():
    green = (0, 250, 0)
    parts = person("shaved")
    original = np.asarray(picture(parts, green)).copy()
    original[102:112, 174:184] = (10, 120, 10)  # 頭髮和鬢角的夾角，邊線跟背景混在一起
    _, made, _ = fixed(Image.fromarray(original), layers({**parts, "face": parts["face"][:1]}))
    for name, image in made.items():
        colors = image[image[..., 3] > 60][:, :3].astype(int)
        assert (colors[:, 1] - np.maximum(colors[:, 0], colors[:, 2]) > 60).sum() < 40, name


def test_only_hair_that_hangs_from_the_head_is_restored_as_hair():
    """衣服上跟頭髮同色的圖案，切圖畫錯了也不能變成會飄的頭髮。"""
    parts = person("front")
    blank = {**parts, "front hair": parts["front hair"][:1]}
    names, _, away = fixed(picture(parts), layers(blank))
    assert "front hair side-r" in names and wrong(away) < 60

    parts = person("short")
    marked = {**parts, "topwear": [*parts["topwear"], ("ellipse", (220, 350, 300, 430), HAIR)]}
    names, _, away = fixed(picture(marked), layers(parts))
    assert not any("side" in name for name in names) and wrong(away) < 60


def test_a_neck_painted_over_by_the_clothes_is_uncovered():
    parts = person("short")
    dark = {**parts, "topwear": [*parts["topwear"], ("rectangle", (232, 225, 280, 300), (40, 30, 70))]}
    _, made, away = fixed(picture(parts), layers(dark))
    assert wrong(away) < 60
    assert made["topwear"][232, 256, 3] < 60  # 藏在下巴後面的也拿掉


def test_a_background_that_is_not_plain_still_works():
    parts = person("short")
    ramp = np.linspace(0, 255, SIZE)[None, :, None] * np.ones((SIZE, 1, 3))
    original = np.asarray(picture(parts)).copy()
    empty = (np.abs(original.astype(int) - 128).max(2) < 3)
    original[empty] = ramp[empty]
    names, _, _ = fixed(Image.fromarray(original), layers(parts))
    assert "face" in names


def test_a_picture_without_a_mouth_says_so():
    parts = person()
    with pytest.raises(repair.Missing, match="嘴巴"):
        repair.Repair(picture(parts), layers(parts, ("mouth",)))


@pytest.mark.parametrize("zoom, x, y", [(1, 0, 0), (.93, 22, 30), (1.08, -25, -14)])
def test_the_second_picture_gives_closed_eyes_and_a_closed_mouth(zoom, x, y):
    parts = person("short")
    shut = picture(person("short", shut=True))
    moved = Image.new("RGB", (SIZE, SIZE), GRAY)
    moved.paste(shut.resize((round(SIZE * zoom),) * 2, Image.LANCZOS), (x, y))
    moved = moved.point(lambda v: min(255, int(v * 1.04))).resize((700, 700), Image.LANCZOS)  # 重畫時顏色和圖片大小也會差一點
    names, made, away = fixed(picture(parts), layers(parts), second=moved)
    assert {"eye_close-r", "eye_close-l", "mouth_close"} <= set(names) and wrong(away) < 60
    for name, across, level in (("eye_close-r", 225, 162), ("eye_close-l", 287, 162), ("mouth_close", 256, 210)):
        ys, xs = np.where(made[name][..., 3] > 128)
        assert abs(xs.mean() - across) < 4 and abs(ys.mean() - level) < 4, name
        assert made[name][ys, xs][:, :3].mean() < 130  # 只有線，沒有連皮膚一起
    only, _, _ = fixed(picture(parts), layers(parts), second=moved, use=("mouth",))
    assert "mouth_close" in only and "eye_close-r" not in only


@pytest.mark.parametrize("first, second", [((512, 768), (512, 768)), ((512, 512), (512, 768)), ((768, 512), (512, 512))])
def test_the_two_pictures_do_not_have_to_be_square_or_the_same_shape(tmp_path, monkeypatch, first, second):
    """生圖的服務可能給直式、橫式，兩張也可能不一樣。"""
    monkeypatch.setattr(build, "SIZE", SIZE)

    def drawn(shut: bool, shape: tuple[int, int], name: str):
        paper = Image.new("RGB", shape, GRAY)
        paper.paste(picture(person("short", shut=shut)), ((shape[0] - SIZE) // 2, shape[1] - SIZE))
        paper.save(tmp_path / name)

    drawn(False, first, "first.png")
    drawn(True, second, "second.png")
    build.prepare(tmp_path / "first.png", tmp_path / "square.png")
    side = max(first)
    cut = []
    for name, image in layers(person("short")):
        paper = Image.new("RGBA", (side, side))
        paper.paste(image, ((side - SIZE) // 2, side - SIZE))
        cut.append((name, paper))
    psd.write(tmp_path / "cut.psd", cut, side)
    build.repair(tmp_path / "square.png", tmp_path / "cut.psd", tmp_path / "made.psd", "yes", str(tmp_path / "second.png"), "eyes,mouth")
    names = (tmp_path / "made.layers").read_text(encoding="utf-8").splitlines()
    assert {"eye_close-r", "eye_close-l", "mouth_close"} <= set(names)


def made_from(folder, first: Image.Image, second: Image.Image) -> tuple[list[str], np.ndarray]:
    """走跟正式流程一樣的檔案：回傳修好的圖層名稱，和補成正方形的第一張。"""
    first.save(folder / "first.png")
    second.save(folder / "second.png")
    build.prepare(folder / "first.png", folder / "square.png")
    psd.write(folder / "cut.psd", layers(person("short")), SIZE)
    build.repair(folder / "square.png", folder / "cut.psd", folder / "made.psd", "yes", str(folder / "second.png"), "eyes,mouth")
    return (folder / "made.layers").read_text(encoding="utf-8").splitlines(), np.asarray(Image.open(folder / "square.png"))


def cut_out(image: Image.Image, under: tuple) -> Image.Image:
    """去背的圖：背景全透明，底下留著看不見的顏色。"""
    pixels = np.asarray(image).copy()
    empty = np.abs(pixels.astype(int) - 128).max(2) < 3
    pixels[empty] = under
    return Image.fromarray(np.dstack([pixels, np.where(empty, 0, 255).astype(np.uint8)]), "RGBA")


@pytest.mark.parametrize("under", [(0, 0, 0), (255, 255, 255), (240, 190, 160)])
def test_pictures_with_a_transparent_background_work(tmp_path, monkeypatch, under):
    monkeypatch.setattr(build, "SIZE", SIZE)
    names, square = made_from(tmp_path, cut_out(picture(person("short")), under), cut_out(picture(person("short", shut=True)), under))
    assert {"eye_close-r", "eye_close-l", "mouth_close"} <= set(names)
    assert np.ptp(square[2, 2].astype(int)) < 6 and 90 < square[2, 2].mean() < 170  # 換成中灰色，不是底下的顏色


@pytest.mark.parametrize("background", [(250, 250, 250), (20, 20, 20), (0, 250, 0)])
def test_the_second_picture_may_have_another_background(tmp_path, monkeypatch, background):
    monkeypatch.setattr(build, "SIZE", SIZE)
    names, _ = made_from(tmp_path, picture(person("short")), picture(person("short", shut=True), background))
    assert {"eye_close-r", "eye_close-l", "mouth_close"} <= set(names)


def test_a_second_picture_of_something_else_is_left_out():
    parts = person("short")
    other = Image.fromarray(np.random.default_rng(0).integers(0, 255, (64, 64, 3), np.uint8)).resize((SIZE, SIZE))
    work = repair.Repair(picture(parts), layers(parts), True, other)
    assert not any("_close" in name for name, _ in work.run()) and closed.DIFFERENT in work.log
