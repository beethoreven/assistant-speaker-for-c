"""把角色存成一個檔案傳給別人，再匯入。"""

import http.client
import io
import json
import threading
import zipfile
from http.server import ThreadingHTTPServer

import pytest

from assistant_arthur import avatar, dashboard, state, voices
from assistant_arthur.modeling import characters, share

MODEL = b"P2LRT\x00\x00\x00\x02" + bytes(range(256)) * 8
JPEG = b"\xff\xd8\xff\xe0face"
PROFILE = {"name": "赤鬼", "front_only": True, "description": "很冷淡", "style": {"smile": 0.2, "energy": 0.6, "eyes": 0.9, "mouth": -0.3},
           "replace": {"大笑": "微笑"}, "limits": {"ParamMouthForm": [-1.0, -0.2]}, "expressions": {"認可": {"ParamBrowLY": 0.3}}}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(avatar, "reload", lambda: None)


@pytest.fixture
def red():
    folder = characters.folder("red")
    folder.mkdir(parents=True)
    (folder / "character.p2lrt").write_bytes(MODEL)
    (folder / "portrait.jpg").write_bytes(JPEG)
    (folder / "profile.json").write_text(json.dumps(PROFILE | {"secret": "x"}, ensure_ascii=False), encoding="utf-8")
    voices.remember("red", voices.find("雲哲"))
    return folder


def saved(tmp_path, content, name="赤鬼.asfcm"):
    path = tmp_path / name
    path.write_bytes(content)
    return str(path)


def pack(**files):
    """做一個可以動手腳的檔案。"""
    parts = {"manifest.json": json.dumps({"kind": share.KIND, "format": 1, "voice": None}), "profile.json": json.dumps(PROFILE), "character.p2lrt": MODEL}
    parts |= {name.replace("__", "."): content for name, content in files.items()}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in parts.items():
            if content is not None:
                archive.writestr(name, content)
    return buffer.getvalue()


def test_the_other_side_gets_the_same_character(red, tmp_path, monkeypatch):
    content = share.export("red")
    assert set(zipfile.ZipFile(io.BytesIO(content)).namelist()) == {"manifest.json", "profile.json", "character.p2lrt", "portrait.jpg"}
    assert b"secret" not in zipfile.ZipFile(io.BytesIO(content)).read("profile.json")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "friend"))
    done = share.bring_in(saved(tmp_path, content))
    folder = characters.folder(done["id"])
    assert done["name"] == "赤鬼" and done["note"] == ""
    assert (folder / "character.p2lrt").read_bytes() == MODEL and (folder / "portrait.jpg").read_bytes() == JPEG
    assert json.loads((folder / "profile.json").read_text(encoding="utf-8")) == PROFILE
    assert characters.listing()[0]["voice"] == voices.find("雲哲").id
    assert share.export(done["id"]) and len(list((state.state_dir() / "avatars").iterdir())) == 1


def test_a_taken_name_gets_a_number_and_nothing_is_replaced(red, tmp_path):
    file = saved(tmp_path, share.export("red"))
    assert [share.bring_in(file)["name"] for _ in range(2)] == ["赤鬼 2", "赤鬼 3"]
    assert "已經有了" in share.bring_in(file)["note"] and len(characters.listing()) == 4
    long = json.dumps(PROFILE | {"name": "長" * 30})
    names = [share.bring_in(saved(tmp_path, pack(profile__json=long)))["name"] for _ in range(2)]
    assert names == ["長" * 30, "長" * 28 + " 2"]


def test_a_voice_that_is_not_on_the_menu_is_used_once_added(red, tmp_path):
    voice = next(v for v in voices.menu() if v.name != "雲哲" and v.source == "azure")
    voices.remember("red", voice)
    content = share.export("red")
    voices.remove(voice)
    done = share.bring_in(saved(tmp_path, content))
    assert voice.name in done["note"]
    voices.select_character(done["id"])
    assert voices.saved().id != voice.id
    voices.set_sample("試聽")  # 改別的設定不能把原本配的聲音忘掉
    voices.add(voice)
    assert voices.saved().id == voice.id
    voices.remove(voice)
    voices.set_voice(voices.find("雲哲"))  # 自己選了別的，就照自己選的
    voices.add(voice)
    assert voices.saved().name == "雲哲"


