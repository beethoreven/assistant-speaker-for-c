"""安裝檔裝好的 App 第一次打開時，把語音助教掛到這台電腦上；移除時全部拿掉。由 App 呼叫，結果是給畫面看的文字。

用法：python -m assistant_speaker_for_c.app_setup [install|uninstall|stop|claude|fresh]
  install    連結 skill、掛 hook、裝好儀表板服務與備份排程。可以重複執行，更新 App 之後也是跑這個
  uninstall  拿掉上面那些和跟人物對話的外掛。狀態資料夾、金鑰和 App 本身不動
  stop       停掉正在用這份程式的背景程序，其他都不動。Windows 的安裝程式換檔案前跑：執行中的檔案換不掉
  claude     這台有沒有能用的 Claude Code：ready、signed_out、missing、unknown
  fresh      這台是不是第一次裝：yes、no。要在 install 之前問；第一次的 install 沒做完，再問還是 yes
uninstall 和 stop 只動這一份程式的：這台改用別的地方的程式（例如開發用的 repo）之後才移除 App，不會連那一份一起拿掉。

正在使用的是哪一份程式，記在狀態資料夾的 installed.json：App 看它決定要不要設定。從 repo 執行 install.sh 也會改它。
"""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

from assistant_speaker_for_c import avatar, backup, claude_code, credential_guard, dashboard, features, install, speech, state, tokenctl, winsched

_SERVICES = ((dashboard, dashboard.windows_args()), (backup, backup.WINDOWS_ARGS))


def record() -> Path:
    return state.state_dir() / "installed.json"


def _unfinished() -> Path:
    """第一次設定開始了、還沒做完的記號。"""
    return state.state_dir() / "first-setup"


def _record(build: str) -> None:
    state.write_atomic(record(), json.dumps({"program": str(state.REPO), "build": build}, ensure_ascii=False, indent=2))


def remember() -> None:
    """設定做完了，記下用的是這一份程式。"""
    built = state.packaged()
    _record(built["build"] if built else "")
    _unfinished().unlink(missing_ok=True)


def _program_of(service) -> Path | None:
    """某個系統服務跑的是哪一份程式；沒有這個服務就是 None。"""
    if state.IS_WINDOWS:
        return winsched.folder(service.WINDOWS_TASK)
    try:
        return Path(plistlib.loads(service.plist_path().read_bytes())["WorkingDirectory"])
    except (OSError, ValueError, KeyError, plistlib.InvalidFileException):
        return None


def _ours() -> list:
    return [(service, args) for service, args in _SERVICES if _program_of(service) == state.REPO]


def _in_use() -> str:
    try:
        return json.loads(state.read_text(record()))["program"]
    except (OSError, ValueError, KeyError):
        return ""


def _end_the_rest() -> None:
    """還在用這份 Python 的程序全部結束（建模、產生聲音、剛好在跑的 hook）：執行中的檔案換不掉、也刪不掉。"""
    if state.IS_WINDOWS and state.packaged():
        state.run_hidden(
            [*winsched.POWERSHELL, "Get-Process python, pythonw, uv -ErrorAction SilentlyContinue | Where-Object {"
             " $_.Id -ne $env:ARG_ME -and $_.Path -and $_.Path.StartsWith($env:ARG_HERE, 'OrdinalIgnoreCase') } | Stop-Process -Force"],
            capture_output=True, env={**os.environ, "ARG_ME": str(os.getpid()), "ARG_HERE": f"{state.venv_python().parent}\\"})


def carry_over() -> None:
    """換成另一份程式時，有兩樣東西本來跟著舊的 repo：結算紀錄複製過來接著記；專案都在 repo 旁邊，記住那個資料夾。
    要在背景服務改成這一份之前做，不然就不知道之前是哪一份了。"""
    before = _program_of(dashboard)
    if not before or before == state.REPO:
        return
    old, new = before / "token_record.md", tokenctl.record_file()
    if old != new and old.is_file() and not new.exists():
        shutil.copyfile(old, new)
    if (before.parent / ".git").is_dir() and not state.codebase_file().exists():  # 工作區的 .git 是檔案，不算
        state.write_atomic(state.codebase_file(), f"{before.parent.parent}\n")


