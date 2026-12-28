"""PowerShell 的拆法。引號、變數、管線都跟 bash 不同，不能用 shlex。

先拆成跟 bash 一樣的記號，再把 PowerShell 的指令換成意思相同的 bash 指令（Get-Content 換成 cat），之後的判斷就是同一套。
只有在 Windows 上用 PowerShell 工具，或指令裡又叫了 powershell、cmd 時才會載入。
"""

from __future__ import annotations

import os
import re

from assistant_speaker_for_c import credential_shell as shell

# 名稱不分大小寫。cmd 的 type、copy、del 剛好也是 PowerShell 的別名。
SAME = {name: to for to, names in {
    "cat": "get-content gc cat type",
    "grep": "select-string sls findstr",
    "cp": "copy-item cpi cp copy xcopy robocopy",
    "mv": "move-item mi mv move rename-item rni ren",
    "rm": "remove-item ri rm rmdir del erase rd",
    "tee": "set-content sc add-content ac clear-content clc out-file tee-object tee new-item ni",
    "ls": "get-childitem gci ls dir get-item gi",
    "cd": "set-location sl cd chdir push-location pushd",
    "eval": "invoke-expression iex",
    # 只看檔名、或只處理前面傳來的東西
    "true": "test-path resolve-path rvpa split-path join-path convert-path write-output echo write write-host get-acl get-itemproperty gp "
            "where-object where ? foreach-object foreach % select-object select sort-object sort measure-object measure group-object out-null "
            "out-string out-default out-host format-table ft format-list fl if elseif switch return param function try catch finally",
}.items() for name in names.split()}
FILES = {"get-childitem", "gci", "ls", "dir", "get-item", "gi"}  # 傳給下一段的是檔案，不是文字
VARIABLE = re.compile(r"(?i)\$(?:\{(?:env:)?(\w+)\}|(?:env:)?(\w+))|%(\w+)%")
STATIC = re.compile(r"(?:\[[\w.\[\]]+\])+::\w+")
ASKS = re.compile(r"(?i)path\]::|::(exists|get\w*time\w*|getattributes)$")  # 只看在不在、只拼路徑
HANDLES = re.compile(r"(?i)\.(open\w*|copyto|moveto|delete|replace)")  # (Get-Item 檔案).OpenText()
WHOLE = 99  # -Recurse：每一層都看


def tokens(command: str) -> list[tuple[bool, str]]:
    """拆成（是不是符號, 文字）。引號沒有成對就拋 ValueError。"""
    text = re.sub(r"<#.*?#>", " ", command.replace("`\r\n", " ").replace("`\n", " "), flags=re.S)
    found: list[tuple[bool, str]] = []
    word: str | None = None
    calls: list[bool] = []  # 每個左括號是不是接在方法名稱後面：[IO.File]::ReadAllText(…) 的參數當成一般的參數
    i = 0

    def end():
        nonlocal word
        if word is not None:
            found.append((False, word))
            word = None

    while i < len(text):
        c = text[i]
        if c == "@" and text[i + 1:i + 2] in ("'", '"') and re.match(r"[ \t]*\r?\n", text[i + 2:]):  # 多行文字
            close = re.compile(r"\n" + text[i + 1] + "@").search(text, i + 2)
            if not close:
                raise ValueError
            word = (word or "") + text[i + 2:close.start()].strip("\r\n")
            i = close.end()
            continue
        if c in "'\"":
            i, piece = i + 1, ""
            while True:
                if i >= len(text):
                    raise ValueError
                if text[i] == c:
                    if text[i + 1:i + 2] != c:
                        break
                    i += 1
                elif text[i] == "`" and c == '"':
                    i += 1
                piece += text[i:i + 1]
                i += 1
            word = (word or "") + piece
        elif c == "`":
            i += 1
            word = (word or "") + text[i:i + 1]
        elif c == "#" and word is None:
            i = (text.find("\n", i) + 1 or len(text) + 1) - 1
            continue
        elif c in " \t\r,":
            end()
        elif c == "(" and word and re.search(r"::\w+$|^\$[\w.:]+\.\w+$", word):
            end()
            calls.append(True)
        elif c == "(" and word == "$" or c == "(" and word == "@":
            word = None
            found.append((True, "("))
            calls.append(False)
        elif c == "@" and text[i + 1:i + 2] == "{":
            pass
        elif c in "(){}" and not (c == "{" and word and word.endswith("$")) and not (c == "}" and word and "${" in word):
            end()
            if c == ")" and calls and calls.pop():
                i += 1
                continue
            if c == "(":
                calls.append(False)
            found.append((True, c))
        elif c in ";|&\n<>":
            if c == ">" and word and re.fullmatch(r"[\d*]", word):  # 2> 的 2
                word = None
            end()
            run = re.compile(r"[;|&\n<>]+").match(text, i)[0]
            if run.startswith(">&"):  # 2>&1：後面的數字不是檔案
                run, extra = "", re.compile(r">&\d?").match(text, i)[0]
                i += len(extra)
                continue
            found.append((True, run))
            i += len(run)
            continue
        else:
            word = (word or "") + c
        i += 1
    end()
    return found


