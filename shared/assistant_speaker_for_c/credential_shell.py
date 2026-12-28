"""看一個指令會不會打開金鑰檔，會不會改到防護自己。只用標準函式庫：每個動作之前都會跑一次。

看的是「誰拿到那個檔名」：ls、find、搜尋的關鍵字、提交訊息放行；cat、grep 的檔案參數、cp 這些不放行。
只比對檔名和指令的寫法，不執行指令，也不讀檔案內容。

bash 和 PowerShell 的拆法不同（PowerShell 的在 credential_powershell.py），拆成一段一段之後，判斷是同一套：
Reads 看有沒有打開金鑰檔，Changes 看有沒有改到不能改的檔案。
"""

from __future__ import annotations

import glob
import os
import posixpath
import re
import shlex
import time

WINDOWS = os.name == "nt"

# ---- 哪些檔案是金鑰檔 ----

# 檔名後面要接著結尾或 shell 會用到的符號（包含 * ? 這些萬用字元）：程式裡的 entry.key、os.environ 之類不算。
_END = r"(?=$|[\s'\";|&()<>*?\[\]{}\\,`:#$])"
_NOT_SAMPLE = r"(?!(?:example|sample|template)\b)"
_NO_SAMPLE_IN = r"(?![^\s/]{0,200}(?:example|sample|template))"  # 比對都有長度上限：超過 hook 的時限就等於沒有檢查
# 拆不開的指令，用這個比對整段文字。
SECRET_FILE = re.compile(
    r"(?i)(key\.properties"
    r"|\.(jks|keystore|p12|pfx|pem|p8)" + _END +
    r"|(^|[\s/\\'\"=:<>({\[,;|&@])\.env(rc\b|[-_]" + _NOT_SAMPLE + r"\w|\." + _NOT_SAMPLE + r"[\w*?\[{$-]|" + _END + r")"
    r"|[/\\][\w.-]+\.env" + _END +
    r"|google-services\.json|service[-_]?account[^\s/]{0,200}\.json"
    r"|\bid_(?:rsa|dsa|ecdsa|ed25519)[\w-]*(?!\.pub\b)(?![\w-])"
    r"|\.git-credentials\b|\.netrc\b|\bgh[/\\]hosts\.ya?ml"
    r"|client_secret" + _NO_SAMPLE_IN + r"[^\s/]{0,200}\.json|application_default_credentials\.json"
    r"|(^|[\s/\\'\"=:])\.?credentials\.json" + _END + r")")

# 單一檔名（不含資料夾）。整個資料夾搜尋或複製時，也用它看裡面有什麼。
ENV_NAME = re.compile(r"(?i)^(\.env(rc|\*.*|[-_.]" + _NOT_SAMPLE + r".*)?|(?!process\.|meta\.)[\w-]+\.env)$")
SECRET_NAME = re.compile(
    r"(?i)^(key\.properties|.*\.(jks|keystore|p12|pfx|pem|p8)|google-services\.json"
    r"|service[-_]?account" + _NO_SAMPLE_IN + r".*\.json|id_(rsa|dsa|ecdsa|ed25519)[\w-]*|id_[*?]+"
    r"|\.git-credentials|\.netrc|client_secret" + _NO_SAMPLE_IN + r".*\.json"
    r"|application_default_credentials\.json|\.?credentials\.json)$")
# 專案資料夾裡常見、但不是真的機密或名稱太普通的，不拿來擋整個資料夾的動作。
FOLDER_IGNORES = re.compile(r"(?i)^(google-services\.json|\.?credentials\.json|.*\.(jks|keystore|p12|pfx))$")
SSH_PUBLIC = re.compile(r"(?i)^(.*\.pub|config|known_hosts.*|authorized_keys)$")
SKIPPED_FOLDERS = {"node_modules", ".git", ".venv", "venv", "dist", "build", "__pycache__"}
MOST_FOLDERS = 2000
MOST_SECONDS = 5  # 一個動作最多花多久看資料夾裡有什麼：硬碟慢、網路磁碟連不上時，超過 hook 的時限就等於沒有檢查

