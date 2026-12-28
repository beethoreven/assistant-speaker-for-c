"""打包：授權聲明（Windows 的 App 少附任何一份條款都要失敗，Mac 的在打包時就會跑到），以及打包腳本、安裝程式和自動流程的規則。"""

import hashlib
import importlib.util
import re
import subprocess
import textwrap
import zipfile
from pathlib import Path

import pytest
from conftest import posix_shell

from assistant_speaker_for_c import avatar
from assistant_speaker_for_c.modeling import rig

REPO = Path(__file__).resolve().parents[2]
SHARED, MAC, WINDOWS = (REPO / name / "scripts" for name in ("shared", "mac", "windows"))
PACKAGING = {"mac": MAC / "package-mac.sh", "windows": WINDOWS / "package-windows.sh"}
WORKFLOW = REPO / ".github" / "workflows" / "mac-arm64.yml"
SPEC = importlib.util.spec_from_file_location("licenses", SHARED / "licenses.py")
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


def run_bash(script: str, folder: Path, **variables: str) -> subprocess.CompletedProcess:
    """跟打包腳本、自動流程一樣，中間出錯就停。PATH 只有系統的指令，不會執行到真的 gh。"""
    bash = posix_shell()
    path = "/usr/bin:/bin" if bash == "bash" else str(Path(bash).parent.parent / "usr" / "bin")
    return subprocess.run([bash, "-e", "-c", script], cwd=folder, env={"PATH": path, **variables}, capture_output=True, text=True, encoding="utf-8")


def test_variables_before_chinese_have_braces():
    """Mac 內建的 bash 3.2 會把緊接在後面的中文當成變數名稱的一部分，然後說沒有這個變數。"""
    files = [REPO / "mac" / "install.sh", WORKFLOW, *(file for folder in (SHARED, MAC, WINDOWS) for file in folder.glob("*.sh"))]
    assert len(files) == 8
    lines = [f"{file.name}：{line}" for file in files for line in file.read_text(encoding="utf-8").splitlines()]
    assert [line for line in lines if re.search(r"\$[A-Za-z_]\w*[^\x00-\x7f]", line, re.ASCII)] == []


FETCH = f"set -uo pipefail\n. '{(SHARED / 'fetch.sh').as_posix()}'\n"


def test_a_download_is_used_only_when_its_hash_matches(tmp_path):
    with zipfile.ZipFile(tmp_path / "made.zip", "w") as made:
        made.writestr("bin/tool", "hello")
    script = FETCH + 'curl() { echo "$4" >> asked; cp made.zip "$3"; }\nfetch tool 1.0 https://example.com/tool.zip "$HASH"\ncat "$FETCHED/bin/tool"'

    refused = run_bash(script, tmp_path, HASH="0" * 64)
    assert refused.returncode != 0 and "tool" in refused.stderr
    assert not (tmp_path / "dist" / "tool-1.0").exists()

    for _ in range(2):  # 第二次用已經核對過的，不再下載
        assert run_bash(script, tmp_path, HASH=hashlib.sha256((tmp_path / "made.zip").read_bytes()).hexdigest()).stdout == "hello"
    assert (tmp_path / "asked").read_text(encoding="utf-8").split() == ["https://example.com/tool.zip"] * 2


def test_every_installer_ships_the_same_gh(tmp_path):
    found = [run_bash(FETCH + 'fetch() { echo "$3 $4"; }\nfetch_gh ' + name, tmp_path).stdout.split() for name in ("windows_amd64", "macOS_amd64", "macOS_arm64")]
    assert len({re.search(r"/v([\d.]+)/gh_\1_", url)[1] for url, _ in found}) == 1
    assert len({digest for _, digest in found if re.fullmatch(r"[0-9a-f]{64}", digest)}) == 3
    assert run_bash(FETCH + "fetch_gh macOS_ppc", tmp_path).returncode != 0
    for file in PACKAGING.values():
        script = file.read_text(encoding="utf-8")
        assert "\nfetch_gh " in script and "command -v gh" not in script and "cli/cli" not in script


