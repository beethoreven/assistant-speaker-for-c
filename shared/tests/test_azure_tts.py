import io
import socket
import urllib.error
from http.client import IncompleteRead
from xml.etree import ElementTree

import pytest

from assistant_speaker_for_c import azure_tts, speech, state, voices


def test_split_chunks_keeps_all_text_and_starts_short():
    text = "第一句話。" * 10 + "第二部分的內容比較長，" * 30 + "結尾。"
    chunks = azure_tts.split_chunks(text)
    assert "".join(chunks) == text.replace("\n", "")
    assert len(chunks[0]) <= 80
    assert all(len(c) <= 220 for c in chunks)


def test_split_chunks_separates_list_items_without_punctuation():
    assert azure_tts.split_chunks("修好登入頁\n新增 build\ntest 全部通過\n1. 打開設定頁\n2. 按「更新」\n3. 回來") == [
        "修好登入頁。新增 build。test 全部通過。1. 打開設定頁。2. 按「更新」。3. 回來"]
    assert azure_tts.split_chunks("改好了：\n第一項，\n（略過。）\nAll done.\nIs it ok? Yes") == ["改好了：第一項，（略過。）All done. Is it ok? Yes"]


def test_config_text_with_bom_or_wrong_encoding():
    text = "AZURE_SPEECH_KEY=fakekey1234\nAZURE_SPEECH_REGION=japaneast\n"
    assert azure_tts._parse(("\ufeff" + text).encode()) == {"AZURE_SPEECH_KEY": "fakekey1234", "AZURE_SPEECH_REGION": "japaneast"}
    assert azure_tts._parse(text.encode("utf-16")) is None  # 不拋例外：解碼的例外會帶著檔案內容


@pytest.mark.parametrize("bad", ["\u200b", "\ufffd", "\x7f"])
def test_key_with_stray_characters_never_reaches_the_error_log(tmp_path, monkeypatch, bad):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(azure_tts.urllib.request, "urlopen", lambda *a, **k: pytest.fail("不能送出去"))
    config = {"AZURE_SPEECH_KEY": "fakekey1234" + bad, "AZURE_SPEECH_REGION": "japaneast"}
    for call in (lambda: azure_tts.synthesize("你好", config, "zh-TW-HsiaoYuNeural"), lambda: azure_tts.list_voices(config)):
        with pytest.raises(RuntimeError, match="重新貼一次") as caught:
            call()
        state.log_error("test", caught.value)
    assert "fake" not in (state.state_dir() / "error.log").read_text(encoding="utf-8")


