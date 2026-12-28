import json

import pytest

from assistant_speaker_for_c.langcheck import _char_kind, analyze, verdict

TRADITIONAL_TECH = """這次改了 `hook-scripts/stop_hook.py`，Stop hook 會讀 last_assistant_message。
語言檢查只看說明文字，程式碼和網址 https://code.claude.com/docs/en/hooks 不算。
台灣的使用者看得懂，了解之後再決定要不要開啟 Remote Control 和 MCP server。

```python
print("this whole block is English and should be ignored by the checker")
```

Sources:
- [Claude Code hooks reference documentation page](https://code.claude.com/docs/en/hooks)
- [Another English source title with many words](https://example.com)
"""

ENGLISH = (
    "I found the Stop hook documentation. The hook receives last_assistant_message "
    "and stop_hook_active, and it can block stopping by printing a JSON object with "
    "decision set to block. Multiple hooks run in parallel and the default timeout "
    "is six hundred seconds."
)

SIMPLIFIED = "这个问题我们已经处理好了，接下来会把软件的设定写进专案里面，然后再测试一次语音输出的效果。"


def test_traditional_with_tech_terms_passes():
    assert verdict(TRADITIONAL_TECH, "幫我看一下") is None


def test_single_english_words_do_not_count():
    assert verdict("好，我用 Claude Code 的 Stop hook 做，OK。", "") is None


def test_english_reply_is_blocked():
    reason = verdict(ENGLISH, "幫我查 hook 的規格")
    assert reason and "英文" in reason


def test_english_allowed_when_user_asks():
    assert verdict(ENGLISH, "請用英文寫這段說明") is None
    assert verdict(ENGLISH, "Please summarize the Stop hook docs for me in a few lines.") is None


def test_simplified_reply_is_blocked():
    reason = verdict(SIMPLIFIED, "")
    assert reason and "簡體" in reason


def test_simplified_allowed_when_user_asks_or_project_opts_out():
    assert verdict(SIMPLIFIED, "請給我簡體版") is None
    assert verdict(SIMPLIFIED, "", mode="no-simplified") is None
    assert verdict(ENGLISH, "", mode="no-simplified") is not None
    assert verdict(ENGLISH, "", mode="off") is None


def test_taiwan_specific_characters_are_not_simplified():
    stats = analyze("台灣、了解、干擾、皇后、裡面、只有、乾淨" * 3)
    assert stats.simplified_chars == 0


def test_short_reply_is_not_checked():
    assert verdict("Done. Pushed to main.", "") is None


def test_merely_mentioning_english_does_not_exempt():
    assert verdict(ENGLISH, "回應突然變英文的問題要怎麼處理") is not None


@pytest.mark.parametrize("prompt", [
    "幫我寫一封英文信給客戶", "寫一封英文的道歉信", "幫我潤飾這封英文信", "寫一篇 200 字的英文自我介紹", "英文履歷要怎麼改", "這份英文稿順一下",
])
def test_asking_for_an_english_letter_exempts(prompt):
    assert verdict(ENGLISH, prompt) is None


@pytest.mark.parametrize("prompt", ["你每次回一句話都變英文", "剛剛那段說明的英文太多了", "這一段為什麼是英文", "我的英文信箱收不到信"])
def test_talking_about_english_does_not_exempt(prompt):
    assert verdict(ENGLISH, prompt) is not None


@pytest.mark.parametrize("text", [
    "雇主要替雇用的員工投保勞保，雇主沒有投保，員工可以申訴。雇主解雇員工要先預告，被解雇的人可以領資遣費；臨時雇用的也一樣。",
    "群組 A 只有群主能發言。你在群組按右上角，再按「退出群組」，群組就不見了。之後想回群組，請群主重新加你進群。",
    "新手先去室內岩館，岩館有教練。攀岩鞋可以租，岩粉要自己帶。第一次攀岩先爬簡單的岩壁，熟了再去戶外攀岩。",
    "平台收 5% 佣金，佣金每月結算。你的佣金報表在後台，佣金有誤可以申請重算，佣金發票由平台開立。",
    "主臥放雙人床，床邊留 60 公分。小孩房先放單人床，床下可以收納，床墊另外買，床頭靠牆，沙發床放書房。",
    "尖峰時段是中午和晚上，尖峰流量約是離峰的三倍。離峰先跑備份，尖峰前暖機，尖峰過後再縮回來。",
    "客家庄的老庄頭每年都辦庄廟的祭典，庄民會做粄。這個庄和隔壁庄輪流主辦，今年輪到下庄。",
    "我們家老么最黏人，老么放學先到于老師家寫功課，茶几上都是他的書。老么說茶几太矮，于老師就換了一張茶几。",
    "胜肽保養品很多：三胜肽、五胜肽、六胜肽、銅胜肽都有人用，胜肽濃度越高越貴。",
    "番茄炖牛肉：先炒香洋蔥，加入牛肉炖兩小時，炖到軟爛。炖的時候火要小，炖好再調味。",
    "LINE 群組「学习群」改名成功，台北群和台中群不用改。",  # 引用一兩個簡體的名稱
    "「软件」台灣叫軟體，「网络」叫網路，平台後台都一樣。",
    "群主把「学习群」改名成功，台中群不用改。",
])
def test_ordinary_taiwanese_text_is_not_simplified(text):
    assert verdict(text) is None


@pytest.mark.parametrize("text", [
    "我把登录页面的问题修好了。原因是会话过期以后，程序还在读取旧的数据，所以页面一直是空白的。现在会先检查登录状态，过期就直接跳转到登录页。",
    "公司雇佣员工的时候要签劳动合同，雇主没有签合同，员工可以申请仲裁，双倍工资从第二个月开始算。",
    "卧室放一张双人床，床头柜放两边，窗帘选浅色的。客厅的茶几离沙发四十厘米，墙上挂一幅画。",
    "已经改好了，测试全部通过，请您重新启动服务看看效果。",
    "由于游戏还没更新，先用旧版。",
    "几个人愿意去就订几张票。",
    "建筑群的历史很丰富，值得花半天时间慢慢逛。",
    "关于这件事，我不愿意再说什么了。",
    "佣金按月结算，下个月五号到账。",
])
def test_simplified_text_is_still_caught(text):
    """短的回覆裡，台灣也在用的字（几、于、群、愿）佔了一大半，照樣要抓得到。"""
    assert "簡體" in (verdict(text) or "")


def test_every_common_taiwanese_character_has_been_judged():
    """Big5 常用字（第一級，A440–C67E）裡，會被 OpenCC 當成簡體的只剩台灣真的不用的這幾個。升級 OpenCC 多出來的要逐字判斷。"""
    common = (bytes([high, low]) for high in range(0xA4, 0xC7) for low in (*range(0x40, 0x7F), *range(0xA1, 0xFF)))
    left = {char for code in common if code <= b"\xc6\x7e" and _char_kind(char := code.decode("big5")) == 1}
    assert left == set("儿扑并虫听杠挂荐腌")


def test_a_reply_that_is_json_is_left_alone():
    assert verdict(json.dumps({"summary": ENGLISH}, indent=2)) is None
    assert verdict("結果：" + json.dumps({"summary": ENGLISH})) is not None
