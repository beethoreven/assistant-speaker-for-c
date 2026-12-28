"""用 Claude API 問：使用者自己在 Console 建立的 key，扣那個 Console 組織的額度（連結了 Max 方案的組織每月有附）。"""

from __future__ import annotations

import json
import re

from assistant_speaker_for_c import state
from assistant_speaker_for_c.modeling import secret
from assistant_speaker_for_c.modeling.ask import AskError

# 用同樣的圖比過：Haiku 5.5 漏看背景雜亂和身體側轉，Sonnet 5.6 把沒問題的圖說成有問題，Opus 5.6 都對。
# 一個角色只問兩三次，差價可以不管。
MODEL = "claude-opus-5-6"
EFFORT = "medium"
TIMEOUT = 40  # 加上重試一次，要在畫面等待的 90 秒以內

FILE, KEY = "anthropic", "ANTHROPIC_API_KEY"


def has_key() -> bool:
    return bool(secret.read(FILE, KEY))


def set_key(key: str) -> None:
    """先真的問一句，確定能用、也有額度才存；空的就是刪掉。"""
    key = "".join(key.split())  # 複製時常夾到空白或換行
    if key:
        # 官方沒有公布 key 的開頭是什麼，只擋明顯貼錯的；能不能用由服務回答
        if not re.fullmatch(r"[\x21-\x7e]{20,}", key):
            raise ValueError(f"貼進來的內容不像 API key（{len(key)} 個字）。建立時只會顯示一次完整的 key，請按那個畫面的複製鈕再貼。")
        _send(key, [{"type": "text", "text": "回答「好」就可以了。"}], max_tokens=16, output_config={"effort": "low"})
    secret.save(FILE, KEY, key)


def ask(content: list[dict], answer: dict) -> dict:
    key = secret.read(FILE, KEY)
    if not key:
        raise AskError("還沒設定 Claude 的 API key，請到「建模」頁貼上。")
    reply = _send(key, content, max_tokens=16000, output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": answer}})
    if reply.stop_reason != "end_turn":  # 拒絕回答、格式不對、太長：內容不完整，不能用
        raise AskError(f"Claude 沒有給完整的答案（{reply.stop_reason}）。")
    try:
        return json.loads(next(block.text for block in reversed(reply.content) if block.type == "text"))
    except (StopIteration, ValueError) as error:
        raise AskError("Claude 的答案讀不出來。") from error


def _send(key: str, content: list[dict], **settings):
    import anthropic  # 用到才載入：儀表板服務一直開著，平常不需要它

    client = anthropic.Anthropic(api_key=key, timeout=TIMEOUT, max_retries=1)
    try:
        return client.messages.create(model=MODEL, messages=[{"role": "user", "content": content}], **settings)
    except anthropic.AuthenticationError as error:
        raise AskError("Claude 不認得這把 API key，可能貼漏了、過期了，或已經在 Console 刪掉。") from error
    except anthropic.RateLimitError as error:
        raise AskError("Claude 現在太忙，或這個月的額度用到上限了，晚一點再試。") from error
    except anthropic.APIStatusError as error:
        if "credit balance" in str(error):
            raise AskError("這把 key 的 Console 組織沒有額度，請確認每月附的額度是領到同一個組織。") from error
        if "not scoped to a workspace" in str(error):
            raise AskError("這把 key 的範圍是整個組織，請重新建立一把，範圍（Scope）選一個工作區，例如 Default。") from error
        state.log_error("ask-api", error)
        reason = error.body.get("error", {}).get("message") if isinstance(error.body, dict) else ""
        raise AskError(f"Claude 的服務回應 {error.status_code}：{str(reason or '沒有說明原因')[:200]}") from error
    except anthropic.APIConnectionError as error:
        raise AskError("連不上 Claude，請確認網路，或晚一點再試。") from error
    finally:
        client.close()
