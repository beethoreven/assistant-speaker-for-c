"""本機聲音：文字處理、模型子程序的溝通、下載失敗時的清理。不下載、不執行真的模型。"""

import io
import json
import sys
import wave
from pathlib import Path

import pytest

from assistant_speaker_for_c import prime_text, prime_tts


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    base = prime_tts.folder()
    base.mkdir(parents=True)
    (base / "lexicon.json").write_text(json.dumps({
        "phrases": {"垃圾": ["ㄌㄜ4", "ㄙㄜ4"]}, "characters": {"垃": "ㄌㄚ1", "圾": "ㄐㄧ1", "是": "ㄕ4"}, "frequencies": {"垃圾": 50, "是": 90},
    }), encoding="utf-8")
    letters = "\n".join(f"{c}. AH0" for c in "abcdefghijklmnopqrstuvwxyz")
    (base / "cmudict.dict").write_text(f"git G IH1 T\nhub HH AH1 B\n{letters}\n", encoding="utf-8")
    return base


@pytest.mark.parametrize("text, spoken", [
    ("2026年 12 月 23 日", "二零二六年十二月二十三日"),
    ("12:05、9:00", "十二點零五分、九點"),
    ("98.5%，1,234 個，2 個", "百分之九十八點五，一千二百三十四個，兩個"),
    ("105、110、20000、100000003、007", "一百零五、一百一十、二萬、一億零三、零零七"),
    ("2026-12-24、2026/01/05 14:00", "二零二六年十二月二十四日、二零二六年一月五日 十四點"),
    ("第2次、第 2 個，2 次", "第二次、第二個，兩次"),
    ("16:9 的螢幕、9:16 的比例、9:16 開會", "十六比九的螢幕、九比十六的比例、九點十六分開會"),
    ("比例 9:16，影片比例：9:16，比例是 16:10。調整比例，9:16 開會", "比例九比十六，影片比例：九比十六，比例是十六比十。調整比例，九點十六分開會"),
    ("3/4 的人、12/24 的會議", "四分之三的人、十二/二十四的會議"),
])
def test_numbers_are_read_in_chinese(text, spoken):
    assert prime_text.normalize(text) == spoken


def test_sentences_are_never_too_long_and_nothing_is_lost():
    text = "第一句。" + "很長的一段沒有標點" * 20 + "，後面！\n最後一行"
    parts = prime_text.sentences(text)
    assert max(map(len, parts)) <= prime_text.MAX_HAN + 1 and "".join(parts) == text.replace("\n", "")


def test_taiwanese_reading_and_english(folder):
    phonemizer = prime_text.Phonemizer(folder)
    symbols = lambda text: [prime_text._SYMBOLS[i] for i in phonemizer.ids(text)[0]]
    assert symbols("垃圾") == ["ㄌ", "ㄜ", "ㄙ", "ㄜ"]  # 台灣讀音，不是 ㄌㄚ ㄐㄧ
    assert symbols("是") == ["ㄕ", "ㄭ"]
    assert symbols("GitHub") == ["G", "IH", "T", "SP", "HH", "AH", "B", "SP"]
    assert phonemizer.ids("。「」") == ([], [], [])


def test_synthesize_joins_sentences_with_the_chosen_pause(folder, monkeypatch):
    worker = folder / "fake.py"
    worker.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    job = json.loads(line)\n"
        "    if job['speaker'] == 2: sys.exit()\n"
        "    sys.stdout.buffer.write(b'{\"bytes\": 3200}\\n' + b'x' * 3200); sys.stdout.flush()\n", encoding="utf-8")
    popen = prime_tts.subprocess.Popen
    monkeypatch.setattr(prime_tts.subprocess, "Popen", lambda args, **kw: popen([sys.executable, str(worker)], **kw))
    monkeypatch.setattr(prime_tts, "_model", None)
    say = lambda text, voice="prime:xinran": wave.open(io.BytesIO(prime_tts.synthesize(text, {"folder": str(folder)}, voice, "+10%", 200)))
    assert say("垃圾。是。").getnframes() == 1600 * 2 + 3200  # 兩句各 0.1 秒，中間停 0.2 秒
    assert say("。。").getnframes() == 3200
    with pytest.raises(RuntimeError):  # 模型程式中途結束要說，不能一直等
        say("是", "prime:bowen")
    assert say("是").getnframes() == 1600  # 下一次會重新開
    prime_tts._close()


def test_failed_download_leaves_nothing(folder, monkeypatch):
    monkeypatch.setattr(prime_tts.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(b"wrong content"))
    with pytest.raises(RuntimeError, match="不一樣"):
        prime_tts.install()
    assert not folder.exists() and prime_tts.load_config() is None


def test_packages_are_installed_only_with_known_hashes(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(prime_tts, "_download", lambda url, digest, target: None)
    calls = []
    monkeypatch.setattr(prime_tts, "_uv", lambda *args: calls.append(args))
    prime_tts.install()
    assert "--require-hashes" in calls[-1]
    text = Path(calls[-1][calls[-1].index("-r") + 1]).read_text(encoding="utf-8")
    packages = [line for line in text.replace("\\\n", "").splitlines() if "==" in line]
    assert len(packages) == 3 and all("--hash=sha256:" in line for line in packages)