def filler(known: dict):
    """換掉變數。家目錄有好幾種寫法：$HOME、$env:USERPROFILE、%USERPROFILE%。"""
    def value(m):
        name = m[1] or m[2] or m[3]
        if name.lower() in ("home", "userprofile"):
            return shell.home()
        return known.get(name.lower(), os.environ.get(name, m[0]))

    return lambda text: VARIABLE.sub(value, re.sub(r"(?i)\$\((\$(?:env:)?\w+)\)", r"\1", text))  # "$($env:X)\a" 跟 "$env:X\a" 一樣


def assign(look, words: list[str], reads: list[str], writes: list[str], piped, state: dict, depth: int):
    """$f = …、foreach ($f in …)：記住變數是什麼。已經看完的回傳結果，不是的回傳原本的 words。"""
    if words and re.match(r"^\$\w+=.", words[0]):
        words = [*words[0].split("=", 1), *words[1:]]
        words.insert(1, "=")
    if len(words) < 2 or not re.fullmatch(r"\$(?:env:)?\w+", words[0], re.I) or words[1].lower() not in ("=", "+=", "in"):
        return words
    name, rest = re.sub(r"(?i)^\$(?:env:)?", "", words[0]).lower(), words[2:]
    if len(rest) == 1:  # 一個值，不是指令
        state["known"][name] = filler(state["known"])(rest[0])
        return False, shell.is_secret(state["known"][name], state["here"])
    state.pop("made", None)
    hit, listed = look.segment(rest, reads, writes, piped, state, depth) if rest else (False, False)
    state["known"].pop(name, None)
    if made := state.pop("made", ""):
        state["known"][name] = made
        return hit, listed
    if look.flows(listed) if listed else any(shell.is_secret(w, state["here"]) for w in rest):
        state["known"][name] = shell.SECRET_MARK
    return hit, listed


def _options(rest: list[str]) -> list[str]:
    """-Path:x 拆成兩個。"""
    return [part for w in rest for part in (w.split(":", 1) if re.match(r"^-[A-Za-z]+:.", w) else [w])]


def _named(rest: list[str], *names: str) -> tuple[list[str], list[str]]:
    """（這幾個參數的值, 其他沒有名稱的）。參數可以只寫開頭，例如 -Dest。"""
    values, plain, skip = [], [], False
    for i, w in enumerate(rest):
        if skip:
            skip = False
        elif w.startswith("-") and len(w) > 2 and any(name.startswith(w.lower()) for name in names):
            values += rest[i + 1:i + 2]
            skip = True
        elif not w.startswith("-"):
            plain.append(w)
    return values, plain


def _started(rest: list[str]) -> list[list[str]]:
    """Start-Process 執行的是什麼。-ArgumentList 可以是一個一個，也可以是一整串。"""
    words, skip = [], False
    for w in rest:
        if skip:
            skip = False
        elif re.fullmatch(r"(?i)-(verb|windowstyle|workingdirectory|credential|redirectstandard\w+)", w):
            skip = True
        elif not re.fullmatch(r"(?i)-(file\w*|arg\w*|wait|nonewwindow|passthru|loaduserprofile|usenewenvironment)", w):
            words.append(w)
    return [words, [*words[:1], *" ".join(words[1:]).split()]] if words else []


