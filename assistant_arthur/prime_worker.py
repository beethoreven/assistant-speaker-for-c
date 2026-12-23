"""執行本機聲音的模型（prime_tts.py 開的子程序，不 import 這個專案的其他模組）。參數：模型檔、套件放在哪裡（沒有另外放就不管它）。

stdin 每行一個 JSON：{"phones", "tones", "langs", "speaker", "length"}；
stdout 回一行 JSON：{"bytes": n}，後面接 n 個位元組的 16-bit 單聲道 PCM，或 {"error": 原因}。stdin 關掉就結束。
"""

import json
import sys

sys.path.insert(0, sys.argv[2])

import numpy as np
import onnxruntime as ort


def spaced(ids):  # 模型要求每個音素前後都夾一個空白
    return np.array([[0] + [v for i in ids for v in (i, 0)]], np.int64)


def trim(wave, rate=16000, level=0.01):
    """去掉頭尾的靜音，停頓由呼叫端決定。"""
    loud = np.flatnonzero(np.abs(wave) > level)
    if not len(loud):
        return wave[:0]
    keep = rate // 50
    return wave[max(0, loud[0] - keep):loud[-1] + keep]


def main(model):
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    session = ort.InferenceSession(model, options, providers=["CPUExecutionProvider"])
    out = sys.stdout.buffer
    for line in sys.stdin:
        try:
            job = json.loads(line)
            wave = session.run(None, {
                "x": spaced(job["phones"]), "tone": spaced(job["tones"]), "lang": spaced(job["langs"]),
                "x_lengths": np.array([2 * len(job["phones"]) + 1], np.int64),
                "sid": np.array([job["speaker"]], np.int64),
                "noise_scale": np.array([0.667], np.float32),
                "length_scale": np.array([job["length"]], np.float32),
            })[0].reshape(-1)
            pcm = (np.clip(trim(wave), -1, 1) * 32767).astype("<i2").tobytes()
            out.write(json.dumps({"bytes": len(pcm)}).encode() + b"\n" + pcm)
        except Exception as error:
            out.write(json.dumps({"error": f"{type(error).__name__}: {error}"}).encode() + b"\n")
        out.flush()


if __name__ == "__main__":
    main(sys.argv[1])
