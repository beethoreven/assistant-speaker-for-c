"""金鑰檔防護：Claude 可以找金鑰和密碼檔（檔名、看在不在、哪裡提到），使用者沒有要求就不能打開、帶走、修改。

由 hook-scripts/credential_hook.py 在每個動作之前呼叫 decide()。hook 寫在 Claude Code 的全域設定檔裡就是開著，拿掉就是關著。
要防的是順手去讀，或被擋之後換個寫法再試；存心繞過的程式擋不完，它跟使用者是同一個帳號。

- 打開金鑰檔：直接擋下，不問使用者，不然工作會停在那裡等他。
- 使用者暫時開放的期間：主對話每次問他，子代理一律擋。到期時間存成檔案，只在要擋的那一刻才讀。
- 關掉和開放只有使用者能做，所以會讓防護失效的動作也擋：改設定檔、改到期時間、改這幾支程式。
- 檢查自己出錯時問使用者，不放行。被擋的指令和檔名都不寫進紀錄。

這裡只用標準函式庫，也不在開頭載入其他模組：每個動作都要等它跑完。
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import time

from assistant_speaker_for_c import credential_shell as shell

KEY = "auto_block_credential"
SKILL = "auto-block-credential"
MARKER = "hook-scripts/credential_hook.py"
LONGEST = 24 * 3600
TIMER = "assistant-speaker-for-c_key_files_open"

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__))).replace("\\", "/")

SHELL_TOOLS = {"Bash", "PowerShell"}
FILE_TOOLS = {"Read", "Edit", "MultiEdit", "Write", "NotebookEdit", "Grep"}
WRITING_TOOLS = {"Edit", "MultiEdit", "Write", "NotebookEdit"}
# 其他工具（終端機面板、傳檔案、發布檔案等）只看放指令和路徑的欄位，不看文章內容。
PATH_FIELDS = {"command", "file_path", "notebook_path", "path", "paths", "file", "files", "glob", "uri", "url",
               "filepath", "filePath", "filename", "source", "src", "destination", "dest", "dst", "target"}
# 有這些欄位就是在寫檔
WRITTEN_FIELDS = {"content", "contents", "text", "data", "body", "new_string", "new_str", "new_text", "edits", "patch", "diff", "destination", "dest", "dst", "target"}

BLOCKED = ("已擋下，沒有詢問使用者。規則：金鑰和密碼檔可以找（看在不在、檔名、路徑），使用者沒有要求就不可以打開、帶走或修改。"
           "不要換寫法再試，也不要停下來等使用者。先用別的方式：看程式讀取環境變數的地方和範例檔，搜尋用 git grep 或 grep -l，專案副本用 git clone。"
           "真的少了它就做不了的那一步先跳過，其他照做；全部做完後，在最後的回覆列出因為這樣沒做的是哪一步、有什麼影響、怎麼單獨重做。"
           f"使用者明確要求讀的時候，請他自己輸入 /{SKILL} open 60（數字是分鐘，也可以寫 2h），或在語音助教的總覽頁按「暫時開放」。這個只有使用者能用。")
SUBAGENT = ("子代理不能碰金鑰或密碼檔，也不要換寫法再試。要知道用到哪些密鑰，看程式讀取環境變數的地方和範例檔，只取名稱；"
            "專案副本用 git clone 做，搜尋用 git grep；本機測試要的環境變數用假的值，直接寫在指令前面。"
            "真的需要它才能回答的，跳過並寫「沒查」。")
BY_USER = f"金鑰檔防護只有你能關：在語音助教的總覽頁按，或自己輸入 /{SKILL} off。"
TURNED_ON = "已經開著的對話如果沒有生效，重開一次。"
LOCKED = {
    "settings": "這個指令會寫到 Claude Code 的設定檔，看不出寫完之後金鑰檔防護還在不在。請改用 Edit 或 Write 改，防護還在就會放行。",
    "hook": "這樣改，金鑰檔防護會從 Claude Code 的設定檔裡消失或失效。其他設定可以改，跟防護有關的那一段（PreToolUse 裡的 credential_hook.py）要照原樣留著，也不要加 disableAllHooks。",
    "broken": "這樣改完，Claude Code 的設定檔就不是正確的 JSON，所有 hook 都會失效，包括金鑰檔防護。請改好再寫。",
    "program": "這是正在使用的金鑰檔防護，不能由 Claude 修改或移除。",
    "folders": "這是使用者自己列的金鑰資料夾清單，只有他能改。需要改的話，請他自己打開那個檔案。",
    "switch": f"關掉或暫時開放金鑰檔防護，只有使用者能做：請他自己在語音助教的總覽頁按，或輸入 /{SKILL}。不要換寫法再試。",
}


# ---- 開放到幾點 ----

def timer_file() -> str:
    return os.path.join(os.path.expanduser("~"), ".claude", TIMER)


def open_until() -> float:
    """暫時開放到什麼時候；沒有開放是 0。讀不到、內容壞掉、時間不合理，都當成沒有開放。"""
    try:
        with open(timer_file(), encoding="utf-8") as file:
            until = float(file.read().strip())
    except (OSError, ValueError):
        return 0
    return until if time.time() < until <= time.time() + LONGEST else 0


def seconds(text: str) -> int:
    """「90」是分鐘，「2h」是小時。看不懂或超過 24 小時是 0。"""
    found = re.fullmatch(r"(\d{1,6})(m|h)?", text.strip().lower())
    value = int(found[1]) * (3600 if found[2] == "h" else 60) if found else 0
    return value if value <= LONGEST else 0


def open_for(duration: int) -> None:
    from assistant_speaker_for_c import state

    path = state.Path(timer_file())
    path.parent.mkdir(parents=True, exist_ok=True)
    state.write_atomic(path, str(time.time() + duration - 1))


def close() -> None:
    try:
        os.remove(timer_file())
    except FileNotFoundError:
        pass


# ---- 不能由 Claude 做的事 ----

def _low(path: str) -> str:
    return path.replace("\\", "/").casefold()


def _mentions(place: str, text: str, after: str = r"(?![\w.-])") -> bool:
    """文字裡有沒有寫到這個資料夾。Git Bash 的 /c/x 就是 C:/x；名稱只有開頭一樣的隔壁資料夾不算。"""
    low = _low(re.sub(r"(?i)~(?=[/\\])|\$\{?(?:env:)?(?:HOME|USERPROFILE)\b\}?|%USERPROFILE%", lambda _: shell.home(), text))
    if shell.WINDOWS:
        low = re.sub(r"(?<![\w.:/])/([a-z])(?=/)", r"\1:", low)
    return re.search(re.escape(_low(place)) + after, low) is not None


def _settings() -> str:
    return f"{shell.home()}/.claude/settings.json"


def _program(path: str) -> bool:
    """正在用的那一份防護程式。裝好的 App 裡全部都算；從 repo 執行的只算這幾個檔案。別的地方的副本不算。"""
    root = _low(ROOT)
    if not path.startswith(root + "/"):
        return False
    inside = path[len(root) + 1:]
    return os.path.isfile(f"{ROOT}/build.json") or inside == MARKER or re.fullmatch(r"assistant_speaker_for_c/credential\w*\.py", inside) is not None


def _kind(path: str, whole: bool) -> str:
    """指令要改的是不是不能改的檔案。whole：刪掉或搬走，連它底下的都算。"""
    for one in dict.fromkeys((_low(path), _low(path if shell.elsewhere(path) else os.path.realpath(path)))):
        if re.search(r"/\.claude/settings(\.local)?\.json$", one):
            return "settings"
        if one.endswith(f"/.claude/{TIMER}"):
            return "switch"
        if one == _low(shell.folders_file()):
            return "folders"
        if _program(one):
            return "program"
        kept = {_low(_settings()): "settings", _low(f"{ROOT}/{MARKER}"): "program", _low(shell.folders_file()): "folders"}
        for file, kind in kept.items() if whole else ():
            if file.startswith(one.rstrip("/") + "/"):
                return kind
        if "*" in one or "?" in one:
            kept[_low(timer_file())] = "switch"
            for file, kind in kept.items():
                if _matches(file, one, whole):
                    return kind
    return ""


def _matches(file: str, pattern: str, whole: bool) -> bool:
    """萬用字元對不對得上，一層一層比：* 不會跨過斜線，** 才會。whole：對上它的上層資料夾也算。"""
    from fnmatch import fnmatchcase

    if "**" in pattern:
        return fnmatchcase(file, pattern)
    parts, wanted = file.split("/"), pattern.split("/")
    return (len(wanted) <= len(parts) if whole else len(wanted) == len(parts)) and all(map(fnmatchcase, parts, wanted))


_SWITCH = re.compile(rf"credentialctl(?:\.py)?[\"']?\s+[\"']?(?:--)?(?:open|off)\b|{SKILL}[\"'\s]+(?:--)?(?:open|off)\b", re.I)
_SWITCH_CODE = re.compile(r"credential(?:ctl|_guard)\b[\s\S]{0,2000}\b(?:open_for|off|main)\b|\b(?:switch_guard|guard_hook|drop_hooks)\b")


_CTL = re.compile(r"(?i)(^|[./\\])credentialctl(\.py)?$")
_LOOKERS = shell.NAME_ONLY | shell.SEARCHERS | {"git", "gh", "glab", "cat", "head", "tail", "less", "more", "diff", "wc"}  # 只是提到或看那支程式
_RUNNERS = shell.SHELLS | shell.INTERPRETERS | {"source", ".", "py"}


def _switching(after: list[str]) -> str:
    """開關程式後面的參數。Claude 可以查狀態、提早結束開放、打開；其他的，包括看不出是什麼的，都不行。"""
    return "" if not after or after[0].lower() in ("status", "close", "on") else "switch"


def _runs(name: str, rest: list[str], here: str) -> str:
    """執行開關程式、請另一個 Claude 代替使用者輸入、移除語音助教。"""
    words = [w.lower() for w in rest]
    if _CTL.search(name):
        return _switching(rest)
    if name not in _LOOKERS:  # bash credentialctl off、source …、xargs …
        at = next((i for i, w in enumerate(rest) if _CTL.search(w)), None)
        if at is not None and name in _RUNNERS:
            return _switching(rest[at + 1:])
        if at is not None and {"open", "off", shell.STDIN_MARK} & set(words[at + 1:]) or name != "claude" and any(" " in w and _SWITCH.search(w) for w in rest):
            return "switch"
    if name == "claude":
        return "switch" if any(_SWITCH.search(w) for w in rest) or SKILL in " ".join(words) and {"open", "off"} & set(words) else ""
    if name in _RUNNERS and any(re.search(r"(^|[./\\])app_setup(\.py)?$", w) for w in words) and "uninstall" in words:
        return "program" if _mentions(ROOT, " ".join([here, *rest])) else ""
    return ""


# 程式裡的設定檔路徑：整個字串就是它，或一段一段接起來（home / ".claude" / "settings.json"）。文章裡提到的不算
_QUOTED = re.compile(r"""["'`][^"'`\s]{0,300}\.claude[/\\]{1,2}settings(\.local)?\.json["'`]""")
_JOINED = (re.compile(r"""["'`/]\.claude["'`]"""), re.compile(r"""["'`]settings(\.local)?\.json["'`]"""))


