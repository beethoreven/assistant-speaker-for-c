"""圖片轉檔、縮圖，還有把影像處理的步驟開成子程序。

轉檔在 Mac 用系統內建的 sips，HEIC 也讀得懂；Windows 沒有對應的工具，交給 build.py 的 Pillow。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from assistant_speaker_for_c import state

MISSING = 3  # build.py 的結束代碼：這張圖切不出一定要有的部分，訊息是缺了什麼
KINDS = "PNG、JPG 或 WebP" if state.IS_WINDOWS else "PNG、JPG、WebP 或 HEIC"


def convert(source: Path, target: Path, kind: str, longest: int = 0) -> bool:
    """存成 kind（jpeg 或 png），longest 是長邊最多幾點。讀不懂就回傳 False。"""
    if state.IS_WINDOWS:
        done = process("convert", source, target, kind, longest)
    else:
        size = ["-Z", str(longest)] if longest else []
        done = subprocess.run(["sips", *size, "-s", "format", kind, str(source), "--out", str(target)], capture_output=True, text=True)
    return done.returncode == 0 and target.exists()


def process(*arguments) -> subprocess.CompletedProcess:
    """跑 build.py 的一個步驟：做完就結束，用掉的記憶體一起還回去。"""
    return state.run_hidden([sys.executable, "-P", "-m", "assistant_speaker_for_c.modeling.build", *map(str, arguments)],
                            capture_output=True, text=True, cwd=state.REPO, timeout=600,
                            env={**os.environ, "PYTHONPATH": str(state.REPO), "PYTHONUTF8": "1"})