def test_load_config_requires_both_fields(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    folder = tmp_path / "assistant-speaker-for-c"
    folder.mkdir()
    assert azure_tts.load_config() is None
    (folder / "azure.env").write_text("AZURE_SPEECH_KEY=abc\n", encoding="utf-8")
    assert azure_tts.load_config() is None
    (folder / "azure.env").write_text('# 註解\nAZURE_SPEECH_KEY="abc"\nAZURE_SPEECH_REGION=japaneast\n', encoding="utf-8")
    assert azure_tts.load_config() == {"AZURE_SPEECH_KEY": "abc", "AZURE_SPEECH_REGION": "japaneast"}


def test_failure_falls_back_to_builtin_voice_for_the_rest(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    calls = {"synth": 0, "said": None, "played": 0}

    def fake_synth(text, config, voice, rate, pause):
        calls["synth"] += 1
        if calls["synth"] == 2:
            raise OSError("network down")
        return b"mp3"

    def fake_run(cmd, **kwargs):
        calls["played"] += 1

        class R:
            returncode = 0

        return R()

    monkeypatch.setattr(azure_tts, "synthesize", fake_synth)
    monkeypatch.setattr(speech, "_play_file", lambda path, face=None, text="": fake_run([path]).returncode)
    monkeypatch.setattr(speech, "_say", lambda text: calls.__setitem__("said", text) or 0)

    text = "第一段。" * 30 + "第二段。" * 30
    assert speech._play_voice(text, voices.VOICES[0], {"AZURE_SPEECH_KEY": "k", "AZURE_SPEECH_REGION": "r"}) == 0
    assert calls["played"] == 1  # 第一段用選的聲音播了
    assert calls["said"] and calls["said"].endswith("第二段。")  # 剩下的交給內建聲音
    assert not list(tmp_path.glob(f"assistant-speaker-for-c/speak-*{azure_tts.file_suffix()}"))  # 暫存音檔都清掉了


def test_rate_normalization():
    from assistant_speaker_for_c.state import normalize_rate

    assert normalize_rate("15") == "+15%"
    assert normalize_rate("+20%") == "+20%"
    assert normalize_rate("-10％") == "-10%"
    assert normalize_rate("abc") is None
    assert normalize_rate("+300%") is None


def test_pause_normalization():
    from assistant_speaker_for_c.state import normalize_pause

    assert normalize_pause("150") == 150
    assert normalize_pause("150ms") == 150
    assert normalize_pause("0") == 0
    assert normalize_pause("-5") is None
    assert normalize_pause("3000") is None


@pytest.fixture
def sent_ssml(monkeypatch):
    """不連網路，回傳「這段文字用這個聲音會送出什麼」。"""
    sent = []
    monkeypatch.setattr(azure_tts.urllib.request, "urlopen", lambda request, timeout: sent.append(request.data.decode()) or io.BytesIO(b"audio"))

    def send(text, voice):
        assert azure_tts.synthesize(text, {"AZURE_SPEECH_KEY": "k", "AZURE_SPEECH_REGION": "r"}, voice, "+10%", 200) == b"audio"
        ElementTree.fromstring(sent[-1])  # 要是合法的 XML
        return sent[-1]

    return send


def test_taiwan_voice_is_sent_as_before(sent_ssml):
    ssml = sent_ssml("改好 3 個 <檔案> 了。", "zh-TW-HsiaoYuNeural")
    assert "xml:lang='zh-TW'><voice name='zh-TW-HsiaoYuNeural'>" in ssml and "<lang" not in ssml
    assert ssml.endswith("<prosody rate='+10%'>改好 3 個 &lt;檔案&gt; 了。</prosody></voice></speak>")


def test_multilingual_voice_speaks_taiwan_mandarin(sent_ssml):
    ssml = sent_ssml("推上 GitHub 了，Ava。", "en-US-AvaMultilingualNeural")
    assert "xml:lang='en-US'><voice name='en-US-AvaMultilingualNeural'>" in ssml  # 最外層跟聲音自己的語言一致
    assert ssml.endswith("<lang xml:lang='zh-TW'><prosody rate='+10%'>推上 GitHub 了，Ava。</prosody></lang></voice></speak>")
    assert "'200ms'/><lang" in ssml  # 停頓設定還在


def test_foreign_sentences_are_left_to_auto_detection(sent_ssml):
    ssml = sent_ssml("這句是中文。今日はいい天気ですね。All tests passed today. 我喜歡の這個字。", "zh-CN-YunyiMultilingualNeural")
    assert "<lang xml:lang='zh-TW'><prosody rate='+10%'>這句是中文。</prosody></lang>" in ssml
    assert "</lang><prosody rate='+10%'>今日はいい天気ですね。All tests passed today.</prosody><lang" in ssml
    assert "我喜歡の這個字。</prosody></lang>" in ssml
    ssml = sent_ssml("The v2.0 build is ready, please test. 測試 3.5 版。", "en-US-AvaMultilingualNeural")
    assert "<prosody rate='+10%'>The v2.0 build is ready, please test.</prosody><lang xml:lang='zh-TW'><prosody rate='+10%'> 測試 3.5 版。" in ssml
    assert "<prosody rate='+10%'>Hello there my friend.</prosody></lang>" in sent_ssml("Hello there my friend.", "zh-CN-XiaoxiaoDialectsNeural")


def test_list_voices_keeps_released_standard_voices(monkeypatch):
    import io
    import json

    def row(name, locale="en-US", kind="Neural", status="GA", more=("zh-TW",)):
        return {"ShortName": name, "DisplayName": name[6:], "Gender": "Female", "Locale": locale,
                "SecondaryLocaleList": list(more), "VoiceType": kind, "Status": status}

    listed = [row("en-US-AvaMultilingualNeural"), row("en-US-OldNeural", more=()), row("en-US-NewNeural", status="Preview"),
              row("en-US-NovaTurboMultilingualNeural"), row("en-US-Ava:DragonHDLatestNeural", kind="NeuralHD")]
    asked = []
    monkeypatch.setattr(azure_tts.urllib.request, "urlopen",
                        lambda request, timeout: asked.append(request.full_url) or io.BytesIO(json.dumps(listed).encode()))
    found = azure_tts.list_voices({"AZURE_SPEECH_KEY": "k", "AZURE_SPEECH_REGION": "East Asia"})
    assert asked == ["https://eastasia.tts.speech.microsoft.com/cognitiveservices/voices/list"]
    assert [(v["id"], v["taiwanese"]) for v in found] == [("en-US-AvaMultilingualNeural", True), ("en-US-OldNeural", False)]


# ---- 失敗時怎麼處理 ----

CONFIG = {"AZURE_SPEECH_KEY": "fakekey1234", "AZURE_SPEECH_REGION": "japaneast"}


class Cut(io.BytesIO):
    """收到一半斷線。"""

    def read(self, *args):
        raise IncompleteRead(b"half")


def refused(code, body=b""):
    return lambda: urllib.error.HTTPError("https://example.com", code, "", {}, io.BytesIO(body))


@pytest.fixture
def service(tmp_path, monkeypatch):
    """假的微軟服務：照順序給每次請求的結果，用完之後都成功。記下送了幾次、等了幾秒、播了和用內建聲音念了什麼。"""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    log = {"results": [], "sent": 0, "waits": [], "heard": [], "builtin": []}

    def urlopen(request, timeout):
        log["sent"] += 1
        result = log["results"].pop(0)() if log["results"] else io.BytesIO(b"audio")
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(azure_tts.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(azure_tts.time, "sleep", log["waits"].append)
    monkeypatch.setattr(speech, "_play_file", lambda path, face=None, text="": log["heard"].append(text) or 0)
    monkeypatch.setattr(speech, "_say", lambda text: log["builtin"].append(text) or 0)
    return log


def problem():
    """控制台「互動」頁會顯示的說明。"""
    from assistant_speaker_for_c import dashboard

    return dashboard.speech_state()["problem"]


OFFLINE = lambda: urllib.error.URLError(socket.gaierror(8, "not known"))
TEXT = "第一段。" * 20 + "第二段。" * 55 + "第三段。" * 55  # 切成三段
TEMPORARY = [OFFLINE, lambda: TimeoutError("timed out"), lambda: urllib.error.URLError(TimeoutError("timed out")),
             lambda: ConnectionResetError(), lambda: Cut(), refused(500), refused(503), refused(408)]
LASTING = [(refused(401), "金鑰錯誤"), (refused(403), "金鑰錯誤"), (refused(429), "超過用量"),
           (refused(403, b'{"error":{"message":"Out of call volume quota for F0"}}'), "超過用量")]


@pytest.mark.parametrize("failure", TEMPORARY)
def test_temporary_failure_is_retried_and_nothing_is_read_twice(service, failure):
    service["results"] = [lambda: io.BytesIO(b"audio"), failure, failure]  # 第二段失敗兩次，第三次成功
    state.emit("speak_start", engine="azure", voice=voices.VOICES[0].id, text=TEXT)
    assert speech._play_voice(TEXT, voices.VOICES[0], CONFIG) == 0
    assert len(service["heard"]) == 3 and "".join(service["heard"]) == TEXT and not service["builtin"]
    assert service["sent"] == 5 and service["waits"] == [0.5, 1.5]
    assert not problem()


@pytest.mark.parametrize("failure", TEMPORARY)
def test_builtin_voice_reads_only_the_rest_after_two_retries(service, failure):
    service["results"] = [lambda: io.BytesIO(b"audio"), failure, failure, failure]
    state.emit("speak_start", engine="azure", voice=voices.VOICES[0].id, text=TEXT)
    speech._play_voice(TEXT, voices.VOICES[0], CONFIG)
    assert service["sent"] == 4 and len(service["waits"]) == 2  # 第三段不再送出去
    assert len(service["heard"]) == len(service["builtin"]) == 1
    assert service["heard"][0] + service["builtin"][0] == TEXT  # 不少念，也不重複


@pytest.mark.parametrize("failure, shown", LASTING)
def test_bad_key_and_quota_are_not_retried_and_are_explained(service, failure, shown):
    service["results"] = [lambda: io.BytesIO(b"audio"), failure]
    state.emit("speak_start", engine="azure", voice=voices.VOICES[0].id, text=TEXT)
    speech._play_voice(TEXT, voices.VOICES[0], CONFIG)
    assert service["sent"] == 2 and not service["waits"]
    assert service["heard"][0] + service["builtin"][0] == TEXT
    assert shown in problem() and "改用系統內建聲音" in problem()
    written = "".join(p.read_text(encoding="utf-8") for p in state.state_dir().glob("e*.*"))
    assert "fakekey" not in written and "call volume" not in written


def test_failed_preview_is_retried_but_not_replaced(service):
    service["results"] = [OFFLINE] * 3
    assert speech._play_voice("試聽。", voices.VOICES[0], CONFIG, preview=True) == 1
    assert service["sent"] == 3 and not service["heard"] and not service["builtin"]
