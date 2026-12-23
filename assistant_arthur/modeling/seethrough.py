"""把一張圖切成分層的 PSD：Hugging Face 上的 See-through（https://huggingface.co/spaces/24yearsold/see-through-demo）。

免費的，但有顯示卡時間的限制，從第一次用算起 24 小時恢復。切一次實際用掉約 65 秒，可是網站要求開始前先剩 180 秒，
所以沒登入大約一次、免費帳號（300 秒）大約兩次（2026-12-23 實測）。用完會告訴我們多久之後恢復。使用者自己在網頁上切的也算在同一個帳號裡。
圖會傳到那個網站處理。
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from assistant_arthur import state
from assistant_arthur.modeling import secret

HOST = "https://24yearsold-see-through-demo.hf.space"
PAGE = "https://huggingface.co/spaces/24yearsold/see-through-demo"
RESOLUTION = 768
SEED = 42
DEFAULT_WAIT = 24 * 3600


class Busy(RuntimeError):
    """今天的次數用完了；retry_at 之後可以再試。anonymous：網站把我們當成沒登入，用的不是使用者帳號的次數。"""

    def __init__(self, retry_at: float, anonymous: bool = False, left: str = "", needed: str = ""):
        whose = "沒登入的" if anonymous else "你的 Hugging Face 帳號"
        amount = f"還剩 {left} 秒，切一次要先有 {needed} 秒" if left and needed else "用完了"
        super().__init__(f"{whose}免費切圖時間{amount}")
        self.retry_at = retry_at
        self.anonymous = anonymous


def _token() -> str:
    return secret.read("huggingface", "HF_TOKEN")


def has_token() -> bool:
    return bool(_token())


def set_token(token: str) -> None:
    """空的就是刪掉。"""
    token = token.strip()
    if token and not re.fullmatch(r"hf_[A-Za-z0-9]{20,}", token):
        raise ValueError("這不像 Hugging Face 的 token，應該是 hf_ 開頭的一串英數字。")
    secret.save("huggingface", "HF_TOKEN", token)


def _open(path: str, body: bytes | None = None, kind: str = "", timeout: float = 60):
    headers = {"Content-Type": kind} if kind else {}
    if token := _token():
        # 官方套件用的欄位：Hugging Face 認得它，而且會在轉給切圖程式之前拿掉；一般的 Authorization 沒有這個保證
        headers["X-HF-Authorization"] = f"Bearer {token}"
    url = path if path.startswith("https://") else HOST + path
    if not url.startswith(HOST + "/"):
        raise RuntimeError("切圖的網站給了別的網址，不下載。")
    return urllib.request.urlopen(urllib.request.Request(url, data=body, headers=headers), timeout=timeout)


def cut(image: bytes, target: Path) -> None:
    """把 PNG 切成 PSD，存到 target。大約一兩分鐘。"""
    try:
        with _open("/gradio_api/upload", *_form(image)) as response:
            uploaded = json.load(response)[0]
        # 跟網頁走同一條路：公開的 /call 介面出錯時不說原因，分不出是次數用完還是壞了
        session = uuid.uuid4().hex
        request = {"data": [{"path": uploaded, "meta": {"_type": "gradio.FileData"}}, RESOLUTION, SEED, True],
                   "fn_index": _function(), "session_hash": session, "trigger_id": None}
        with _open("/gradio_api/queue/join", json.dumps(request).encode(), "application/json"):
            pass
        with _open(f"/gradio_api/queue/data?session_hash={session}", timeout=300) as response:
            url = _result(line.decode("utf-8", "replace") for line in response)
        with _open(url) as response:
            data = response.read()
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"切圖的網站回應 {error.code}，可能正在維護，晚一點再試。") from error
    except (urllib.error.URLError, TimeoutError) as error:
        raise RuntimeError("連不上切圖的網站，請確認網路，或晚一點再試。") from error
    if not data.startswith(b"8BPS"):
        raise RuntimeError("切圖的網站沒有給 PSD 檔。")
    target.write_bytes(data)


def _form(image: bytes) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    head = f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="image.png"\r\nContent-Type: image/png\r\n\r\n'
    return head.encode() + image + f"\r\n--{boundary}--\r\n".encode(), f"multipart/form-data; boundary={boundary}"


def _function() -> int:
    """切圖那個功能在網站上的編號，網站改版時可能會變。"""
    with _open("/config") as response:
        found = [item["id"] for item in json.load(response)["dependencies"] if item.get("api_name") == "inference"]
    if not found:
        raise RuntimeError("切圖的網站改版了，暫時不能用。可以先在網站上自己切，再把 PSD 拖進來。")
    return found[0]


def _result(lines) -> str:
    """讀進度串流，回傳做好的 PSD 網址。"""
    for line in lines:
        if not line.startswith("data:"):
            continue
        message = json.loads(line[5:])
        if message.get("msg") == "process_completed":
            output = message.get("output") or {}
            if output.get("error") or not message.get("success", True):
                raise _problem(str(output.get("error") or ""))
            return output["data"][0]["url"]
        if message.get("msg") == "unexpected_error":
            raise _problem(str(message.get("message") or ""))
    raise RuntimeError("切圖做到一半斷線了，再試一次。")


def _problem(text: str) -> Exception:
    if "quota" in text.lower():
        state.log_error("seethrough", RuntimeError(text[:400]))
        left = re.search(r"(\d+):(\d\d):(\d\d)", text)
        seconds = sum(int(part) * unit for part, unit in zip(left.groups(), (3600, 60, 1))) if left else DEFAULT_WAIT
        amount = re.search(r"\((\d+)s requested vs\. (\d+)s left\)", text)
        needed, remaining = amount.groups() if amount else ("", "")
        return Busy(time.time() + seconds + 60, "Authenticate with" in text, remaining, needed)
    return RuntimeError(f"切圖失敗：{text[:200] if text else '網站沒有說明原因，通常再試一次就好。'}")
