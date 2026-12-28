"""可以選的聲音、共用設定，以及每個人物記住的聲音。"""

import json
from pathlib import Path

import pytest

from assistant_speaker_for_c import azure_tts, prime_tts, speakctl, speech, state, voices

YU, CHEN, ZHE = voices.VOICES[:3]


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("ASSISTANT_SPEAKER_FOR_C_AZURE_VOICE", raising=False)
    monkeypatch.delenv("ASSISTANT_SPEAKER_FOR_C_TTS", raising=False)


@pytest.fixture
def played(monkeypatch):
    """假的微軟服務和播放：記下產生時用的聲音代號，以及內建聲音念了什麼。"""
    log = {"voices": [], "said": []}
    monkeypatch.setattr(azure_tts, "load_config", lambda: {"AZURE_SPEECH_KEY": "k", "AZURE_SPEECH_REGION": "r"})
    monkeypatch.setattr(azure_tts, "synthesize", lambda text, config, voice, rate, pause: log["voices"].append(voice) or b"audio")
    monkeypatch.setattr(speech, "_play_file", lambda path, face=None, text="": 0)
    monkeypatch.setattr(speech, "_say", lambda text: log["said"].append(text) or 0)
    return log


def read_aloud(preview=""):
    path = state.state_dir() / "speak-test.txt"
    path.write_text("要念的內容。", encoding="utf-8")
    speech._worker(str(path), "s1", preview)


def test_reading_uses_the_chosen_voice(played, monkeypatch):
    monkeypatch.setattr(speech.signal, "signal", lambda *a: None)
    read_aloud()
    voices.set_voice(ZHE)
    read_aloud()
    read_aloud(preview=CHEN.id)
    monkeypatch.setenv("ASSISTANT_SPEAKER_FOR_C_AZURE_VOICE", "zh-CN-YunyiMultilingualNeural")
    read_aloud()
    assert played["voices"] == [YU.id, ZHE.id, CHEN.id, "zh-CN-YunyiMultilingualNeural"]
    assert voices.saved() == ZHE  # 試聽和環境變數都不會改掉選好的聲音


def test_failed_preview_is_not_replaced_by_the_builtin_voice(played, monkeypatch):
    monkeypatch.setattr(speech.signal, "signal", lambda *a: None)

    def broken(*args):
        raise OSError("network down")

    monkeypatch.setattr(azure_tts, "synthesize", broken)
    read_aloud(preview=ZHE.id)
    assert not played["said"]
    read_aloud()
    assert played["said"] == ["要念的內容。"]


def test_each_character_remembers_its_last_voice():
    voices.set_voice(ZHE)
    assert voices.select_character("tiger") == ZHE  # 沒有紀錄的人物維持目前的聲音
    voices.set_voice(CHEN)
    assert voices.select_character("snake") == CHEN
    voices.set_voice(YU)
    assert voices.select_character("tiger") == CHEN and voices.current() == CHEN
    assert voices.select_character("snake") == YU
    voices.select_character("")  # 不用人物時換聲音，不會動到人物的紀錄
    voices.set_voice(ZHE)
    assert voices.select_character("snake") == YU


def test_settings_being_replaced_are_not_taken_as_empty(monkeypatch):
    """Windows 上剛好在換檔的那一瞬間讀不到：等一下就好；一直讀不到也不能當成空的再寫回去。"""
    voices.remove(YU)
    voices.set_voice(ZHE)
    before = {name: (state.state_dir() / name).read_text(encoding="utf-8") for name in ("voices.json", "voice.json")}
    real, busy = Path.read_text, {}

    def read(path, *args, **kwargs):
        if busy.get(path.name, 0) > 0:
            busy[path.name] -= 1
            raise PermissionError(13, "being replaced")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    busy.update({"voices.json": 1, "voice.json": 1})
    assert voices.current() == ZHE and YU not in voices.menu() and not any(busy.values())
    for name, change in (("voices.json", lambda: voices.remove(CHEN)), ("voice.json", lambda: voices.set_voice(CHEN))):
        busy[name] = 10_000
        with pytest.raises(PermissionError):
            change()
        busy.clear()
    assert {name: (state.state_dir() / name).read_text(encoding="utf-8") for name in before} == before


def test_broken_or_unknown_settings_fall_back_to_default():
    path = state.state_dir() / "voice.json"
    for text in ("{壞掉", "[]", json.dumps({"current": "removed-voice", "by_character": 3})):
        path.write_text(text, encoding="utf-8")
        assert voices.current() == voices.VOICES[0]
    voices.set_voice(ZHE)
    assert voices.current() == ZHE


def test_every_voice_has_its_own_id_and_name():
    assert len({v.id for v in voices.VOICES}) == len({v.name.lower() for v in voices.VOICES}) == len(voices.VOICES)
    assert all(v.group and v.note and v.source in voices.SOURCES for v in voices.VOICES)
    assert voices.find("ava").id == "en-US-AvaMultilingualNeural"


def test_speakctl_lists_and_switches(capsys, monkeypatch):
    assert speakctl.main(["voice"]) == 0
    assert "→ 曉雨" in capsys.readouterr().out
    assert speakctl.main(["voice", "雲哲"]) == 0 and voices.saved() == ZHE
    assert speakctl.main(["voice", "志玲"]) == 1 and voices.saved() == ZHE
    capsys.readouterr()
    monkeypatch.setenv("ASSISTANT_SPEAKER_FOR_C_AZURE_VOICE", CHEN.id)
    speakctl.main(["voice", "曉雨"])
    assert "會用 曉臻" in capsys.readouterr().out


