"""授權聲明：Windows 的 App 少附任何一份條款都要失敗。Mac 的在打包時就會跑到。"""

import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("licenses", Path(__file__).resolve().parent.parent / "scripts" / "licenses.py")
licenses = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(licenses)

SHIPPED = ("dotnet/LICENSE.txt", "dotnet/ThirdPartyNotices.txt", "p2l-runtime-LICENSE.txt", "p2l-runtime-ThirdPartyNotices.md")


@pytest.fixture
def packed(tmp_path):
    python, uv, app = tmp_path / "Scripts", tmp_path / "uv", tmp_path / "app"
    for file in (python / "LICENSE.txt", python / "gh.LICENSE", *(app / name for name in SHIPPED)):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"terms of {file.name}", encoding="utf-8")
    for folder, name in ((uv, "uv"), (python / "Lib" / "site-packages", "anthropic")):
        info = folder / f"{name}-1.0.dist-info"
        info.mkdir(parents=True)
        (info / "METADATA").write_text(f"Metadata-Version: 2.4\nName: {name}\nVersion: 1.0\n", encoding="utf-8")
        (info / "LICENSE").write_text(f"terms of {name}", encoding="utf-8")
        (info / "RECORD").write_text(f"{info.name}/LICENSE,,\n", encoding="utf-8")
    return python, uv, app, tmp_path / "licenses.txt"


def test_everything_in_the_windows_app_is_listed(packed):
    assert licenses.main(*packed) == 0
    text = packed[-1].read_text(encoding="utf-8")
    for name in ("LICENSE.txt", "gh.LICENSE", "ThirdPartyNotices.txt", "p2l-runtime-LICENSE.txt", "p2l-runtime-ThirdPartyNotices.md", "uv", "anthropic"):
        assert f"terms of {name}" in text
    assert "python-build-standalone" not in text  # Windows 附的是官方的 Python


@pytest.mark.parametrize("name", SHIPPED)
def test_one_missing_file_fails(packed, name):
    (packed[2] / name).unlink()
    assert licenses.main(*packed) == 1
    assert not packed[-1].exists()