@pytest.mark.parametrize("missing", ["", "bin/gh", "LICENSE"])
def test_the_mac_installer_takes_the_terms_next_to_gh(tmp_path, missing):
    """壓縮檔裡有別的授權條款也不能拿錯；少了執行檔或它的條款就停下來。"""
    for name in {"bin/gh", "LICENSE", "other/LICENSE"} - {missing}:
        file = tmp_path / "gh_1.0_macOS_arm64" / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(name, encoding="utf-8")
    step = PACKAGING["mac"].read_text(encoding="utf-8").split('\nfetch_gh "')[1].split("\n", 1)[1].split("\ncp ")[0]
    done = run_bash(f'set -uo pipefail\nFETCHED=.\n{step}\ncat "$PROGRAM" "$TERMS"', tmp_path)
    assert (done.returncode, done.stdout) == ((1, "") if missing else (0, "bin/ghLICENSE"))


@pytest.mark.parametrize("name", PACKAGING)
def test_packages_are_installed_only_with_known_hashes(name):
    script = PACKAGING[name].read_text(encoding="utf-8")
    installs = re.findall(r"^uv pip install .*", script, re.M)
    assert len(installs) == 2 and all("--require-hashes" in line for line in installs)
    assert "--no-hashes" not in script


def test_the_workflow_uses_the_same_uv_as_the_installers():
    shipped = re.search(r"^uv==([\d.]+) ", (SHARED / "uv_requirements.txt").read_text(encoding="utf-8"), re.M)[1]
    assert re.search(r'astral-sh/setup-uv@.*\n\s+with:\n\s+version: "([\d.]+)"', WORKFLOW.read_text(encoding="utf-8"))[1] == shipped


def test_windows_packaging_can_print_chinese_on_any_system():
    """英文版 Windows 預設的輸出編碼沒有中文，Python 印一行中文就會中斷。"""
    script = PACKAGING["windows"].read_text(encoding="utf-8")
    assert 0 < script.find("\nexport PYTHONUTF8=1") < script.index("python.exe")


def test_only_the_upload_can_change_a_release():
    package, release = WORKFLOW.read_text(encoding="utf-8").split("\n  release:\n")
    assert "contents: read" in package and "write" not in package and "persist-credentials: false" in package
    assert "contents: write" in release and "checkout" not in release
    used = re.findall(r"uses: (.*)", package + release)
    assert len(used) == 4 and all(re.fullmatch(r"\S+@[0-9a-f]{40} # v[\d.]+", item) for item in used)


@pytest.mark.parametrize(("answer", "uploaded"), [("echo true", True), ("echo false", False), ("return 1", False)])
def test_a_published_release_is_never_replaced(tmp_path, answer, uploaded):
    """還是草稿才上傳；已經發布、或查不到那個 Release 都要停下來。"""
    (tmp_path / "made.dmg").touch()
    step = textwrap.dedent(WORKFLOW.read_text(encoding="utf-8").rsplit("run: |\n", 1)[1])
    done = run_bash('gh() { echo "$*" >> asked; if [ "$2" = view ]; then ' + answer + "; fi; }\n" + step, tmp_path, TAG="v1.0.0")
    asked = (tmp_path / "asked").read_text(encoding="utf-8")
    assert (done.returncode == 0) is uploaded and ("release upload v1.0.0 ./made.dmg" in asked) is uploaded
    assert ("已經發布" in done.stdout) is (answer == "echo false")


def test_the_modeling_tool_does_not_block_a_reinstall():
    """建模工具放在預設的安裝位置裡，解除安裝後會留著；只剩它的時候要能裝回去。"""
    occupied = (WINDOWS / "installer.iss").read_text(encoding="utf-8").split("function Occupied(")[1].split("\nend;")[0]
    assert f"'{rig.home().name}'" in occupied


def test_an_update_stops_before_deleting_when_a_program_cannot_be_written():
    """防毒隔離過的執行檔，原本的路徑會一直被封住。先刪了舊的才發現放不進去，新的舊的就都沒有了。"""
    script = (WINDOWS / "installer.iss").read_text(encoding="utf-8")
    checked = re.search(r"Names := StringSplit\('([^']+)'", script)[1].split("|")
    packaged = set(re.findall(r'"\$HERE/(\w+\.exe)"', PACKAGING["windows"].read_text(encoding="utf-8")))
    assert "{#Exe}" in checked and packaged and packaged <= {name.rsplit("\\", 1)[-1] for name in checked}
    prepare = script.split("function PrepareToInstall(")[1].split("\nend;")[0]
    missing, stop, present = (prepare.index(part) for part in ("Refused(Folder, False)", "app_setup stop", "Refused(Folder, True)"))
    assert missing < prepare.index("if not Replacing then Exit") < stop < present  # 還沒停服務就先看；全新安裝也要看


