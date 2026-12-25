"""Skill 頁籤：列出 skill、讀 description、打包安裝包並實際安裝。"""

import io
import subprocess
from pathlib import Path
import zipfile

import pytest

from assistant_arthur import skills


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "Users" / "me"
    root = h / ".claude" / "skills"
    (root / "mine").mkdir(parents=True)
    (root / "mine" / "SKILL.md").write_text(f"---\nname: mine\ndescription: 出新版。改版本號並發布，路徑在 {h}/x。\n---\n內容\n", encoding="utf-8")
    (root / "multi").mkdir()
    (root / "multi" / "SKILL.md").write_text("---\nname: multi\ndescription: |\n  第一行說明\n  第二行\n---\n", encoding="utf-8")
    (root / "multi" / "run.sh").write_text("#!/bin/bash\necho hi\n", encoding="utf-8")
    (root / "multi" / "run.sh").chmod(0o755)
    (root / "secret").mkdir()
    (root / "secret" / "SKILL.md").write_text("---\nname: secret\ndescription: 有金鑰\n---\n", encoding="utf-8")
    (root / "secret" / "key.txt").write_text("api_key = abcdefghijklmnopqrstuvwxyz123456\n", encoding="utf-8")
    (root / "secret" / "notes.md").write_text(f"- **金鑰**：`{'a1B2c3D4' * 4}`\n", encoding="utf-8")
    (root / "a-plugin" / ".claude-plugin").mkdir(parents=True)
    for skip in ("synced", ".trash"):
        (root / skip / "x").mkdir(parents=True)
    monkeypatch.setenv("ASSISTANT_ARTHUR_HOME", str(h))
    return h


def test_list_excludes_synced_and_reads_description(home):
    found = {s["name"]: s for s in skills.list_skills()}
    assert set(found) == {"mine", "multi", "secret"}
    assert found["mine"]["group"] == "未分類"  # 沒登記的不猜
    assert found["mine"]["short"].startswith("出新版。改版本號")  # 太短的第一句會接下一句
    assert found["multi"]["description"] == "第一行說明 第二行"


def test_an_empty_folder_still_has_a_time(home):
    # App 的時間欄位不能是 null：只要有一個，整頁都讀不出來
    (home / ".claude" / "skills" / "empty").mkdir()
    assert all(isinstance(s["updated"], float) for s in skills.list_skills()) and len(skills.list_skills()) == 4