# ---- 指令 ----

SHELL_MARKS = ";()<>|&\n`"
SECRET_MARK = "\0secret"  # 代表「前面找到的那個金鑰檔」，例如 $(find -name .env) 的結果
STDIN_MARK = "\0stdin"  # xargs 從前面接來的參數，看不出是什麼
PREFIXES = {"do", "then", "else", "if", "elif", "while", "until", "!", "{", "}", "time", "sudo", "command", "nohup", "env", "exec"}
NAME_ONLY = {"ls", "stat", "test", "[", "[[", "echo", "printf", "du", "basename", "dirname", "realpath", "readlink", "tree",
             "fd", "locate", "mdfind", "which", "cd", "pwd", "true", "false", "export", "set", "unset", "sort", "uniq", "wc -l"}
SEARCHERS = {"grep", "egrep", "fgrep", "rg", "sed", "awk", "gawk", "jq"}
SKIP_NEXT = {"-e", "--regexp", "-A", "-B", "-C", "-m", "-g", "--glob", "--include", "--exclude", "--exclude-dir", "-t", "--type"}
TEXT_OPTIONS = {"--body", "-b", "--title", "-t", "--notes", "-n", "--message", "-m", "--subject", "--description", "-d"}
INTERPRETERS = {"python", "python3", "pythonw", "py", "node", "ruby", "perl", "osascript", "deno", "bun"}
CODE_OPTIONS = {"-c", "-e", "-p", "-pe", "-ne", "--eval", "--print"}
SHELLS = {"bash", "sh", "zsh", "eval", "ssh"}
RUN_FILE = {"bash", "sh", "zsh", "source", "."}  # 後面接一個檔案，就是執行那個檔案
POWERSHELLS = {"powershell", "pwsh", "cmd"}
GIT_NAME_ONLY = {"ls-files", "ls-tree", "check-ignore", "status", "commit", "rev-list", "rev-parse", "config", "push", "pull",
                 "fetch", "tag", "branch", "clone", "remote", "log"}
CODE_READS = re.compile(r"open\(|read_text|read_bytes|readFile|createReadStream|dotenv|File\.read|IO\.read"
                        r"|subprocess|os\.system|popen|exec(?:File)?Sync|shutil|system\(|slurp")
CODE_WRITES = re.compile(r"open\([^)]{0,300},\s*(?:mode\s*=\s*)?['\"][rb]*[wax+]|\.write|write_(?:text|bytes)|writeFile|appendFile|json\.dump\(|WriteAll"
                         r"|os\.(?:replace|rename|remove|truncate)|\.rename\(|unlink|rmtree|rmSync|shutil\.(?:copy|move)|copyFile|chmod"
                         r"|subprocess|os\.system|popen|exec(?:File)?Sync|system\(|open_for\(|credentialctl|switch_guard|guard_hook|drop_hooks")
HEREDOC = re.compile(r"(?<!<)<<-?\s*(['\"]?)(\w+)\1([^\n]{0,2000})\n(.*?)(?:\n\s*\2[ \t]*(?=\n|\)|$)|\Z)", re.S)
VARIABLE = re.compile(r"\$(?:\{(\w+)\}|(\w+))")


def home() -> str:
    return os.path.expanduser("~").replace("\\", "/")


def program_name(word: str) -> str:
    """python.exe、python3.14 都是 python。"""
    return re.sub(r"(?i)\.(exe|cmd|bat)$", "", re.sub(r"(?i)^(pythonw?)[\d.]+(?=$|\.exe$)", r"\1", word))


def slashes(text: str) -> str:
    """反斜線路徑換成正斜線。\\. 開頭的是搜尋用的寫法（\\.env$），不是路徑。"""
    return text if text.startswith("\\.") else text.replace("\\", "/")


