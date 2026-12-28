"""在這台電腦上執行的聲音（PrimeTTS v2.1，Apache-2.0）：免費、不用連網、可以商用，三個聲音共用一組檔案。

使用者加入第一個聲音時才下載（install），刪掉最後一個時整個資料夾刪掉（uninstall）。
檔案全部在狀態資料夾的 prime-tts/：模型、兩本字典、執行模型的套件。
Mac 能用的套件支援不到主程式的 Python 版本，所以另外有一份 venv；Windows 直接用主程式的 Python。
"""

from __future__ import annotations

import atexit
import hashlib
import io
import json
import shutil
import subprocess
import threading
import urllib.request
import wave
from pathlib import Path

from assistant_speaker_for_c import azure_tts, state
from assistant_speaker_for_c.prime_text import Phonemizer, sentences

NAME = "這台電腦上的聲音"
SIZE = "約 160 MB"
MISSING = f"這個聲音要先按「加入」下載檔案（{SIZE}）才能念。已經在選單上的話，是檔案不完整：請刪除再加入。"
SPEAKERS = {"prime:xinran": 0, "prime:anchen": 1, "prime:bowen": 2}
SAMPLE_RATE = 16000
TIMEOUT_SECONDS = 60

_HF = "https://huggingface.co/{}/resolve/{}/{}"
_PRIME = ("Luigi/PrimeTTS", "7c47a46121d7006b2fc3cf7c49349fe5a86a9c5d")
_DICT = ("PrismLive/PrismVoice-TW", "f2ce751a6bd50794c7df4c29d3a49cec4b781b9c")
# 檔名：（網址，SHA-256）。網址釘住版本，內容不符就不用
FILES = {
    "primetts_v21_3voice.onnx": (_HF.format(*_PRIME, "v21_mbistft_16k/primetts_v21_3voice.onnx"),
                                 "0cf64ad010a9b92201222533900ece31562a0181e7a8e435e5de83b3d72b4bdf"),
    "lexicon.json": (_HF.format(*_DICT, "lexicon.json"), "0b70bde59e385b0387d733fdc095424962171eb6c24ec3197f038a3eda077a6d"),
    "cmudict.dict": (_HF.format(*_DICT, "cmudict.dict"), "81917843c7f44ce2b094ac63873c2c7a4cf802040792c455ba3ca406891c3d22"),
    "LICENSE-McBopomofo.txt": (_HF.format(*_DICT, "LICENSE-McBopomofo.txt"), "72ed32193b0c629def66df63791b2fb125946b593a3251380e6b949488f47b72"),
    "LICENSE-cmudict.txt": (_HF.format(*_DICT, "LICENSE-cmudict.txt"), "bd4ce8e44170a5f9f481310ca85c51de3c4f851a65e679b40e603b143bd3542a"),
}

split_chunks = azure_tts.split_chunks


def file_suffix() -> str:
    return ".wav"


# ---- 下載與刪除 ----

def folder() -> Path:
    return state.state_dir() / "prime-tts"


def _python() -> Path:
    return state.venv_python() if state.IS_WINDOWS else folder() / "venv/bin/python"


def load_config() -> dict | None:
    """檔案齊全才能用。ready 是下載全部完成後才寫的記號。"""
    ready = (folder() / "ready").exists() and _python().exists() and all((folder() / name).exists() for name in FILES)
    return {"folder": str(folder())} if ready else None


def _download(url: str, digest: str, target: Path) -> None:
    part = target.with_suffix(target.suffix + ".part")
    sha = hashlib.sha256()
    with urllib.request.urlopen(url, timeout=30) as response, open(part, "wb") as out:
        while block := response.read(1 << 20):
            out.write(block)
            sha.update(block)
    if sha.hexdigest() != digest:
        raise RuntimeError(f"{target.name} 下載的內容跟預期的不一樣")
    state.move(part, target, wait=30)  # 防毒剛好在掃描時改不了名


def _uv(*args: str) -> None:
    # 安裝檔裡附了一份 uv，跟 Python 放在一起；從 repo 執行時用系統裝的
    program = shutil.which("uv") or str(state.venv_python().with_name("uv.exe" if state.IS_WINDOWS else "uv"))
    result = state.run_limited([program, *args], timeout=300)
    if result.returncode:
        raise RuntimeError(f"uv {args[0]} 失敗：{result.stderr.strip()[-300:]}")


