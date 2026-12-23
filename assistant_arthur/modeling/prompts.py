"""給 ChatGPT 的生圖提示詞，以及請 Claude 幫忙看圖的問題。

能不能順利切圖和綁定，取決於構圖、姿勢和嘴巴，所以這些要求是固定的；畫法照使用者自己的畫風規格（style.py）；
Claude 只負責描述角色的樣子和服裝要怎麼處理。
"""

from __future__ import annotations

from pathlib import Path

from assistant_arthur.modeling import style
from assistant_arthur.modeling.ask import ask

TEMPLATE = """請畫附件裡這個角色的正面立繪，用來製作 Live2D 類型的動態角色。這是重新畫一張，不是修改原圖。

附件怎麼用：
{files}

角色的樣子：{appearance}
{more}
下面的要求優先於所有附件：
構圖：正方形圖片，只有這一個角色，置中，從頭頂到腰部以下，臉要夠大。頭頂上方和左右兩側留空間，頭髮和手臂不要被圖片邊緣切到。
姿勢：身體和臉完全正對鏡頭，不歪頭、不側身、不仰頭。雙臂自然垂下，稍微離開身體，雙手露出來，不要交叉，也不要碰到臉或頭髮。
嘴巴：像在說「啊」一樣自然張開，清楚看得到口腔內部和上排牙齒，嘴形左右對稱。
眼睛：完全張開，直視鏡頭，兩隻一樣大。兩邊的眼睛和眉毛都要完整露出，頭髮不可以蓋住眼睛或橫過臉。
頭髮：自然垂下，不要隨風飄動。
服裝與配件：{adjust}
背景：單一的{background}，沒有漸層、陰影、光效或其他物件。"""

REFERENCE = "- 「{name}」是角色的唯一依據：五官、髮型、髮色、瞳色、膚色、服裝和配件都照它，不要重新設計。只有姿勢、視線、嘴巴、構圖和背景不照它，照最下面的要求。"
SAME_STYLE = "- 畫風也跟這張圖一樣。"
STYLE = "- 「{name}」是畫風規格：線條、上色、皮膚、頭髮、布料和光影的畫法都照它。它說的「內容不可改動」，在這裡指角色的長相、服裝和配件。"
SHOWN = "- 「{names}」只用來看畫法，裡面的人物、服裝、顏色和背景都不要帶進來。"

DEFAULT_ADJUST = "照原圖穿著。帽子和兜帽放下；披風或外套打開，披在肩膀後方，不要蓋住手臂和身體正面；手上不要拿東西，臉上不要戴會遮住五官的東西。"
DEFAULT_BACKGROUND = "中灰色"

DESCRIBE = """這是使用者想做成桌面動態角色的參考圖。等一下會請 ChatGPT 照這張圖畫一張正面立繪，再自動切成圖層、綁定成會動的角色。

請寫下面幾件事，全部用繁體中文：
- appearance：角色的樣子，讓沒看過圖的人也畫得出同一個人。依序寫臉和氣質、髮型髮色、眼睛、膚色、服裝的樣式顏色材質、飾品刺青等特徵。只寫看得到的，不要編。這張圖的姿勢、頭的角度、視線、嘴巴開合和畫風都不要寫，那些另外有規定。兩百字以內。
- adjust：畫成正面立繪時，服裝和配件要怎麼處理，才不會擋住臉、手臂和身體正面，或跟身體混在一起分不開。針對這個角色寫，沒有的東西不要提。一百字以內。
- background：單一背景色，要跟頭髮、皮膚和衣服都明顯不同，例如「中灰色」。
- name：給這個角色取的短名字，六個字以內。使用者有給名字就用使用者的。
{extra}"""

CHECK = """這張圖要切成圖層，做成會眨眼、說話、有表情的桌面動態角色。請檢查它能不能用。

mouth_open：嘴巴有沒有張開到看得見口腔內部。只有一條線或只看得到嘴唇都算沒有。
problems：會讓成品壞掉的問題，沒有就是空的。只看下面這些，小瑕疵不要列：
- 臉或身體不是正面（側臉、四分之三側面、明顯歪頭或仰頭）
- 有眼睛被頭髮或東西蓋住，或兩眼大小差很多
- 手或東西碰到臉、擋住身體正面，或雙臂交叉
- 頭頂、臉被圖片邊緣切掉
- 不只一個角色
- 背景複雜，跟角色分不開
嘴巴閉著不算問題，程式會處理。
fix：有問題時，寫一段可以直接貼給 ChatGPT 的修正指示，說清楚要改哪裡、其他保持不變。沒有問題就是空字串。
全部用繁體中文，問題每條二十字以內。"""

TUNE = """使用者正在設定一個桌面動態角色的個性。請依照使用者的描述，決定他做表情的方式。

使用者的描述：{description}

style 的四個數字：
- smile：笑的程度，0 是完全不會笑，1 是正常，最大 1。
- energy：表情的幅度，0.4 很冷淡，1 正常，1.4 很誇張。
- eyes：平常眼睛張開的程度，0.7 有點慵懶，1 正常，1.1 很有精神。
- mouth：平常嘴角的位置，-0.6 往下，0 平的，0.4 微微上揚。
replace：這個角色不會做的表情，改成做哪一種。只能從這些裡面選：{faces}。會做的就不要列。
summary：用一句話告訴使用者你怎麼調的，三十字以內，繁體中文。"""

TEXT = {"type": "string"}


def _object(**properties) -> dict:
    """每一個欄位都要有，也不能多：API 只收這樣寫的格式。"""
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def build(name: str = "", appearance: str = "", adjust: str = "", background: str = "", details: str = "", wish: str = "") -> str:
    files = [REFERENCE.format(name=style.reference_name(name))]
    if path := style.document():
        files.append(STYLE.format(name=path.name))
        if count := len(style.pictures()):
            files.append(SHOWN.format(names="」「".join(style.picture_name(index) for index in range(1, count + 1))))
    else:
        files.append(SAME_STYLE)
    more = "".join(f"{label}：{text}\n" for label, text in (("角色的其他資料", details), ("這次要改的地方，跟參考圖不同時照這裡", wish)) if text)
    return TEMPLATE.format(files="\n".join(files), appearance=appearance or "以角色參考圖為準。", more=more,
                           adjust=adjust or DEFAULT_ADJUST, background=background or DEFAULT_BACKGROUND)


def describe(reference: Path, name: str, details: str, wish: str) -> dict:
    extra = "".join(f"\n{label}：{text}" for label, text in (("使用者給的名字", name), ("使用者給的角色資料", details), ("使用者另外的要求", wish)) if text)
    return ask(DESCRIBE.format(extra=extra), [reference], _object(appearance=TEXT, adjust=TEXT, background=TEXT, name=TEXT))


def check(image: Path) -> dict:
    return ask(CHECK, [image], _object(mouth_open={"type": "boolean"}, problems={"type": "array", "items": TEXT}, fix=TEXT))


def tune(description: str, faces: list[str]) -> dict:
    number = {"type": "number"}
    return ask(TUNE.format(description=description, faces="、".join(faces)), [], _object(
        style=_object(smile=number, energy=number, eyes=number, mouth=number),
        replace={"type": "array", "items": _object(face=TEXT, use=TEXT)},
        summary=TEXT,
    ))