def full(part: str, here: str) -> str:
    """完整路徑，一律用正斜線。Windows 的 C:\\x、Git Bash 的 /c/x 都換成 C:/x。"""
    if WINDOWS:
        part = re.sub(r"^/([A-Za-z])(?=/|$)", r"\1:", slashes(part))
        here = re.sub(r"^/([A-Za-z])(?=/|$)", r"\1:", here.replace("\\", "/"))
    if part == "~" or part.startswith("~/"):
        part = home() + part[1:]
    return posixpath.normpath(part if re.match(r"[A-Za-z]:", part) else posixpath.join(here, part))


_own: list[str] | None = None
_until = float("inf")


def folders_file() -> str:
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(home(), ".config"), "assistant-speaker-for-c", "secret-folders.txt")


def forget() -> None:
    """新的一個動作：重新讀使用者列的資料夾，重新算時間。"""
    global _own, _until
    _own, _until = None, time.monotonic() + MOST_SECONDS


def own_folders() -> list[str]:
    """使用者自己放金鑰的資料夾：裡面的檔案可以列，不能打開。secret-folders.txt 一行一個，# 開頭是註解；沒有這個檔就是沒有。"""
    global _own
    if _own is None:
        try:
            with open(folders_file(), encoding="utf-8-sig") as file:
                lines = [line.strip() for line in file]
        except FileNotFoundError:
            lines = []
        _own = [full(line, home()).casefold() for line in lines if line and not line.startswith("#")]
    return _own


def commands_in(text: str) -> list[str]:
    """寫在裡面、會先執行的指令：$(…) 和 `…`。"""
    start, end = text.find("$("), text.rfind(")")
    found = [text[start + 2:end]] if 0 <= start < end else []
    parts = (text[:start] + text[end + 1:] if found else text).split("`")
    return found + parts[1:len(parts) - 1:2]


def elsewhere(path: str) -> bool:
    """網路上的位置（//主機/資料夾）只比對文字：在 Windows 上去看它，會真的連到那台主機，連不到時每個要等一秒以上。"""
    return WINDOWS and path.startswith("//")


def is_secret(token: str, here: str) -> bool:
    """這個參數是不是指向金鑰檔。"""
    if SECRET_MARK in token:
        return True
    if token.startswith(("!", ":!", ":(exclude)", "--exclude", "--ignore")):
        return False
    parts = {token, token.split("=", 1)[-1]}
    if not re.match(r"[A-Za-z]:[\\/]", token):
        parts.add(token.rsplit(":", 1)[-1])  # git 的 HEAD:檔案、scp 的 主機:檔案
    for part in parts:
        path = full(part.lstrip("@"), here) if part else ""
        folder, name = posixpath.split(path)
        if not part or not name:
            continue
        if ENV_NAME.match(name) or SECRET_NAME.match(name) or path.casefold().endswith(("/gh/hosts.yml", "/gh/hosts.yaml")):
            return True
        low = path.casefold()  # Mac 和 Windows 的檔名都不分大小寫
        if low == home().casefold() + "/.ssh" or any((low + "/").startswith(one + "/") for one in own_folders()):
            return True
        if posixpath.basename(folder).casefold() == ".ssh" and not SSH_PUBLIC.match(name):
            return True
    return False


def opens(token: str, here: str, hidden: bool = False) -> bool:
    """會打開檔案的指令拿到的參數：萬用字元也展開來看。hidden：* 也包含 . 開頭的檔案（PowerShell）。"""
    if token.startswith("-") and "=" not in token:
        return False
    if is_secret(token, here):
        return True
    if any(c in token for c in "*?[") and not token.endswith("/") and not elsewhere(full(token, here)):  # 斜線結尾的只有資料夾
        found = glob.iglob(full(token, here), include_hidden=hidden)
        return any(is_secret(f, here) for _, f in zip(range(MOST_FOLDERS), found) if os.path.isfile(f))
    return False