def install() -> None:
    """下載並安裝；已經裝好就不做事。失敗時清掉下載到一半的檔案，再拋出例外。"""
    with state.FileLock("prime-tts.lock", wait=600):
        if load_config():
            return
        shutil.rmtree(folder(), ignore_errors=True)
        folder().mkdir(parents=True)
        try:
            for name, (url, digest) in FILES.items():
                _download(url, digest, folder() / name)
            # 不留快取、不裝推論用不到的相依套件：刪掉資料夾就要刪乾淨
            if state.IS_WINDOWS:
                where = ["--target", str(folder() / "packages")]
            else:
                _uv("venv", "--quiet", "--no-cache", "--python", "3.13", str(folder() / "venv"))
                where = []
            _uv("pip", "install", "--quiet", "--no-cache", "--no-deps", "--require-hashes", "--only-binary", ":all:", "--python", str(_python()), *where,
                "-r", str(Path(__file__).with_name("prime_requirements.txt")))
            (folder() / "ready").write_text("", encoding="utf-8")
        except BaseException:
            shutil.rmtree(folder(), ignore_errors=True)
            raise


def uninstall() -> None:
    with state.FileLock("prime-tts.lock", wait=5):
        (folder() / "ready").unlink(missing_ok=True)  # 正在念的時候 Windows 刪不掉用到的檔案；沒有記號，下次加入會先清乾淨
        state.remove_tree(folder())


# ---- 產生聲音 ----

class _Model:
    """開著的模型子程序：同一次朗讀的每一段共用，不用每段重新載入。"""

    def __init__(self, base: Path):
        self.text = Phonemizer(base)
        worker = Path(__file__).with_name("prime_worker.py")
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if state.IS_WINDOWS else {}
        self.proc = subprocess.Popen([str(_python()), "-I", str(worker), str(base / "primetts_v21_3voice.onnx"), str(base / "packages")],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **flags)

    def run(self, ids: tuple, speaker: int, length: float) -> bytes:
        phones, tones, langs = ids
        job = {"phones": phones, "tones": tones, "langs": langs, "speaker": speaker, "length": length}
        watchdog = threading.Timer(TIMEOUT_SECONDS, self.proc.kill)  # 模型卡住時不能讓朗讀一直等
        watchdog.start()
        try:
            try:
                self.proc.stdin.write(json.dumps(job).encode() + b"\n")
                self.proc.stdin.flush()
                line = self.proc.stdout.readline()
            except OSError:  # 寫給已經結束的程式：Mac 是 BrokenPipeError，Windows 是 Errno 22
                line = b""
            if not line:
                self.proc.kill()
                self.proc.wait()  # 等它真的結束：不等的話，下一段會以為它還在，又寫給它
                raise RuntimeError("模型程式結束了")
            head = json.loads(line)
            if "error" in head:
                raise RuntimeError(head["error"])
            return self.proc.stdout.read(head["bytes"])
        finally:
            watchdog.cancel()


_model: _Model | None = None


def _close() -> None:
    if _model:
        _model.proc.kill()


def _length(rate: str) -> float:
    """語速百分比換成長度倍數：+10% 是 1/1.1。"""
    return 1 / (1 + int(rate.rstrip("%")) / 100)


def synthesize(text: str, config: dict, voice: str, rate: str = "+0%", pause_ms: int | None = None) -> bytes:
    """把一段文字變成 WAV。句子之間插入指定的停頓，頭尾不留空白。"""
    global _model
    if _model is None or _model.proc.poll() is not None:
        _model = _Model(Path(config["folder"]))
        atexit.register(_close)
    parts = [_model.run(ids, SPEAKERS[voice], _length(rate)) for s in sentences(text) if (ids := _model.text.ids(s))[0]]
    gap = bytes(2 * (SAMPLE_RATE * (300 if pause_ms is None else int(pause_ms)) // 1000))
    pcm = gap.join(parts) or gap  # 整段都沒有念得出來的字：給一小段靜音，不要讓整則朗讀失敗
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(pcm)
    return out.getvalue()