def _said(text: str, code: bool) -> str:
    """拆不開的指令，和直接寫在指令裡的程式。"""
    if _SWITCH.search(text) or _SWITCH_CODE.search(text) or TIMER in text:
        return "switch"
    if (_QUOTED.search(text) or all(one.search(text) for one in _JOINED)) if code else re.search(r"settings(\.local)?\.json", text) and ".claude" in text:
        return "settings"
    if os.path.basename(shell.folders_file()) in text:
        return "folders"
    return "program" if _mentions(ROOT, text) and re.search(r"credential_|uninstall|rmtree", text) else ""


def _guard_hooks(settings) -> list[str]:
    """設定檔裡的防護 hook，連同它的條件，寫成可以比對的樣子。"""
    entries = (settings.get("hooks") or {}).get("PreToolUse") if isinstance(settings, dict) and isinstance(settings.get("hooks") or {}, dict) else None
    return [json.dumps([entry.get("matcher"), hook], sort_keys=True) for entry in entries if isinstance(entry, dict) and isinstance(entry.get("hooks"), list)
            for hook in entry["hooks"] if isinstance(hook, dict) and MARKER in str(hook.get("command"))] if isinstance(entries, list) else []


def _edited(tool: str, inp: dict, text: str) -> str | None:
    """改完會是什麼樣子；對不上原文、工具自己就會失敗的是 None。"""
    if tool == "Write":
        return str(inp.get("content", ""))
    for edit in inp.get("edits") or [inp]:
        old, new = str(edit.get("old_string", "")), str(edit.get("new_string", ""))
        if not old:
            text = new
        elif old not in text:
            return None
        else:
            text = text.replace(old, new) if edit.get("replace_all") else text.replace(old, new, 1)
    return text