def holds_secret(folder: str, deep: int = 3) -> bool:
    """這個資料夾（往下幾層）裡有沒有金鑰檔。只在這支程式裡比對檔名，不讀內容，也不把檔名寫出去。"""
    from assistant_speaker_for_c import state  # 使用者列為不碰的資料夾，連檔名都不看

    avoided = [state.encode_path(path).lower() for path in state.off_limits()]

    def allowed(path: str) -> bool:
        name = state.encode_path(path).lower()
        return not any(name == one or name.startswith(one + "-") for one in avoided)

    if not allowed(folder):
        return False
    top = full(folder, "/").casefold()
    if any(one == top or one.startswith(top + "/") or top.startswith(one + "/") for one in own_folders()):
        return True
    base, seen = folder.rstrip("/\\").replace("\\", "/").count("/"), 0
    for where, folders, files in os.walk(folder):
        for name in files:
            if ENV_NAME.match(name) or (SECRET_NAME.match(name) and not FOLDER_IGNORES.match(name)) \
                    or (name in {"hosts.yml", "hosts.yaml"} and os.path.basename(where) == "gh"):
                return True
        seen += 1
        if seen > MOST_FOLDERS or time.monotonic() > _until:  # 看不完就當作有
            return True
        folders[:] = [] if where.replace("\\", "/").count("/") - base >= deep else [
            f for f in folders if f not in SKIPPED_FOLDERS and allowed(os.path.join(where, f))]
    return False


def takes_whole_folder(name: str, flags: list[str], words: list[str]) -> bool:
    """會把整個資料夾的內容帶走或印出來的指令。"""
    short = "".join(f[1:] for f in flags if not f.startswith("--"))
    if name in {"cp", "scp"}:
        return bool(set("rRa") & set(short)) or bool({"--recursive", "--archive"} & set(flags))
    if name == "rsync":
        return bool(set("ra") & set(short)) or bool({"--recursive", "--archive"} & set(flags))
    if name == "ditto":
        return True
    if name == "zip":
        return "r" in short or "--recurse-paths" in flags
    if name == "tar":
        return "c" in short or "--create" in flags or bool(words and re.fullmatch(r"[a-zA-Z]*c[a-zA-Z]*", words[0]))
    if name in {"grep", "egrep", "fgrep", "rg"} and (set("lL") & set(short) or {"--files-with-matches", "--files"} & set(flags)):
        return False  # 只列檔名
    if name in {"grep", "egrep", "fgrep"}:
        return (bool(set("rR") & set(short)) or "--recursive" in flags or "--dereference-recursive" in flags) \
            and not any(f.startswith("--include") for f in flags)
    if name == "rg":
        return "--hidden" in flags or "." in short or short.count("u") >= 2
    if name == "find":
        return bool({"-exec", "-execdir"} & set(flags)) and not {"-name", "-iname", "-path", "-regex"} & set(flags)
    return False


