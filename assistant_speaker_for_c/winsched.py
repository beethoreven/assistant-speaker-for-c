"""Windows 工作排程器：每日備份、登入時啟動儀表板（Mac 那邊是 launchd）。

用 PowerShell 的 ScheduledTasks 模組建立工作，因為 schtasks.exe 不能設定「起始位置」，
而程式要在 repo 資料夾執行才找得到 assistant_speaker_for_c。執行的是 venv 的 pythonw.exe：
不跳黑視窗，有簽章，也不在 AppData\\Local 底下（有些防毒軟體會攔下從那裡執行的程式）。
"""

from __future__ import annotations

import base64
import os
import subprocess
from pathlib import Path

from assistant_speaker_for_c import state

POWERSHELL = [state.system_tool("powershell"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command"]


def _split(name: str) -> tuple[str, str]:
    folder, _, task = name.rpartition("\\")
    return "\\" + (folder + "\\" if folder else ""), task


def _run(script: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    if state.isolated():  # 工作的名稱是固定的：從測試或開發環境動到，就是動到真正在用的那兩個
        return subprocess.CompletedProcess([], 0, "", "")
    # 參數一律從環境變數傳，不拼進 PowerShell 指令，路徑有空白或引號也不會壞。
    # Windows PowerShell 5.1 輸出到管線時用主控台的字碼頁（台灣是 cp950），用 "oem" 解碼中文錯誤訊息才不會亂碼。
    return state.run_hidden(
        [*POWERSHELL, script], capture_output=True, text=True, encoding="oem", errors="replace",
        env={**os.environ, **env},
    )


def exists(name: str) -> bool:
    path, task = _split(name)
    result = _run(
        "if (Get-ScheduledTask -TaskPath $env:ARG_PATH -TaskName $env:ARG_TASK -ErrorAction SilentlyContinue) { 'yes' }",
        {"ARG_PATH": path, "ARG_TASK": task},
    )
    return result.stdout.strip() == "yes"


def folder(name: str) -> Path | None:
    """這個工作在哪個資料夾執行，也就是目前用的是哪一份程式；沒有這個工作就是 None。"""
    path, task = _split(name)
    # 路徑可能有中文：轉成 base64 再輸出，不受主控台字碼頁影響
    result = _run(
        "$t = Get-ScheduledTask -TaskPath $env:ARG_PATH -TaskName $env:ARG_TASK -ErrorAction SilentlyContinue;"
        "if ($t) { [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([string]$t.Actions[0].WorkingDirectory)) }",
        {"ARG_PATH": path, "ARG_TASK": task},
    )
    where = base64.b64decode(result.stdout.strip()).decode("utf-8")
    return Path(where) if where else None


# 停掉工作不一定停得掉它開出來的 pythonw：照參數找出舊的程序結束掉。venv 的 pythonw 是啟動器，
# 真正跑的是它的子程序（指令列裡是 uv 的 Python 路徑、沒有 repo 路徑），所以只比對參數，兩個都停。
_STOP = [
    "Stop-ScheduledTask -TaskPath $env:ARG_PATH -TaskName $env:ARG_TASK -ErrorAction SilentlyContinue",
    "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe'\" | Where-Object { $_.CommandLine -like ('*' + $env:ARG_ARGS) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }",
]


def stop(name: str, args: list[str]) -> None:
    """停掉正在跑的那個，工作還留著（下次登入或時間到照樣會跑）。沒有在跑就不做事。"""
    path, task = _split(name)
    _run(";".join(_STOP), {"ARG_PATH": path, "ARG_TASK": task, "ARG_ARGS": subprocess.list2cmdline(args)})


def remove(name: str, args: list[str]) -> None:
    """停掉並刪掉一個工作，放工作的資料夾空了也刪掉。沒有這個工作就不做事；刪不掉會拋 RuntimeError。"""
    path, task = _split(name)
    result = _run(";".join([
        "$ErrorActionPreference = 'Stop'",
        *_STOP,
        "$t = Get-ScheduledTask -TaskPath $env:ARG_PATH -TaskName $env:ARG_TASK -ErrorAction SilentlyContinue",
        "if ($t) { $t | Unregister-ScheduledTask -Confirm:$false }",
        "$s = New-Object -ComObject Schedule.Service; $s.Connect()",
        "try { $s.GetFolder('\\').DeleteFolder($env:ARG_PATH.Trim('\\'), 0) } catch {}",  # 裡面還有別的工作就刪不掉，留著
        "exit 0",  # 不寫的話，上面刪不掉資料夾也會變成結束代碼 1；真的出錯時不會走到這裡
    ]), {"ARG_PATH": path, "ARG_TASK": task, "ARG_ARGS": subprocess.list2cmdline(args)})
    if result.returncode != 0:
        raise RuntimeError(f"排程刪除失敗：{(result.stderr or result.stdout).strip()[:300]}")


def install(name: str, args: list[str], *, done: str, daily_at: str | None = None, at_logon: bool = False,
            keep_running: bool = False, restart: bool = False) -> str:
    """建立（或覆蓋）一個工作：daily_at="12:00" 每天定時，或 at_logon 登入時啟動。
    keep_running：常駐的服務（儀表板），不設執行時間上限；啟動失敗時每分鐘重試。
    （程式自己結束不會被重啟，要到下次登入才會再啟動。）
    restart：重新安裝時先停掉正在跑的那個再啟動，才會跑到新的程式碼。"""
    path, task = _split(name)
    trigger = (
        "$t = New-ScheduledTaskTrigger -Daily -At $env:ARG_AT" if daily_at
        else "$t = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME"
    )
    settings = (
        "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
        + ("-ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew"
           if keep_running else "-ExecutionTimeLimit (New-TimeSpan -Hours 2)")
    )
    script = ";".join([
        "$ErrorActionPreference = 'Stop'",
        *(_STOP if restart else []),
        "$a = New-ScheduledTaskAction -Execute $env:ARG_EXE -Argument $env:ARG_ARGS -WorkingDirectory $env:ARG_CWD",
        trigger,
        settings,
        "$p = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited",
        "Register-ScheduledTask -TaskPath $env:ARG_PATH -TaskName $env:ARG_TASK -Action $a -Trigger $t -Settings $s -Principal $p -Force | Out-Null",
    ] + (["Start-ScheduledTask -TaskPath $env:ARG_PATH -TaskName $env:ARG_TASK"] if at_logon else []))
    result = _run(script, {
        "ARG_PATH": path, "ARG_TASK": task, "ARG_AT": daily_at or "",
        "ARG_EXE": str(state.venv_python(windowed=True)),
        "ARG_ARGS": subprocess.list2cmdline(args),
        "ARG_CWD": str(state.REPO),
    })
    if result.returncode != 0:
        return f"排程建立失敗：{(result.stderr or result.stdout).strip()[:300]}"
    return done
