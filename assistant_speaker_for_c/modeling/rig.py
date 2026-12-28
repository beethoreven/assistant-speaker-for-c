"""用 PSD2Live 把分層的圖自動綁定成角色檔（.p2lrt）。它是另外安裝的工具（GPL-3.0），只在做事的時候啟動。

固定用 4.0.0：角色檔的格式要跟桌面人物的引擎版本相配。這一版眉毛的幾個步驟會失敗（跟圖無關），
所以關掉失敗的步驟，自己補上眉毛的角度。
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import tarfile
import time
import urllib.request
import uuid
import zipfile
from collections.abc import Callable
from pathlib import Path

from assistant_speaker_for_c import state

VERSION = "4.0.0"
ARCHIVES = {
    ("Windows", "AMD64"): ("PSD2Live-4.0.0-windows-x64-headless.zip", "fcea707bcf7aedbfb7f368e58db21e53f82b96fc26dd82cae23be81c43886bab"),
    ("Darwin", "x86_64"): ("PSD2Live-4.0.0-macos-x86_64-headless.tar.gz", "fc187d165d72f84ababb05ffb3f59318e63ecc0f37b473c3df9bc41e6395f403"),
    ("Darwin", "arm64"): ("PSD2Live-4.0.0-macos-arm64-headless.tar.gz", "1135cf29203eb3a694f622a630c2142b9143a0024c237acb5031a74507444769"),
}
SOURCE = "https://github.com/tsunehimatoi/psd2live/releases/download/v4.0.0/"
WAITING = ("queued", "running", "pending")
# 眉毛轉幾度：-1 生氣（內側壓低）、+1 難過（內側抬高）。多數角色的眉毛本來就往內壓，往上抬的大一點
BROW_DEGREES = {-1: 13, 1: 27}
# 臉紅用自己的參數：工具內建的 ParamCheek 會把整張臉一起染色
BLUSH = "ParamBlush"
BLUSH_TARGET = "mesh:ArtMeshFaceDetail"


class RigError(RuntimeError):
    pass


def home() -> Path:
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "assistant-speaker-for-c" / "psd2live"


def program() -> list[str]:
    """執行它的指令，第一個是執行檔。"""
    folder = home() / VERSION / "PSD2Live-headless"
    if state.IS_WINDOWS:  # 它附的是 .bat，經過 cmd 時參數裡的 JSON 會壞掉，所以直接執行裡面的 Java
        return [str(folder / "runtime/bin/java.exe"), "-Djava.awt.headless=true", "--enable-native-access=ALL-UNNAMED",
                "-jar", str(folder / "app/psd2live-headless.jar")]
    return [str(folder / "bin/psd2live-headless")]


def installed() -> bool:
    return Path(program()[0]).is_file()


def _archive() -> tuple[str, str] | None:
    return ARCHIVES.get((platform.system(), platform.machine()))


def supported() -> bool:
    return _archive() is not None


def install(archive: Path | None = None) -> None:
    """下載（或用已經下載好的）並核對內容，再放到固定位置。"""
    if not supported():
        raise RigError("這台電腦沒有可用的綁定工具。")
    name, digest = _archive()
    state.private_folder(home())
    download = archive or home() / name
    if archive is None:
        with urllib.request.urlopen(SOURCE + name, timeout=60) as response, open(download, "wb") as fh:
            shutil.copyfileobj(response, fh)
    with open(download, "rb") as fh:
        if hashlib.file_digest(fh, "sha256").hexdigest() != digest:
            raise RigError("下載的綁定工具跟官方公布的不一樣，沒有安裝。")
    fresh = home() / f"{VERSION}.new"
    shutil.rmtree(fresh, ignore_errors=True)
    if name.endswith(".zip"):
        with zipfile.ZipFile(download) as files:
            files.extractall(fresh)
    else:
        with tarfile.open(download) as tar:
            tar.extractall(fresh, filter="data")
    shutil.rmtree(home() / VERSION, ignore_errors=True)
    state.move(fresh, home() / VERSION, wait=30)
    if archive is None:
        download.unlink()


def _environment() -> dict[str, str]:
    # 它的設定與暫存放在自己的資料夾，不寫進使用者的家目錄
    own = state.private_folder(home()) / "home"
    own.mkdir(exist_ok=True)
    return {**os.environ, "HOME": str(own), "JAVA_TOOL_OPTIONS": f'-Duser.home="{own}"'}  # 使用者名稱可能有空格


class _Tool:
    """開著的綁定工具。它是 MCP 服務，這裡直接送請求：它附的指令每個動作都要重開一次 Java。"""

    def __init__(self, log: Path):
        self.log, self.store = log, home() / "home" / f"store-{uuid.uuid4().hex}"
        with open(log, "w", encoding="utf-8") as fh:
            self.process = subprocess.Popen(
                [*program(), "mcp", "--port", "0", "--store", str(self.store), "--locale", "en", "--idle-timeout", "300"],
                stdout=fh, stderr=subprocess.STDOUT, env=_environment(), cwd=home(),
                **({"creationflags": subprocess.CREATE_NO_WINDOW} if state.IS_WINDOWS else {"start_new_session": True}),
            )

    def __enter__(self) -> _Tool:
        try:
            self._connect()
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_) -> None:
        try:
            if state.IS_WINDOWS:
                self.process.kill()  # 沒有「請它結束」的訊號。它下次啟動會自己清掉這次的登記
            else:
                os.killpg(self.process.pid, signal.SIGTERM)
            self.process.wait(8)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            self.process.kill()
        shutil.rmtree(self.store, ignore_errors=True)

    def _connect(self) -> None:
        deadline = time.monotonic() + 60
        while not (found := re.search(r"^endpoint \S+:(\d+)/mcp\s+token (\S+)$", self.log.read_text(encoding="utf-8", errors="replace"), re.M)):
            if self.process.poll() is not None or time.monotonic() > deadline:
                raise RigError("綁定工具沒有啟動。")
            time.sleep(.2)
        self.port, self.session = int(found[1]), {}
        self.headers = {"Authorization": f"Bearer {found[2]}", "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream", "Connection": "close"}
        self._send({"id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "assistant-speaker-for-c", "version": "1"}}})
        self._send({"method": "notifications/initialized"})

    def _send(self, message: dict) -> dict:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=120)
        try:
            connection.request("POST", "/mcp", json.dumps({"jsonrpc": "2.0", **message}), {**self.headers, **self.session})
            reply = connection.getresponse()
            if reply.chunked and not re.match(rb"[0-9a-fA-F]+[;\r]", reply.fp.peek(20)):  # 真的分段時，第一行是十六進位的長度
                reply.chunked = False  # 有些防毒軟體會檢查 MCP 的連線，把標頭改成分段傳送，內容卻沒有分段。直接讀到連線關掉
            text = reply.read().decode("utf-8", "replace")
        except (OSError, http.client.HTTPException) as error:
            raise RigError("綁定工具做到一半沒有回應。") from error
        finally:
            connection.close()
        if number := reply.getheader("mcp-session-id"):
            self.session = {"Mcp-Session-Id": number}
        return json.JSONDecoder().raw_decode(text[text.index("{"):])[0] if "{" in text else {}

    def ask(self, operation: str, /, **values) -> dict:
        """做一個動作，回傳 {"ok", "data", "error"}。"""
        reply = self._send({"id": 1, "method": "tools/call", "params": {
            "name": "workspace_call", "arguments": {"operation": operation, "request": values}}})
        result = reply.get("result") or {}
        if "structuredContent" in result:
            return result["structuredContent"]
        text = (reply.get("error") or {}).get("message") or "".join(part.get("text", "") for part in result.get("content", []))
        return {"ok": False, "error": {"message": text[-300:]}}

    def finish(self, reply: dict) -> dict:
        """有些動作只回一個工作代號，等它做完。"""
        data = reply.get("data") or {}
        job = data["job"] if isinstance(data.get("job"), dict) else data
        while job.get("id") and job.get("status") in WAITING:
            data = self.ask("job_wait", id=job["id"], timeout_ms=25000).get("data") or {}
            job = data["job"] if isinstance(data.get("job"), dict) else data
        return job

    def change(self, operation: str, /, **values) -> dict:
        overview = self.ask("workspace_overview")["data"]
        current = {"state": overview["state"], "request_id": uuid.uuid4().hex}
        if overview.get("project_id"):
            current["project_id"] = overview["project_id"]
        reply = self.ask(operation, **current, **values)
        job = self.finish(reply)
        if not reply.get("ok") or job.get("status") == "failed":
            error = reply.get("error") or job.get("error") or {}
            raise RigError(f"{operation}：{error.get('message', '沒有說明原因')}")
        return job


def build(psd: Path, folder: Path, say: Callable[[str], None] = lambda text: None, blush: bool = True) -> Path:
    """綁定一個角色，回傳做好的角色檔。大約一分鐘。blush：圖層裡有沒有紅暈那一層。"""
    if not installed():
        raise RigError("還沒安裝綁定工具。")
    with _Tool(folder / "rig.log") as tool:
        say("匯入圖層")
        overview = tool.ask("workspace_overview")["data"]
        job = tool.finish(tool.ask("project_import_psd", path=str(psd), modifiers="recommended", state=overview["state"], request_id=uuid.uuid4().hex))
        if job.get("status") != "completed":
            raise RigError(f"圖層匯入失敗：{(job.get('error') or {}).get('message', '沒有說明原因')}")
        say("調整表情的動作")
        _tidy(tool)
        if blush:
            _blush(tool)
        say("輸出角色檔")
        tool.change("project_export_target", target="p2lrt", output_directory=str(folder))
        made = sorted(folder.glob("*.p2lrt"), key=lambda path: path.stat().st_mtime)
        if not made:
            raise RigError("綁定工具沒有輸出角色檔。")
        return made[-1]


def _blush(tool: _Tool) -> None:
    """紅暈平常完全透明，參數到 1 才整個出現。"""
    tool.change("parameter_create", parameter_id=BLUSH, name="Blush", min=0, max=1, default=0)
    tool.change("keyform_apply", changes=[
        {"op": "set", "target": BLUSH_TARGET, "key": {BLUSH: value}, "channels": {"opacity": value}} for value in (0, 1)
    ])


def _tidy(tool: _Tool) -> None:
    items = tool.ask("workspace_inspect", scope="modifiers")["data"]["items"]
    failed = [item for item in items if item["status"] == "failed"]
    off = [item for item in items if item in failed or item["type"] == "body.bust"]  # 胸部的晃動，助教不需要
    if failed:
        off += [item for item in items if item["type"] in ("brow.see-through", "eye.see-through") and item not in off]  # 會出現兩層眉毛
    if any(item["type"].startswith("brow.") for item in failed):
        off += [item for item in items if item["type"] == "brow.lid-coupling" and item not in off]  # 依賴失敗的眉毛步驟
    for item in off:
        tool.change("modifier_enable", id=item["id"], enabled=False)
    if failed:
        for side, sign in (("L", 1), ("R", -1)):
            tool.change(
                "author_axis",
                parameter={"id": f"ParamBrow{side}Angle", "name": f"Brow {side} angle", "min": -1, "max": 1, "default": 0},
                shapes=[
                    {"target": f"mesh:ArtMeshEyebrow{side}", "value": value,
                     "operations": [{"type": "rotate", "degrees": sign * value * degrees, "pivot": [.5, .5]}]}
                    for value, degrees in BROW_DEGREES.items()
                ],
            )