class Look:
    """把一個指令拆成一段一段來看，有一段符合就是 True。每一段交給子類別的 simple()。"""

    def unsure(self, text: str) -> bool:
        """拆不開的指令（引號沒有成對、包太多層）：只能比對文字。"""
        raise NotImplementedError

    def code(self, code: str, here: str, depth: int) -> bool:
        """直接寫在指令裡的程式，例如 python -c。"""
        raise NotImplementedError

    def simple(self, name: str, rest: list[str], reads: list[str], writes: list[str], piped, here: str, depth: int) -> tuple:
        """一段單純的指令。回傳（符不符合, 有沒有列出金鑰檔的檔名）。"""
        raise NotImplementedError

    def bash(self, command: str, here: str, depth: int = 0) -> bool:
        if depth > 5:
            return self.unsure(command)
        bodies = []

        def take(m):
            line = command[:m.start()].rsplit("\n", 1)[-1]
            bodies.append(({program_name(w) for w in re.findall(r"[\w.-]+", line)}, m[1], m[4]))
            return " " + m[3]

        text = HEREDOC.sub(take, command)

        def inside(place):
            return any(names & INTERPRETERS and self.code(body, place, depth) or names & SHELLS and self.bash(body, place, depth + 1)
                       or not quoted and any(self.bash(m, place, depth + 1) for m in commands_in(body)) for names, quoted, body in bodies)

        if inside(here):
            return True
        text = re.sub(r"(?m)^\s*#.*$", "", text.replace("\\\n", " "))
        text = re.sub(r"\\([;()<>|&])", "\ue000", text)  # 跳脫過的符號（例如 find 的括號）不是指令的分隔
        if WINDOWS:  # 沒有引號的 C:\x\y：反斜線會被當成跳脫吃掉，檔名就對不上
            text = re.sub(r"\\(?=[\w.~$-])", "/", text)
        lexer = shlex.shlex(text, posix=True, punctuation_chars=SHELL_MARKS)
        lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t\r", True, ""
        try:
            tokens = [(bool(token) and all(c in SHELL_MARKS for c in token), token) for token in lexer]
        except ValueError:  # 引號沒有成對
            return self.unsure(command)
        state = {"known": {}, "here": here}
        return self.walk(tokens, state, depth) or state["here"] != here and inside(state["here"])  # 前面 cd 過：多行的程式是在那裡執行的

    def powershell(self, command: str, here: str, depth: int = 0) -> bool:
        from assistant_speaker_for_c import credential_powershell

        if depth > 5:
            return self.unsure(command)
        try:
            tokens = credential_powershell.tokens(command)
        except ValueError:
            return self.unsure(command)
        return self.walk(tokens, {"known": {}, "here": here, "powershell": True}, depth)

    def walk(self, tokens: list[tuple[bool, str]], state: dict, depth: int) -> bool:
        inside = self.powershell if state.get("powershell") else self.bash
        words, reads, writes, piped, target, stack, tick, hit = [], [], [], False, None, [], False, False

        def finish(next_piped):
            nonlocal words, reads, writes, piped, hit
            found, listed = self.segment(words, reads, writes, piped, state, depth) if words or reads or writes else (False, False)
            hit = hit or found
            words, reads, writes, piped = [], [], [], next_piped and listed
            return listed

        def enter(item=None):
            nonlocal words, reads, writes, piped
            stack.append((words, reads, writes, piped, state["known"].get("_")))
            if item is not None:
                state["known"]["_"] = item
            words, reads, writes, piped = [], [], [], False

        def leave():
            nonlocal words, reads, writes, piped
            state.pop("made", None)
            listed = self.flows(finish(False))
            made = state.pop("made", "")
            if stack:
                words, reads, writes, piped, item = stack.pop()
                state["known"].pop("_", None)
                if item is not None:
                    state["known"]["_"] = item
                if listed or made:
                    if words and words[-1].endswith("$"):
                        words[-1] = words[-1][:-1] + (made or SECRET_MARK)
                    else:
                        words.append(made or SECRET_MARK)

        for is_mark, token in tokens:
            if is_mark:
                for i, mark in enumerate(token):
                    if mark in "<>":
                        target = mark
                    elif mark in "({":  # { 只有 PowerShell 會給：$_ 是管線傳進來的東西
                        target = None
                        enter(SECRET_MARK if mark == "{" and self.flows(piped) else None)
                    elif mark in ")}":
                        leave()
                    elif mark == "`":
                        leave() if tick else enter()
                        tick = not tick
                    elif mark == "&" and i and token[i - 1] in "<>":
                        continue
                    else:
                        pipe = mark == "|" and "||" not in token
                        if words or reads or writes:
                            finish(pipe)
                continue
            if any(inside(one, state["here"], depth + 1) for one in commands_in(token)):
                return True
            if target:
                (reads if target == "<" else writes).append(token)
                target = None
            else:
                words.append(token)
        while stack:
            leave()
        finish(False)
        return hit

    def flows(self, piped) -> bool:
        """管線傳進來的東西裡有沒有金鑰檔。（"folder", 資料夾, 幾層）是還沒挑過的整個資料夾。"""
        return holds_secret(piped[1], piped[2]) if isinstance(piped, tuple) else bool(piped)

    def segment(self, words: list[str], reads: list[str], writes: list[str], piped, state: dict, depth: int) -> tuple:
        """一段指令：換掉變數，拿掉前面的 sudo、timeout 這些，再看真正執行的是什麼。"""
        known, shell = state["known"], self.powershell if state.get("powershell") else self.bash
        if state.get("powershell"):
            from assistant_speaker_for_c import credential_powershell

            words = credential_powershell.assign(self, words, reads, writes, piped, state, depth)
            if isinstance(words, tuple):
                return words
            swap = credential_powershell.filler(known)

            def fill(text):
                return slashes(swap(text))
        else:
            def fill(text):
                return VARIABLE.sub(lambda m: known.get(m[1] or m[2], os.environ.get(m[1] or m[2], m[0])), text)

        words, reads, writes = ([fill(w) for w in some] for some in (words, reads, writes))
        while words and (words[0].lower() in PREFIXES or re.match(r"^\w+=", words[0]) or state.get("powershell") and words[0] == "." and len(words) > 1):
            first = words.pop(0)
            if "=" in first:
                key, value = first.split("=", 1)
                known[key] = value
        if not words:
            return self.simple("", [], reads, writes, piped, state["here"], depth)
        here, name, rest = state["here"], posixpath.basename(words[0].replace("\\", "/") if WINDOWS or state.get("powershell") else words[0]), words[1:]
        name = program_name(name)

        def again(inner):
            return self.segment(inner, reads, writes, piped, state, depth)

        if state.get("powershell"):
            name, rest, done = credential_powershell.translate(self, name, rest, piped, state, depth)
            if done is not None:
                return self.simple("", [], reads, writes, False, here, depth)[0] or done[0], done[1]
        if name == "timeout" and len(rest) > 1:
            return again(rest[1:])
        if name in {"uv", "poetry"} and rest[:1] == ["run"] or name == "npx":
            rest = rest[1:] if name != "npx" else rest
            while rest and rest[0].startswith("-") and not is_secret(rest[0], here):
                rest = rest[1:]
            return again(rest)
        if name == "for":
            if any(is_secret(w, here) for w in rest):
                known[rest[0]] = SECRET_MARK
            return False, False
        if name == "read":
            for w in rest if piped else []:
                known[w] = SECRET_MARK
            return self.simple("", [], reads, writes, False, here, depth)[0], False
        if name == "xargs":
            inner = [w for w in rest if not w.startswith("-")]
            return self.segment([*inner, SECRET_MARK if piped else STDIN_MARK], reads, writes, False, state, depth) if inner else (False, piped)
        if name == "cd":
            state["here"] = full(next((w for w in rest if not w.startswith("-")), "~"), here)
            return False, False
        if name in RUN_FILE and not any(re.fullmatch(r"-\w*c\w*", w) for w in rest):  # bash 檔案 參數：跟直接執行那個檔案一樣
            file = next((i for i, w in enumerate(rest) if not w.startswith("-")), None)
            if file is not None and again(rest[file:])[0]:
                return True, False
        if name in SHELLS or name in POWERSHELLS:
            shell = self.powershell if name in POWERSHELLS else shell if name == "eval" else self.bash
            if any(shell(w, here, depth + 1) for w in rest if " " in w):
                return True, False
            if name in POWERSHELLS:  # -Command、/c 後面整個都是指令。Git Bash 裡要寫成 //c
                at = next((i for i, w in enumerate(rest) if re.fullmatch(r"(?i)//?[ck]", w) or len(w) > 1 and "-command".startswith(w.lower())), None)
                if at is not None:
                    return shell(" ".join(rest[at + 1:]), here, depth + 1) or self.simple("sh", rest[:at], reads, writes, False, here, depth)[0], False
            if name in {"eval", *POWERSHELLS} and shell(" ".join(w for w in rest if not re.match(r"(?i)-(noprofile|nologo|noninteractive)$", w)), here, depth + 1):
                return True, False
            return self.simple("sh", [w for w in rest if " " not in w], reads, writes, False, here, depth)[0], False
        return self.simple(name, rest, reads, writes, piped, here, depth)


