"""請 Claude 看圖回答，回傳固定格式的資料。

用使用者自己的 API key（ask_api），扣 Console 的額度。
問不到（沒設定、額度用完、逾時）就丟 AskError，由呼叫端改用固定做法。
"""

from __future__ import annotations

import base64
import tempfile
from pathlib import Path

from assistant_speaker_for_c.modeling import pictures

LONGEST = 1024  # 圖片縮到這麼大再送：看得清楚，又省額度


class AskError(RuntimeError):
    pass


def picture(path: Path) -> dict:
    with tempfile.TemporaryDirectory() as folder:
        small = Path(folder) / "image.jpg"
        if not pictures.convert(path, small, "jpeg", LONGEST):
            raise AskError(f"讀不懂這張圖：{path.name}")
        data = base64.b64encode(small.read_bytes()).decode()
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}}


def ask(text: str, images: list[Path], answer: dict) -> dict:
    """answer 是回答的 JSON Schema，每一層物件都要有 additionalProperties: false。"""
    from assistant_speaker_for_c.modeling import ask_api as way

    return way.ask([picture(path) for path in images] + [{"type": "text", "text": text}], answer)