@pytest.mark.parametrize("content", [
    b"not a zip", pack(character__p2lrt=None), pack(character__p2lrt=b"MZ evil"), pack(profile__json="[]"), pack(profile__json="{"),
    pack(manifest__json=None), pack(manifest__json='{"kind": "other", "format": 1}'), pack(portrait__jpg=b"<svg>"),
])
def test_a_file_that_is_not_ours_changes_nothing(content, tmp_path):
    with pytest.raises(ValueError, match="沒有匯入"):
        share.bring_in(saved(tmp_path, content))
    assert characters.listing() == [] and not list((state.state_dir()).glob("avatars/*"))


def test_newer_files_and_oversized_files_are_refused(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="更新"):
        share.bring_in(saved(tmp_path, pack(manifest__json=json.dumps({"kind": share.KIND, "format": 2}))))
    monkeypatch.setitem(share.LIMITS, "character.p2lrt", 100)
    with pytest.raises(ValueError, match="太大"):
        share.bring_in(saved(tmp_path, pack()))


def test_only_known_files_and_sane_values_come_in(tmp_path):
    odd = {"name": "  a\nb\x07 ", "style": {"smile": 9, "energy": "x", "eyes": float("nan")}, "limits": {"A": [1, -1], "B": ["x", 1], "C": 3},
           "expressions": {"平常": {"P": 1, "Q": "x"}, "壞": 3}, "replace": ["x"], "front_only": "no"}
    done = share.bring_in(saved(tmp_path, pack(**{"../../evil": b"x", "profile__json": json.dumps(odd)})))
    folder = characters.folder(done["id"])
    assert {p.name for p in folder.iterdir()} == {"character.p2lrt", "profile.json"} and not list(tmp_path.rglob("evil"))
    profile = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
    assert profile["name"] == "a b" and profile["style"] == {"smile": 1.0, "energy": 1.0, "eyes": 1.0, "mouth": 0.0}
    assert profile["limits"] == {"A": [-1.0, 1.0]} and profile["expressions"] == {"平常": {"P": 1.0}, "壞": {}} and profile["replace"] == {}


def test_the_service_answers_in_words(red, tmp_path):
    status, data = dashboard.act("/api/characters/import", {"file": saved(tmp_path, share.export("red"))})
    assert status == 200 and data["name"] == "赤鬼 2"
    assert dashboard.act("/api/characters/import", {"file": str(tmp_path / "none")}) == (400, {"error": "找不到這個檔案。"})


def test_the_service_saves_the_file_where_it_is_told(red, tmp_path):
    """不從網路送回去：防毒檢查本機的 HTTP 時，大的回應會少最後一段。"""
    server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def ask(**body):
        line = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
        line.request("POST", "/api/characters/export", json.dumps(body), {"X-Arthur": "1", "Content-Type": "application/json"})
        answer = line.getresponse()
        return answer.status, answer.read()

    try:
        file = tmp_path / "我的 角色.ASFCM"
        assert ask(id="red", file=str(file)) == (200, b'{"ok": true}')
        assert share.bring_in(str(file))["name"] == "赤鬼 2"
        assert share.bring_in(saved(tmp_path, ask(id="red")[1]))["name"] == "赤鬼 3"  # 沒給位置就照舊回傳內容
        for wrong in (str(tmp_path / "a.bat"), "a.asfcm", str(tmp_path / "none" / "a.asfcm")):
            status, said = ask(id="red", file=wrong)
            assert status == 400 and json.loads(said)["error"]
        assert ask(id="gone", file=str(file))[0] == 400 and not list(tmp_path.glob("*.tmp"))
    finally:
        server.shutdown()
        server.server_close()
