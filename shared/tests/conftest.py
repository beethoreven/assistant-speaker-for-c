"""測試共用設定。"""

import os
import shutil
import sys
import tempfile
import zlib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _isolated_config(tmp_path, monkeypatch):
    """測試一律不讀這台真正的設定檔（語音金鑰、不碰的資料夾清單）。"""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


def pytest_configure(config):
    # 測試一律不碰這台真正的家目錄、設定、狀態和專案資料夾：裡面有使用者的設定、金鑰和備份的位置。各個測試會再換成自己的；
    # 沒有換的，還有測試結束後才跑完的背景工作，會用到這一份。
    spare = REPO / ".pytest-tmp" if sys.platform == "win32" else None  # 不放 AppData 的原因跟下面一樣
    if spare:
        spare.mkdir(exist_ok=True)
    config.stand_in = tempfile.mkdtemp(prefix="tests-", dir=spare)
    for name, folder in (("HOME", "home"), ("USERPROFILE", "home"), ("XDG_CONFIG_HOME", "config"), ("XDG_STATE_HOME", "state"), ("ASSISTANT_SPEAKER_FOR_C_CODEBASE", "Codebase")):
        os.environ[name] = str(Path(config.stand_in) / folder)
        Path(os.environ[name]).mkdir(exist_ok=True)
    (Path(os.environ["HOME"]) / ".gitconfig").write_text("[user]\n\tname = t\n\temail = t@example.com\n", encoding="utf-8")  # 測試裡的 git 才能提交

    # Windows：pytest 預設的暫存資料夾在 AppData\Local\Temp，路徑太長（假家目錄的記憶資料夾名稱會超過 260 字），
    # 而且在那裡產生、執行檔案會碰到防毒的自動沙箱。改放這個資料夾底下（已在 .gitignore）。
    if sys.platform == "win32" and not config.option.basetemp:
        base = REPO / ".pytest-tmp" / "t"  # pytest 開始時會把這個資料夾整個刪掉，不能包含上面的替身
        if len(str(base)) > 60:  # .claude/worktrees/ 底下的工作區：假家目錄的路徑會出現兩次，還是會超過 260 字
            base = REPO.parent.parent / ".t" / f"{zlib.crc32(REPO.parent.name.encode()):08x}"  # 整個 repo 的旁邊
            base.parent.mkdir(exist_ok=True)
        config.option.basetemp = str(base)


def pytest_unconfigure(config):
    shutil.rmtree(config.stand_in, ignore_errors=True)


def posix_shell(name: str = "bash") -> str:
    """測試要用 bash／sh 時的執行檔。Windows 用 Git 附的那份（System32 的 bash.exe 是 WSL，不能用）。"""
    if sys.platform != "win32":
        return name
    git = shutil.which("git")
    if git:
        root = Path(git).resolve().parent.parent  # ...\Git\cmd\git.exe → ...\Git
        for candidate in (root / "bin" / f"{name}.exe", root / "usr" / "bin" / f"{name}.exe"):
            if candidate.exists():
                return str(candidate)
    return name


def make_link(link: Path, target: Path) -> None:
    """測試用的資料夾連結：Mac 用符號連結，Windows 用目錄連結（一般權限就能建）。"""
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target)