def translate(look, name: str, rest: list[str], piped, state: dict, depth: int) -> tuple:
    """換成意思相同的 bash 指令：（名稱, 參數, 結果）。結果不是 None 就是已經看完了。"""
    here, low = state["here"], name.lower()
    calls = [w for w in (name, *rest) if STATIC.fullmatch(w)]
    if calls or "::" in name:  # [IO.File]::ReadAllText 這種，不管前面接了什麼：'x' + [IO.File]::…、return [IO.File]::…、[Convert]::ToBase64String([IO.File]::…)
        name = next((w for w in calls if re.search(r"(?i)\bio\.|stream", w) and not ASKS.search(w)), calls[0] if calls else name)
        listed = any(shell.is_secret(w, here) for w in rest)
        if ASKS.search(name) or not re.search(r"(?i)\bio\.|stream", name):
            return name, rest, (False, listed)
        return "tee" if re.search(r"(?i)::(write|append|create|delete|move|replace|copy|open)", name) else "cat", [w for w in rest if "::" not in w], None
    if name.startswith(("$", ".", "[", "-")) or shell.is_secret(name, here) \
            or rest and (rest[0].lower() in ("+", "-join", "-replace", "-split") or rest[0].lower() == "-f" and "{" in name):  # 運算式，不是指令
        listed = any(shell.is_secret(w, here) for w in (name, *rest))
        return name, rest, (listed and any(HANDLES.fullmatch(w) for w in rest), listed or piped)
    if low in ("start-process", "saps", "start"):
        return name, rest, (any(shell.opens(w, here, hidden=True) for w in rest) or any(look.segment(inner, [], [], piped, state, depth)[0] for inner in _started(rest)), False)
    to = SAME.get(low)
    if to is None:
        return low if shell.WINDOWS else name, rest, None
    rest = _options(rest)
    flags = {w.lower() for w in rest if w.startswith("-")}
    deep = any("-recurse".startswith(f) and len(f) > 1 for f in flags) or "/s" in {w.lower() for w in rest}
    if low == "join-path":  # 拼出來的路徑要接著往下傳：$p = Join-Path …、gc (Join-Path …)
        named, plain = _named(rest, "-path", "-childpath", "-additionalchildpath")
        state["made"] = "/".join(shell.slashes(w).rstrip("/") for w in [*named, *plain])
        return to, rest, (False, shell.is_secret(state["made"], here))
    if to == "true":
        listed = any(shell.is_secret(w, here) for w in rest)
        return to, rest, (False, ("files" if isinstance(piped, tuple) or piped == "files" else "names") if listed else piped)
    if to == "ls":
        if any(shell.is_secret(w, here) for w in rest):
            return to, rest, (False, "files")
        _, plain = _named(rest, "-filter", "-include", "-exclude")
        if any("*" in w for w in rest) or len(plain) > 1 or flags & {"-filter", "-include"}:
            return to, rest, (False, False)  # 挑過了，而且挑的不是金鑰檔
        return to, rest, (False, ("folder", shell.full(plain[0] if plain else ".", here), WHOLE if deep else 0))
    if to == "grep":
        patterns, plain = _named(rest, "-pattern")
        files, plain = _named(rest, "-path", "-literalpath") if not patterns else (_named(rest, "-path", "-literalpath", "-pattern")[0], plain)
        files = [w for w in [*files, *(plain if patterns else plain[1:])] if w not in patterns]
        taken = piped == "files" or isinstance(piped, tuple)  # git ls-files 傳來的是文字，只是在找檔名
        if any(shell.opens(w, here, hidden=True) for w in files) or taken and look.flows(piped):
            files.append(shell.SECRET_MARK)
        return to, ["-e", "x", *files], None
    if to in ("cat", "rm", "mv", "cp"):
        dest, plain = _named(rest, "-destination", "-newname")
        paths = [*plain, *dest]
        if to != "cat" and deep and any(shell.holds_secret(p) for p in (shell.full(w, here) for w in plain[:1] or ["."]) if os.path.isdir(p)):
            paths.insert(0, shell.SECRET_MARK)
        if piped and look.flows(piped) or any(shell.opens(w, here, hidden=True) for w in plain):
            paths.insert(0, shell.SECRET_MARK)
        return to, paths, None
    if to == "tee":  # 第二個是要寫進去的文字，不是檔案
        named, plain = _named(rest, "-path", "-literalpath", "-filepath")
        _, plain = _named([w for w in rest if w not in named], "-value", "-encoding", "-itemtype", "-type", "-name")
        return to, named or plain[:1], None
    return to, rest, None