def test_a_half_finished_update_is_still_ours():
    """更新到一半失敗，App 的執行檔和背景程式都不在了，重裝時也要認得，不然會說資料夾裡有別的東西、裝不回去。"""
    script = (WINDOWS / "installer.iss").read_text(encoding="utf-8")
    ours = script.split("function Ours(")[1].split("\nend;")[0]
    assert r"\CurrentVersion\Uninstall\{#Id}_is1', 'InstallLocation'" in ours and f'#define Id "{avatar.NAME}"' in script  # 跟 avatar._installed_in 看同一個
    assert "'unins000.exe'" not in script
    assert rf"'backend\{avatar.__package__}\__init__.py'" in ours and "build.json" not in ours  # 要認得出是哪一個程式的：認錯會刪掉別人的東西


def test_removing_it_leaves_a_file_type_taken_over_by_another_program():
    """.asfcm 改由別的程式打開之後，移除這一個不能把那個設定也拿掉。"""
    script = (WINDOWS / "installer.iss").read_text(encoding="utf-8")
    line, = re.findall(r'^Root: HKCU; Subkey: "Software\\Classes\\\.asfcm";.*', script, re.M)
    removing = script.split("procedure CurUninstallStepChanged(")[1].split("\nend;")[0]
    assert "uninsdeletevalue" not in line and removing.index("(Known = '{#Model}')") < removing.index("RegDeleteValue(")


def test_closing_the_app_never_waits_for_a_window():
    """.NET 的檔案不見時，App 會跳視窗請人安裝 .NET，安裝程式會一直等。更新和移除都不能讓它跳。"""
    script = (WINDOWS / "installer.iss").read_text(encoding="utf-8")
    quiet = "SetEnvironmentVariable('DOTNET_DISABLE_GUI_ERRORS', '1')"
    prepare = script.split("function PrepareToInstall(")[1].split("\nend;")[0]
    assert prepare.index(quiet) < prepare.index("'--exit'") < prepare.index("SetEnvironmentVariable('DOTNET_DISABLE_GUI_ERRORS', '')")
    assert quiet in script.split("function InitializeUninstall")[1].split("\nend;")[0]


def test_an_update_never_waits_for_the_installed_app_to_answer():
    """App 卡住時，裝著的舊版可能會一直等它回答。安裝程式不能跟著等：自己看還有沒有在執行，時間到了就直接結束它。"""
    prepare = (WINDOWS / "installer.iss").read_text(encoding="utf-8").split("function PrepareToInstall(")[1].split("\nend;")[0]
    asked, = re.findall(r"Exec\([^;]*'--exit'[^;]*;", prepare)
    limit, force = (int(re.search(pattern, prepare)[1]) for pattern in (r"while \(Round < (\d+)\) and Running\(", r"Round = (\d+)\) do"))
    assert "ewNoWait" in asked and force < limit and f"if Round = {limit} then" in prepare


def test_choosing_a_folder_warns_about_shared_computers():
    script = (WINDOWS / "installer.iss").read_text(encoding="utf-8")
    assert re.search(r"^zh\.SelectDirBrowseLabel=多人共用.*預設位置", script, re.M) and "SelectDirBrowseLabel.Hide" not in script


def test_uninstalling_mentions_the_github_sign_in():
    asked = re.search(r"^zh\.ConfirmUninstall=(.*)", (WINDOWS / "installer.iss").read_text(encoding="utf-8"), re.M)[1]
    settings = (REPO / "windows" / "app" / "ui" / "Settings.cs").read_text(encoding="utf-8")
    for words in ("「Authorized OAuth Apps」", "「GitHub CLI」"):  # 跟 App 裡的說法一樣
        assert words in asked and words in settings