def test_package_and_install(home, tmp_path):
    content, name, skipped, _ = skills.package(["mine", "multi", "secret", "不存在"])
    assert name.endswith(".zip") and [line.split("：")[0] for line in skipped] == ["secret/key.txt", "secret/notes.md"]
    zf = zipfile.ZipFile(io.BytesIO(content))
    names = set(zf.namelist())
    assert {"install.sh", "安裝說明.md", "skills/mine/SKILL.md", "skills/multi/run.sh"} <= names
    assert not names & {"skills/secret/key.txt", "skills/secret/notes.md"}
    assert str(home) not in zf.read("skills/mine/SKILL.md").decode()

    out = tmp_path / "unzipped"
    zf.extractall(out)
    (out / "install.sh").chmod(0o755)
    new_home = tmp_path / "Users" / "new"
    new_home.mkdir(parents=True)
    from conftest import posix_shell

    bash = posix_shell("bash")
    # Windows：install.sh 在 Git Bash 裡跑，cp、perl 這些在 Git 的 usr\bin
    path = "/usr/bin:/bin" if bash == "bash" else str(Path(bash).parent.parent / "usr" / "bin")
    res = subprocess.run([bash, str(out / "install.sh")], env={"HOME": str(new_home), "PATH": path},
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert res.returncode == 0, res.stderr
    installed = new_home / ".claude" / "skills"
    assert f"{new_home.as_posix()}/x" in (installed / "mine" / "SKILL.md").read_text(encoding="utf-8")
    assert (installed / "multi" / "run.sh").exists()


def test_package_requires_selection(home):
    with pytest.raises(ValueError):
        skills.package(["不存在"])


def test_categories(home, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = home / ".claude" / "skills"
    for name in ("tells-check", "handoff"):
        (root / name).mkdir()
        (root / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: x\n---\n", encoding="utf-8")
    found = {s["name"]: s["group"] for s in skills.list_skills()}
    assert found["tells-check"] == skills.UNSORTED and found["handoff"] == "助教阿蛇"
    (skills.state.state_dir() / skills.CATEGORIES_FILE).write_text('{"自己寫的": {"測試": ["tells-check"]}}', encoding="utf-8")
    found = {s["name"]: (s["group"], s["sub"]) for s in skills.list_skills()}
    assert found["tells-check"] == ("自己寫的", "測試") and found["handoff"][0] == skills.UNSORTED  # 有自己的分類就整份用它
    assert [group["name"] for group in skills.category_tree()] == ["自己寫的"]


def test_categories_can_be_edited(home, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    skills.set_category("mine", " 我的  工具 ", "常用")
    assert skills.category_of("mine") == ("我的 工具", "常用") and skills.category_of("speak")[0] == "助教阿蛇"  # 原本的還在
    skills.set_category("mine", "", "")
    assert skills.category_of("mine") == (skills.UNSORTED, "")
    skills.set_category("mine", "我的 工具", "常用")
    tree = [group for group in skills.editable_categories() if group["name"] != "助教阿蛇"]
    tree[0]["name"] = "改過名"
    skills.save_categories(tree)
    assert skills.category_of("mine") == ("改過名", "常用") and skills.category_of("speak") == (skills.UNSORTED, "")
    for wrong in ([tree[0], tree[0]], [{"name": " ", "subs": []}], [{"name": skills.UNSORTED, "subs": []}]):
        with pytest.raises(ValueError):
            skills.save_categories(wrong)
    with pytest.raises(ValueError):
        skills.set_category("沒有這個", "a", "b")
    assert skills.category_of("mine") == ("改過名", "常用")


def test_package_refuses_what_it_cannot_check(home, tmp_path):
    from assistant_arthur import backup
    from conftest import make_link

    folder = home / ".claude" / "skills" / "mine"
    (folder / "utf16.txt").write_bytes("看不懂的編碼".encode("utf-16"))
    (folder / "logo.png").write_bytes(b"\x89PNG\r\n\xff")
    outside = tmp_path / "outside"
    outside.mkdir()
    make_link(folder / "linked", outside)
    (folder / "path.md").write_text(f"記憶在 {backup._encode(home)}-demo\n", encoding="utf-8")
    content, _, skipped, personal = skills.package(["mine"])
    zf = zipfile.ZipFile(io.BytesIO(content))
    names = set(zf.namelist())
    assert "skills/mine/logo.png" in names and "skills/mine/utf16.txt" not in names
    assert "utf16.txt" in "".join(skipped) and "linked：是連結" in "".join(skipped)
    assert personal == []  # 家目錄的路徑會換掉，不算
    assert "{{HOME_ENCODED}}" in zf.read("skills/mine/path.md").decode()


def test_package_points_out_personal_details(home):
    """裝到自己的另一台要完整，所以照樣放進去，只是說清楚。"""
    (home / ".claude" / "skills" / "mine" / "hosts.md").write_text("伺服器在 192.168.77.5，問 someone@gmail.com\n", encoding="utf-8")
    content, _, skipped, personal = skills.package(["mine"])
    zf = zipfile.ZipFile(io.BytesIO(content))
    assert not skipped and len(personal) == 1 and personal[0].startswith("mine/hosts.md：")
    assert "192.168.77.5" in zf.read("skills/mine/hosts.md").decode() and personal[0] in zf.read("安裝說明.md").decode()
    assert "192.168.77.5" not in zf.read("安裝說明.md").decode()


def test_reinstall_keeps_the_old_copy_outside_the_skills_folder(home, tmp_path):
    from assistant_arthur import backup
    from conftest import posix_shell

    (home / ".claude" / "skills" / "mine" / "path.md").write_text(f"{backup._encode(home)}-demo\n", encoding="utf-8")
    zipfile.ZipFile(io.BytesIO(skills.package(["mine"])[0])).extractall(tmp_path / "unzipped")
    new_home = tmp_path / "Users" / "new"
    (new_home / ".claude" / "skills" / "mine").mkdir(parents=True)
    bash = posix_shell("bash")
    path = "/usr/bin:/bin" if bash == "bash" else str(Path(bash).parent.parent / "usr" / "bin")
    subprocess.run([bash, str(tmp_path / "unzipped" / "install.sh")], env={"HOME": str(new_home), "PATH": path}, check=True, capture_output=True)
    assert [p.name for p in (new_home / ".claude" / "skills").iterdir()] == ["mine"]
    assert len(list((new_home / ".claude" / "skills-backup").glob("mine.bak-*"))) == 1
    assert (new_home / ".claude/skills/mine/path.md").read_text(encoding="utf-8") == f"{backup._encode(new_home)}-demo\n"