class Reads(Look):
    """會不會打開、帶走、修改金鑰檔，或把登入憑證印出來。只是找檔名、或文字裡提到檔名，不算。"""

    def unsure(self, text):
        low = text.replace("\\", "/").casefold()
        return bool(SECRET_FILE.search(text)) or any(one in low or "~" + one.removeprefix(home().casefold()) in low for one in own_folders())

    def code(self, code, here, depth):
        """有讀檔的動作，而且寫到金鑰檔的路徑。"""
        if not CODE_READS.search(code):
            return False
        for _, text in re.findall(r"(['\"])((?:\\.|(?!\1).)*)\1", code, re.S):
            if text and (is_secret(text, here) or (" " in text and self.bash(text, here, depth + 1))):
                return True
        return False

    def simple(self, name, rest, reads, writes, piped, here, depth):
        if any(is_secret(t, here) for t in (*reads, *writes)):
            return True, False
        if not name:
            return False, piped
        flags, plain = [w for w in rest if w.startswith("-")], [w for w in rest if not w.startswith("-")]
        mentions = any(is_secret(w, here) for w in rest)
        if name == "gh" and (plain[:2] == ["auth", "token"] or plain[:2] == ["auth", "status"] and {"-t", "--show-token"} & set(flags)):
            return True, False
        if name == "security" and plain and (plain[0] == "dump-keychain" or re.fullmatch(r"find-(generic|internet)-password", plain[0])
                                             and any(re.fullmatch(r"-\w*[wg]", f) for f in flags)):
            return True, False
        if name in NAME_ONLY:
            return False, mentions or piped
        if name == "find":
            does = next((rest[i + 1:] for i, w in enumerate(rest) if w in {"-exec", "-execdir", "-ok"}), None)
            if mentions and ("-delete" in rest or does and posixpath.basename(does[0]) not in NAME_ONLY):
                return True, False
        elif name == "git":
            while rest and rest[0].startswith("-"):
                rest = rest[2:] if rest[0] in {"-C", "-c"} else rest[1:]
            sub, rest = (rest[0], rest[1:]) if rest else ("", [])
            if sub.startswith("credential") and {"fill", "get"} & set(rest):
                return True, False
            if sub == "rm" and "--cached" in rest:  # 只是不再追蹤，檔案還在，也沒有打開
                return False, mentions
            if sub in GIT_NAME_ONLY and not (sub == "log" and {"-p", "-u", "--patch"} & set(rest)):
                return False, mentions
            if sub == "grep":
                rest = [w for w in rest if not w.startswith("-")][1:]
            return any(opens(w, here) for w in rest), mentions
        elif name in SEARCHERS:
            files, skip, pattern = [], False, bool({"-e", "--regexp"} & set(flags))
            for w in rest:
                if skip:
                    skip = False
                elif w in SKIP_NEXT and not (w == "-e" and name == "jq"):
                    skip = True
                elif w.startswith("-"):
                    continue
                elif not pattern:
                    pattern = True
                else:
                    files.append(w)
            if any(opens(w, here) for w in files):
                return True, False
        elif name in INTERPRETERS:
            for i, w in enumerate(rest):
                if i and rest[i - 1] in CODE_OPTIONS:
                    if self.code(w, here, depth):
                        return True, False
                elif opens(w, here):
                    return True, False
            return False, False
        elif name in {"curl", "wget"}:
            only_status = {"--head", "--spider"} & set(flags) or "/dev/null" in rest or any(re.match(r"-[a-zA-Z]*I", f) for f in flags)
            if any(opens(w, here) for w in rest if not ("://" in w and only_status)):
                return True, False
        else:
            texts = {i + 1 for i, w in enumerate(rest) if w in TEXT_OPTIONS} if name in {"gh", "glab"} else set()
            if any(opens(w, here) for i, w in enumerate(rest) if i not in texts):
                return True, False
        if takes_whole_folder(name, flags, plain):
            sources = plain[:-1] if name in {"cp", "scp", "rsync", "ditto"} else plain
            paths = self._packed(rest, here) if name == "tar" else [full(w, here) for w in sources]
            found = [f for p in paths for f in (glob.glob(p) or [p]) if os.path.isdir(f)]
            if len(plain) < 2 and name in {"grep", "egrep", "fgrep", "rg"}:  # 只有要找的字，沒有寫在哪裡找
                found = [here]
            if any(holds_secret(f) for f in found):
                return True, False
        return False, mentions or piped

    @staticmethod
    def _packed(rest: list[str], here: str) -> list[str]:
        """tar 要打包哪些。-C 後面的是先切換到哪裡，不是要打包的。"""
        found, skip = [], False
        for w in rest:
            if skip:
                here, skip = full(w, here), False
            elif w in ("-C", "--directory", "--cd"):
                skip = True
            elif w.startswith("--directory="):
                here = full(w.split("=", 1)[1], here)
            elif not w.startswith("-"):
                found.append(full(w, here))
        return found