def first_time() -> bool:
    """這台從來沒裝過、也沒跑過，或第一次設定還沒做完。升級、重裝、從 repo 換成安裝檔的都不算，開關要照舊。
    不能看狀態資料夾在不在：App 一打開就會建立它。"""
    if record().exists():
        return False
    if _unfinished().exists():
        return True
    used = any((state.state_dir() / name).exists() for name in ("features.json", "runs.json"))
    return not used and _program_of(dashboard) is None and not install.hooked(Path.home())


def begin() -> None:
    """第一次裝就只開小助手。上次沒做完、再來一次的，開關已經設好了，不再重設。"""
    if first_time() and not (state.state_dir() / "features.json").exists():
        state.write_atomic(_unfinished(), "")
        features.start_fresh()


def set_up() -> list[str]:
    begin()
    carry_over()
    messages = install.link_skills(Path.home())
    messages.append(install.install_settings(Path.home()))
    for result in (backup.install_schedule(), dashboard.install_service()):
        if "失敗" in result:
            raise RuntimeError(result)
        messages.append(result)
    if features.switched_on("avatar_chat"):  # 每次都做：上次可能沒做到這裡，更新時外掛的連結也要跟著換
        messages.append(avatar.apply_chat(True))
    remember()
    return messages


def _leave_nothing() -> None:
    """資料已經被移走的話（App 的「資料也移到資源回收筒」），上面收尾時又會建出狀態資料夾和停止朗讀用的鎖定檔，拿掉。"""
    folder = state.state_dir()
    if all(item.name == speech.LOCK for item in folder.iterdir()):
        state.remove_tree(folder)


def _remove_service(service, args: list[str]) -> None:
    if state.IS_WINDOWS:
        winsched.remove(service.WINDOWS_TASK, args)
    else:
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(service.plist_path())], capture_output=True)
        service.plist_path().unlink(missing_ok=True)


def take_down() -> list[str]:
    """一樣一樣分開拿掉：有一樣沒做成（例如 Claude Code 的設定檔壞了），其他的照樣做完，最後一起說。"""
    home, problems = Path.home(), []

    def attempt(step, *args):
        try:
            return step(*args)
        except Exception as error:
            problems.append(str(error) or repr(error))

    attempt(avatar.apply_chat, False)
    if attempt(install.change_settings, home, install.drop_hooks):
        attempt(credential_guard.close)
    removed = attempt(install.unlink_skills, home)
    if state.IS_WINDOWS:
        attempt(speech.stop)
    for service, args in attempt(_ours) or []:
        attempt(_remove_service, service, args)
    attempt(avatar.forget_login)
    attempt(_end_the_rest)
    ours = _in_use() == str(state.REPO)
    if problems:
        if ours:
            _record("")  # 還是這一份，App 才能再按一次「移除」；版本拿掉，留下來繼續用或重裝同一版時才會重新設定
        raise RuntimeError(f"有些沒有拿掉，其他的都拿掉了。{'；'.join(dict.fromkeys(problems))}")
    if ours:
        record().unlink()
    _leave_nothing()
    return [f"已拿掉 {len(removed)} 個 skill、hook、背景服務和排程。"]


def stop() -> list[str]:
    speech.stop()
    if state.IS_WINDOWS:  # Mac 換掉執行中的檔案沒有問題
        for service, args in _ours():
            winsched.stop(service.WINDOWS_TASK, args)
        _end_the_rest()
    return ["背景程序都停了。"]


COMMANDS = {"install": set_up, "uninstall": take_down, "stop": stop, "claude": lambda: [claude_code.status()], "fresh": lambda: ["yes" if first_time() else "no"]}


def main(argv: list[str]) -> int:
    try:
        print("\n".join(COMMANDS[argv[0]]() if argv and argv[0] in COMMANDS else [__doc__]))
        return 0
    except Exception as error:  # App 只看得到輸出和結束代碼
        state.log_error("app_setup", error)
        print(f"失敗：{error}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