@pytest.fixture
def no_local(monkeypatch):
    monkeypatch.setattr(voices, "LOCAL", ())


def rows(*voices_):
    return [{"id": v, "name": v, "gender": "女聲", "taiwanese": True} for v in voices_]


def test_deleted_voice_is_gone_everywhere_and_can_come_back(monkeypatch):
    dialects = voices.find("曉曉方言版")
    voices.select_character("tiger")
    voices.set_voice(dialects)
    voices.select_character("")
    assert voices.remove(dialects) == YU
    assert dialects.id not in "".join(p.read_text(encoding="utf-8") for p in state.state_dir().glob("*.json"))
    assert voices.find("曉曉方言版") is None and len(voices.menu()) == len(voices.VOICES) - 1

    monkeypatch.setattr(voices, "VOICES", (*voices.VOICES, voices.Voice("en-US-NewNeural", "New", "女聲", "azure", "台灣聲音")))
    assert voices.find("New") is None  # 目錄變長，不會把東西塞回使用者的選單
    monkeypatch.setattr(voices, "_available", lambda: rows(dialects.id))
    assert dialects in voices.offered()[0]
    voices.add(dialects)
    assert [v.id for v in voices.menu()] == [v.id for v in voices.VOICES[:-1]]  # 回到原本的位置


def test_local_voice_downloads_when_added_and_cleans_up_when_removed(played, monkeypatch, tmp_path):
    monkeypatch.setattr(voices, "_available", lambda: rows(*(v.id for v in voices.VOICES)))
    base = prime_tts.folder()

    def install():
        (base / "venv/bin").mkdir(parents=True)
        (base / "model").write_text("x", encoding="utf-8")

    monkeypatch.setattr(prime_tts, "load_config", lambda: {"folder": str(base)} if base.exists() else None)
    monkeypatch.setattr(prime_tts, "install", install)
    ran, an, _ = voices.offered()[0]
    assert ran.name == "欣然" and voices.download_size(ran) and voices.find("欣然") is None
    voices.add(ran)
    assert not voices.download_size(an)  # 三個共用一組檔案
    voices.add(an)
    voices.set_voice(an)
    voices.remove(ran)
    assert base.exists()
    assert voices.remove(an) == YU and not base.exists()

    def broken():
        raise RuntimeError("network down")

    monkeypatch.setattr(prime_tts, "install", broken)
    with pytest.raises(RuntimeError):
        voices.add(ran)
    assert voices.find("欣然") is None


def test_deleting_the_first_voice_and_the_last_one():
    for voice in voices.VOICES[:-1]:
        voices.remove(voice)
    last = voices.VOICES[-1]
    assert voices.current() == last  # 不會退回已經刪掉的曉雨
    with pytest.raises(ValueError):
        voices.remove(last)
    assert voices.menu() == [last]


def test_offered_voices_come_from_the_region(monkeypatch, no_local):
    voices.remove(ZHE)
    voices.remove(CHEN)
    monkeypatch.setattr(voices, "_available", lambda: rows(YU.id, ZHE.id, "zh-TW-BrandNewNeural", "x' y='Neural"))
    choices, note = voices.offered()
    assert [v.id for v in choices] == [ZHE.id, "zh-TW-BrandNewNeural"]  # 曉臻這個區域沒有；怪代號不收
    assert "曉曉" in note and "曉雨" not in note
    voices.add(choices[1])
    assert voices.find("zh-TW-BrandNewNeural") == choices[1]

    def offline():
        raise OSError("network down")

    monkeypatch.setattr(voices, "_available", offline)
    choices, note = voices.offered()
    assert choices == [CHEN, ZHE] and "network down" in note


def test_failed_lookup_is_not_repeated_while_downloading(played, monkeypatch):
    asked = []

    def refused(config):
        asked.append(config)
        raise OSError("HTTP Error 401")

    def install():
        for _ in range(5):  # 下載時畫面一直重讀清單看進度
            assert "HTTP Error 401" in voices.offered()[1]
        raise RuntimeError("network down")

    monkeypatch.setattr(voices, "_checked", {"time": 0.0, "rows": [], "error": ""})
    monkeypatch.setattr(azure_tts, "list_voices", refused)
    monkeypatch.setattr(prime_tts, "install", install)
    voices.offered()
    with pytest.raises(RuntimeError):
        voices.add(voices.LOCAL[0])
    assert len(asked) == 1
    monkeypatch.setattr(azure_tts, "list_voices", lambda config: rows(YU.id))  # 沒有在下載時每次都重查，修好就看得到
    assert "401" not in voices.offered()[1]


def test_preview_of_a_voice_not_in_the_menu(played, monkeypatch):
    monkeypatch.setattr(speech.signal, "signal", lambda *a: None)
    voices.remove(ZHE)
    read_aloud(preview=ZHE.id)
    assert played["voices"] == [ZHE.id] and voices.find("雲哲") is None


def test_speakctl_adds_and_removes(capsys, monkeypatch):
    monkeypatch.setattr(voices, "_available", lambda: rows(*(v.id for v in voices.VOICES)))
    assert speakctl.main(["voice", "remove", "曉臻"]) == 0 and voices.find("曉臻") is None
    assert speakctl.main(["voice", "remove", "曉臻"]) == 1
    capsys.readouterr()
    assert speakctl.main(["voice", "add"]) == 0 and "曉臻" in capsys.readouterr().out
    assert speakctl.main(["voice", "add", "曉臻"]) == 0 and voices.find("曉臻") == CHEN