class Changes(Look):
    """會不會改到不能改的檔案，或執行不能由 Claude 執行的指令。

    kind(路徑, 連同裡面的) 回傳那個檔案是哪一種，不是就是空字串；runs(指令名稱, 參數, 目前資料夾) 回傳哪一種不能執行的；
    said(文字, 是不是程式) 看拆不開的指令和直接寫在指令裡的程式。找到的放在 found。"""

    GONE = {"rm", "unlink", "shred", "rmdir"}
    WRITTEN = {"tee", "touch", "sponge", "truncate", "chmod", "chflags", "chown"}
    PUT = {"cp", "mv", "install", "rsync", "ditto", "ln", "scp"}  # 最後一個是目的地，可能是資料夾

    def __init__(self, kind, runs, said):
        self.kind, self.runs, self.said, self.found = kind, runs, said, ""

    def _hit(self, what: str) -> bool:
        self.found = self.found or what
        return bool(what)

    def unsure(self, text):
        return self._hit(self.said(text, False))

    def code(self, code, here, depth):
        if not CODE_WRITES.search(code):
            return False
        texts = [text for _, text in re.findall(r"(['\"`])((?:\\.|(?!\1).)+)\1", code) if len(text) < 500]
        # 程式裡的字串不是 shell 的萬用字元：「/**」是註解，不是每個檔案
        named = (self.kind(full(text, here), False) for text in texts if not {"*", "?"} & set(text))
        return self._hit(self.said(code, True) or next(filter(None, named), "")) or any(self.bash(text, here, depth + 1) for text in texts if " " in text)

    def simple(self, name, rest, reads, writes, piped, here, depth):
        plain = [w for w in rest if not w.startswith("-") and "\0" not in w]
        if any(self._hit(self.kind(full(w, here), False)) for w in writes if "\0" not in w) or name and self._hit(self.runs(name, rest, here)):
            return True, False
        if name in INTERPRETERS:
            hit = any(self.code(w, here, depth) for i, w in enumerate(rest) if i and rest[i - 1] in CODE_OPTIONS)
            return hit or name == "perl" and self._in_place(rest, plain, here), False
        targets = plain if name in self.GONE | self.WRITTEN else [w[3:] for w in plain if w.startswith("of=")] if name == "dd" else []
        gone = plain if name in self.GONE else []
        if name in self.PUT and len(plain) > 1:
            *sources, place = plain
            targets = [place, *(f"{place}/{posixpath.basename(slashes(w).rstrip('/'))}" for w in sources)]
            gone = sources if name == "mv" else []
        if name == "sed" and self._in_place(rest, plain, here):
            return True, False
        return any(self._hit(self.kind(full(w, here), False)) for w in targets) or any(self._hit(self.kind(full(w, here), True)) for w in gone), False

    def _in_place(self, rest: list[str], plain: list[str], here: str) -> bool:
        return any(re.match(r"-\w*i|--in-place", w) for w in rest) and any(self._hit(self.kind(full(w, here), False)) for w in plain)