def _settings_edit(tool: str, inp: dict, path: str) -> str:
    """用檔案工具改設定檔：改完防護還在就放行。"""
    try:
        with open(path, encoding="utf-8-sig") as file:
            before = file.read()
    except FileNotFoundError:
        before = ""
    after = _edited(tool, inp, before)
    if after is None:
        return ""
    own = _low(os.path.realpath(path)) == _low(os.path.realpath(_settings()))
    try:
        new = json.loads(after.removeprefix("\ufeff"))
    except ValueError:
        return "broken" if own else ""  # 專案的設定檔壞掉，只有它自己的設定失效
    try:
        old = _guard_hooks(json.loads(before)) if before else []
    except ValueError:
        old = []
    left = _guard_hooks(new)
    return "hook" if isinstance(new, dict) and new.get("disableAllHooks") or any(hook not in left for hook in old) else ""


def _fields(value, key=""):
    """工具的每一個文字欄位：（欄位名稱, 內容）。"""
    if isinstance(value, dict):
        for name, inner in value.items():
            yield from _fields(inner, name)
    elif isinstance(value, (list, tuple)):
        for inner in value:
            yield from _fields(inner, key)
    else:
        yield key, value


def _placed(inp: dict, here: str) -> str:
    """其他工具（例如 MCP 的寫檔工具）的路徑是不是不能改的檔案。設定檔只是讀的話不擋。"""
    fields = list(_fields(inp))
    writes = any(key in WRITTEN_FIELDS for key, _ in fields) or "edits" in inp
    kinds = [_kind(shell.full(value, here), False) for key, value in fields if key in PATH_FIELDS - {"command"} and isinstance(value, str) and value and len(value) < 4000]
    return next((kind for kind in kinds if kind and (writes or kind != "settings")), "")


def _any_shell(look: shell.Look, tool: str, command: str, here: str) -> bool:
    """用那個工具的 shell 來拆。其他工具（例如終端機面板）沒有寫是哪一種，在 Windows 上是 PowerShell。"""
    return (look.powershell if tool == "PowerShell" or tool != "Bash" and shell.WINDOWS else look.bash)(command, here)


def _locked(tool: str, inp: dict, commands: list[str], here: str) -> str:
    if tool in WRITING_TOOLS:
        path = shell.full(str(inp.get("file_path") or inp.get("notebook_path") or ""), here)
        kind = _kind(path, False)
        return _settings_edit(tool, inp, path) if kind == "settings" else kind
    if tool not in SHELL_TOOLS | FILE_TOOLS and (kind := _placed(inp, here)):
        return kind
    for command in commands:
        if re.search(r"(?i)app_setup(\.py)?\W+uninstall\b", command) and _mentions(ROOT, command) \
                or re.search(r"(?i)unins\d{3}\.exe", command) and _mentions(os.path.dirname(ROOT), command, r"/?(unins|[\"'\s;&|)]|$)"):
            return "program"
        if "claude" in command and _SWITCH.search(command) and re.search(r"(^|[|;&(\s/\\])claude(\.exe|\.cmd)?[\"']?\s+(-|[\"'])", command):
            return "switch"  # echo '/… open 60' | claude -p
        look = shell.Changes(_kind, _runs, _said)
        if _any_shell(look, tool, command, here):
            return look.found
    return ""


# ---- 打開金鑰檔 ----

def _values(value, wanted=False, commands=False):
    if isinstance(value, dict):
        for key, inner in value.items():
            if (key == "command") == commands:
                yield from _values(inner, key in PATH_FIELDS, commands)
            elif isinstance(inner, (dict, list, tuple)):
                yield from _values(inner, False, commands)
    elif isinstance(value, (list, tuple)):
        for inner in value:
            yield from _values(inner, wanted or (isinstance(inner, dict) and not commands), commands)
    elif wanted and isinstance(value, str):
        yield value


def _paths(tool: str, inp: dict) -> list[str]:
    if tool in SHELL_TOOLS or tool in ("Glob", "LS"):  # 只列檔名
        return []
    if tool == "Grep" and inp.get("output_mode") != "content":
        return [str(inp.get("path") or "")]
    if tool in FILE_TOOLS:
        return [str(inp.get(key) or "") for key in ("file_path", "notebook_path", "path", "glob")]
    return list(_values(inp))


def _opened(tool: str, paths: list[str], commands: list[str], here: str) -> str:
    """建置（flutter build、gradlew）由工具自己讀檔，指令裡沒有這些檔名，不受影響。"""
    if any(path and (shell.SECRET_FILE.search(path) or shell.is_secret(path, here)) for path in paths):
        return "這個動作會打開或改到金鑰或密碼檔，內容可能會進到對話紀錄裡。"
    if any(_any_shell(shell.Reads(), tool, c, here) for c in commands):
        return "這個指令會打開、帶走或改到金鑰或密碼檔，或是把登入憑證印出來，內容可能會進到對話紀錄裡。"
    return ""


def decide(data: dict) -> tuple[str, str] | None:
    """放行是 None，不然是（"deny" 或 "ask", 原因）。"""
    shell.forget()
    tool, inp, agent = str(data.get("tool_name") or ""), data.get("tool_input") or {}, bool(data.get("agent_id"))
    try:
        here = str(data.get("cwd") or os.getcwd()).replace("\\", "/")
        commands = [str(inp.get("command") or "")] if tool in SHELL_TOOLS else [] if tool in FILE_TOOLS else list(_values(inp, commands=True))
        if locked := _locked(tool, inp, commands, here):
            return "deny", LOCKED[locked]
        opened = _opened(tool, _paths(tool, inp), commands, here)
    except Exception as error:  # 不能放行。只說是哪一種錯，錯誤的內容可能帶著指令
        if agent:
            return "deny", SUBAGENT
        return "ask", f"金鑰檔防護檢查時出錯（{type(error).__name__}），沒辦法確認這個動作安不安全，要你同意才會執行。"
    if not opened:
        return None
    if agent:
        return "deny", SUBAGENT
    return ("ask", opened + "要你同意才會執行。") if open_until() else ("deny", opened + BLOCKED)
