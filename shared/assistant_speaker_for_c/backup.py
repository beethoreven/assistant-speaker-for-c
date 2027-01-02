"""全域設定備份與還原：把電腦掛掉就救不回來的 Claude Code 全域設定，整理成有結構、有說明的備份，
放在備份（位置見 github.py）的 global_backup/<平台>/（每台電腦一份，分開存，互不覆蓋）。
平台是 mac 或 windows；同一種系統的第二台是 mac-2、windows-2，由 github.slot() 決定。

用法：backupctl [run|status|place|restore [--apply] [--from <平台>]|project [專案資料夾]]
  run      立刻備份一次；有變更才提交並推上 GitHub（每天中午由排程自動執行：Mac 用 launchd，Windows 用工作排程器）
  status   顯示上次備份的結果
  redo     照備份裡記的，列出這台還缺什麼、要自己重做什麼（金鑰、MCP 連線、外掛等）
  project-restore  把專案備份放回專案資料夾。預設只列出會做什麼；加 --apply 才真的寫入，已經有而不同的要再加 --replace
  place    選備份位置（用登入 gh 的帳號），並打開「備份」；新建 repo 時連「全域備份」一起打開
  manual   /assistant-speaker-for-c-backup 用：manual global 專案名稱…（global 是全域備份，其他是 Codebase 資料夾底下的專案）
  project  把專案（給名稱或路徑，可以多個；預設目前資料夾）的 CLAUDE.md、專案層級 skill 和 hook 備份到 project_backup/<平台>/<名稱>/；
           沒有用 git 的專案，整個資料夾的檔案也備份（見 project_files.py）
  restore  還原到這台電腦。預設只列出會做什麼；加 --apply 才真的寫入（覆蓋前先把原檔備份成 .bak-時間）。
           預設用這台自己的，這台還沒備份過就用同一種系統裡最近更新的；--from 指定要用哪一份。
           不同系統的只能預覽（兩台的路徑、settings.json 的 hook 指令不同，不能直接套用）

設計重點：
- 備份範圍只有 ~/.claude 底下指定的項目與兩個 git 設定檔，不讀其他任何資料夾。
- 檔案裡的家目錄路徑一律換成 {{HOME}}，還原時換回新電腦的家目錄。
- 記憶資料夾的名稱改成專案名稱（例如 memory/my-project/），原本的相對路徑記在 MANIFEST.json。
- 每個檔案先做祕密掃描，看起來像金鑰或權杖就不備份；記憶檔另外掃本機資訊（區網位址、信箱等）。
  被跳過的檔案記在 SKIPPED.md，並跳出系統通知。
"""

from __future__ import annotations

import contextlib
import difflib
import errno
import functools
import json
import os
import random
import re
import shutil
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from assistant_speaker_for_c import confirm, features, github, project_files, redo, state

REPO = state.REPO
BACKUP_ROOT = "global_backup"
HOME_TOKEN = "{{HOME}}"
HOME_ENCODED_TOKEN = "{{HOME_ENCODED}}"  # 家目錄路徑編碼後的樣子（projects 底下資料夾名稱的開頭）
CODEBASE_PREFIX = "Codebase"  # 記憶檔的專案路徑以 Codebase/ 開頭時，代表「這台的 Codebase 資料夾」


def _home_forms(home: Path) -> list[str]:
    """檔案裡家目錄可能的寫法：原生路徑、正斜線、JSON 裡跳脫過的反斜線。長的先換。"""
    forms = {str(home), home.as_posix(), str(home).replace("\\", "\\\\")}
    return sorted((f for f in forms if f), key=len, reverse=True)


def _hide_home(text: str, home: Path) -> str:
    for form in _home_forms(home):
        text = text.replace(form, HOME_TOKEN)
    return text.replace(_encode(home), HOME_ENCODED_TOKEN)


def _show_home(text: str, home: Path) -> str:
    # Windows 換回正斜線的寫法：JSON、shell、Python 都讀得懂，不用另外跳脫
    return text.replace(HOME_ENCODED_TOKEN, _encode(home)).replace(HOME_TOKEN, home.as_posix())


def _write(path: Path, text: str) -> None:
    """一律寫 LF：Windows 的 write_text 預設會寫成 CRLF，備份會整批出現假差異。"""
    path.write_text(text, encoding="utf-8", newline="\n")


def _executable(path: Path) -> bool:
    """Windows 沒有執行權限位元（os.access X_OK 永遠是真），只有 Mac／Linux 才看。"""
    return not state.IS_WINDOWS and os.access(path, os.X_OK)

# ---- 掃描規則 ----

_KEY_KINDS = "access|account|encryption|private|service|signing|speech|subscription"
# 前後都可以接其他字：DB_PASSWORD、GITHUB_TOKEN、AZURE_SPEECH_KEY、client_secret、accessToken 都要認得
_SECRET_NAME = (
    r"(?i)(?<![A-Za-z0-9_\-])[A-Za-z0-9_\-]*"
    r"(?:api[_-]?key|secret|token|passw(?:or)?d|(?:" + _KEY_KINDS + r")[_-]?key)"
    r"[A-Za-z0-9_\-]*[\"']?\s*[:=]\s*[\"']?"
)
# 說明文字裡，標籤到值中間的部分：「金鑰：」「金鑰 1：」「密碼（測試機）是」「密碼是：」「**API key**：」「| 密碼 | 」
_LABEL_END = r"\s?\d?(?:\s?[（(][^（）()\n]{0,20}[）)])?[\"'*`」]*\s*(?:(?:是|為)?\s*[:=：＝|]|是|為)[\"'*`「『“（\s]*"

SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----"),
    re.compile(r"\bPuTTY-User-Key-File-\d+:"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"),
    re.compile(r"\bya29\.[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}"),
    re.compile(r"\bwhsec_[A-Za-z0-9+/=]{20,}"),
    re.compile(r"\bGOCSPX-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\bnpg_[A-Za-z0-9]{10,}"),
    re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\bhf_[A-Za-z0-9]{30,}"),
    re.compile(r"\bnpm_[A-Za-z0-9]{30,}"),
    re.compile(r"\bpypi-[A-Za-z0-9_\-]{50,}"),
    re.compile(r"\btskey-[A-Za-z0-9\-]{20,}"),
    re.compile(r"\bSG\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\bhooks\.slack\.com/(?:services|workflows|triggers)/[A-Za-z0-9/_\-]{20,}"),
    re.compile(r"\bdiscord(?:app)?\.com/api/webhooks/\d+/[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),  # JWT
    re.compile(r"(?i)\bbearer\s+(?=[A-Za-z._\-]*\d)[A-Za-z0-9._\-]{24,}"),
    re.compile(r"(?i)\bauthorization[\"']?\s*[:=]\s*[\"']?basic\s+(?=[A-Za-z+/]*[\d=])[A-Za-z0-9+/=]{12,}"),
    re.compile(r"\bapi\.render\.com/deploy/srv-[A-Za-z0-9]+\?key=[A-Za-z0-9_\-]{6,}"),
    # 連線字串裡的密碼；文件常見的佔位寫法（password、$變數、<密碼>）不算
    re.compile(r"(?i)\b[a-z][a-z0-9+.\-]*://[^\s:/@\"'<>]+:(?!pass(?:word|wd)?@|pwd?@|your|xxx|\*|\.\.\.)[^\s@/\"'<>${}]{6,}@"),
    # 後面接 ( 的是程式在呼叫函式，不是值
    re.compile(_SECRET_NAME + r"(?!\$|\{\{|<|your|xxx|\.\.\.)(?![A-Za-z0-9_\-/+=]*\()[A-Za-z0-9_\-/+=]{20,}"),
    # 密碼常常比較短：8 個字以上、英文和數字都有才算
    re.compile(r"(?i)passw(?:or)?d[\"']?\s*[:=]\s*[\"']?(?=[^\s\"']*\d)(?=[^\s\"']*[a-z])[^\s\"'$<>{}()\[\],;.]{8,}"),
    # 說明文字裡的寫法。要有連續 10 個以上的英文和數字混在一起才算，不然用 - 和 _ 接起來的名稱（my-project-key-2026）都會被當成金鑰
    re.compile(
        r"(?i)(?:金鑰|密鑰|權杖|(?<![A-Za-z0-9_\-])[A-Za-z0-9_\-]*(?:secret|token|(?:api|" + _KEY_KINDS + r")[ _-]?key)[A-Za-z0-9_\-]*)"
        + _LABEL_END + r"(?!your|xxx|/)(?![A-Za-z0-9_\-/+=]*\()"
        r"(?=(?:[a-z0-9]*+[_\-/+=]++)*?(?=\d*+[a-z])(?=[a-z]*+\d)[a-z0-9]{10})[A-Za-z0-9_\-/+=]{20,}"
    ),
    # 密碼比較短，英文和數字都有就算。排除的後面幾個是加密方法的名稱
    re.compile(
        r"(?i)(?:密碼|passw(?:or)?d)" + _LABEL_END + r"(?!\$|your|xxx|argon2|bcrypt|pbkdf2|scrypt|(?:hmac-)?sha-?\d|(?:aes|rsa)-\d)(?![A-Za-z0-9_\-]*\()"
        r"(?=[A-Za-z0-9!@#$%^&+=~?_\-]*\d)(?=[A-Za-z0-9!@#$%^&+=~?_\-]*[a-z])[A-Za-z0-9!@#$%^&+=~?_\-]{8,}"
    ),
]

# 光看檔名就不該外流的檔案；.env.example 這類範本照內容掃描
_SECRET_FILE = re.compile(
    r"(?i)^(?:.*\.env(?:\.(?!example$|sample$|template$).+)?|.*\.(?:pem|key|p8|p12|pfx|jks|keystore)|id_(?:rsa|dsa|ecdsa|ed25519))$"
)

LOCAL_INFO_PATTERNS = {
    # 結尾是 .0 的是網段（例如程式裡的 192.168.0.0/16），不是某台機器；192.168.43.1 是文件裡用的假範例
    "區域網路位址": re.compile(
        r"\b(?!192\.168\.43\.1\b)(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.(?!0\b)\d{1,3}\b(?!\.)"
    ),
    # 剛好六組；更長的冒號十六進位（例如 SHA-1 憑證指紋）不算
    "MAC 位址": re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:])"),
    "手機號碼": re.compile(r"\b09\d{2}[- ]?\d{3}[- ]?\d{3}\b"),
}

# 信箱只擋「個人的」：個人信箱服務的網域，或這台電腦 git 設定的信箱。
# 公司公開的信箱（例如客服信箱）、範例信箱、git@github.com-別名 這類 SSH 位址都不算。
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+\-]+@([A-Za-z0-9.\-]+\.[A-Za-z]{2,})\b")
PERSONAL_EMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "hotmail.com", "outlook.com", "live.com", "msn.com",
    "yahoo.com", "yahoo.com.tw", "icloud.com", "me.com", "mac.com", "proton.me", "protonmail.com",
}


@functools.cache
def _git_emails() -> set[str]:
    # 每個檔案掃描都會用到，只問 git 一次
    out = state.run_hidden(["git", "config", "--global", "--get-all", "user.email"], capture_output=True, text=True)
    return {e.strip().lower() for e in out.stdout.splitlines() if e.strip()}


def _personal_email(text: str) -> bool:
    own = _git_emails()
    for m in _EMAIL.finditer(text):
        domain = m.group(1).lower()
        if m.group(0).lower() in own or domain in PERSONAL_EMAIL_DOMAINS or domain.startswith("hotmail.") or domain.startswith("outlook."):
            if m.group(0).lower() not in ("a@gmail.com", "b@gmail.com"):  # 文件裡常見的格式範例
                return True
    return False


def find_secret(text: str) -> bool:
    return any(p.search(text) for p in SECRET_PATTERNS)


def find_local_info(text: str) -> list[str]:
    found = [name for name, p in LOCAL_INFO_PATTERNS.items() if p.search(text)]
    return found + (["個人信箱"] if _personal_email(text) else [])


# ---- 備份項目 ----


@dataclass
class Item:
    """一個備份項目：從哪裡來、放到備份的哪裡、做什麼用、怎麼還原。"""

    key: str
    source: str  # 相對家目錄
    dest: str  # 相對 global_backup/
    what: str
    restore: str
    files: list[str] = field(default_factory=list)  # 實際備份到的檔案（相對 dest）
    project: str | None = None  # 記憶檔才有：專案相對家目錄的路徑，還原時用來算資料夾名稱
    sent: dict[str, str] = field(default_factory=dict)  # 備份裡的路徑 → 原檔的檢查碼，備份完拿來核對


def _home() -> Path:
    return Path(os.environ.get("ASSISTANT_SPEAKER_FOR_C_HOME") or Path.home())


def _skip_name(name: str) -> bool:
    return name in (".DS_Store",) or name.startswith(".bak") or ".bak-" in name or name.endswith(".pyc")


def _is_link(path: Path) -> bool:
    """連結：Mac 的符號連結，或 Windows 的目錄連結（junction，install.py 用它把 skill 掛進去）。"""
    return path.is_symlink() or path.is_junction()


def _own_skill(name: str) -> bool:
    """這個名稱的 skill 資料夾要不要備份。不收 synced、.trash，和舊的安裝包留下的 <名稱>.bak-時間。"""
    return name != "synced" and not name.startswith(".") and not _skip_name(name)


def own_skills(home: Path) -> list[str]:
    """使用者自己寫的全域 skill：排除連結（指向 assistant-speaker-for-c，本體已在 repo）和不備份的名稱。"""
    folder = home / ".claude" / "skills"
    if not folder.is_dir():
        return []
    return sorted(p.name for p in folder.iterdir() if p.is_dir() and not _is_link(p) and _own_skill(p.name))


def project_name(encoded: str, home: Path) -> tuple[str, str]:
    """把 ~/.claude/projects 底下的資料夾名稱（路徑的 / 換成 -）還原成（專案名稱, 相對家目錄的路徑）。

    名稱本身也可能有 -，所以逐段試著在硬碟上找真的存在的路徑；找不到就整串當成一層。
    """
    codebase = state.codebase_dir()
    cb_prefix = _encode(codebase)
    if encoded == cb_prefix or encoded.startswith(cb_prefix + "-"):
        # 在 Codebase 資料夾底下的專案：記成 Codebase/<相對路徑>，還原時接到那台的 Codebase 資料夾。
        # 專案資料夾不一定在家目錄底下，所以要先看這個。
        rest = encoded[len(cb_prefix):].lstrip("-")
        if not rest:
            return CODEBASE_PREFIX, CODEBASE_PREFIX
        parts = rest.split("-")
        rel = _resolve(codebase, parts) or rest
        return _name_of(f"{CODEBASE_PREFIX}/{rel}"), f"{CODEBASE_PREFIX}/{rel}"
    prefix = _encode(home)
    rest = encoded[len(prefix):].lstrip("-") if encoded.startswith(prefix) else encoded.lstrip("-")
    if not rest:
        return "home", ""
    parts = rest.split("-")
    rel = _resolve(home, parts)
    if rel is None:  # 專案資料夾已經不在硬碟上：照慣例猜 Codebase/<名稱>，編碼結果一樣，不影響還原
        rel = "Codebase/" + rest[len("Codebase-"):] if rest.startswith("Codebase-") else rest
    return _name_of(rel) or "home", rel


def _name_of(rel: str) -> str:
    if "/.claude/worktrees/" in rel:
        project, worktree = rel.split("/.claude/worktrees/", 1)
        return f"{project.split('/')[-1]}-worktree-{worktree}"
    return rel.split("/")[-1] if rel.startswith("Codebase/") else rel.replace("/", "-")


def _project_dir(rel: str, home: Path) -> Path:
    """MANIFEST 記的專案路徑 → 這台電腦上的實際資料夾。Codebase/ 開頭的接到這台的 Codebase 資料夾。"""
    if rel == CODEBASE_PREFIX or rel.startswith(CODEBASE_PREFIX + "/"):
        return state.codebase_dir().joinpath(*rel.split("/")[1:])
    return home.joinpath(*rel.split("/")) if rel else home


def _variants(parts: list[str]) -> list[str]:
    """一段資料夾名稱的可能寫法：編碼時 . 也變成 -，所以每個 - 都可能原本是 .；開頭的空段代表開頭是 .。"""
    if len(parts) > 6:
        return ["-".join(parts)]
    results = [""]
    for i, part in enumerate(parts):
        if i == 0:
            results = [part]
        else:
            results = [r + sep + part for r in results for sep in ("-", ".", "_")]
    return [r for r in results if r]


def _resolve(base: Path, parts: list[str]) -> str | None:
    """只檢查由編碼名稱推出來的候選路徑是否存在，不列出任何資料夾的內容。"""
    if not parts:
        return ""
    for n in range(len(parts), 0, -1):
        for segment in _variants(parts[:n]):
            if (base / segment).is_dir():
                tail = _resolve(base / segment, parts[n:])
                if tail is not None:
                    return segment + ("/" + tail if tail else "")
    return None


def _fixed_items() -> list[Item]:
    """每台電腦都一樣的項目。備份照它收，還原也照它決定放回哪裡。"""
    return [
        Item("claude-md", ".claude/CLAUDE.md", "claude/CLAUDE.md",
             "全域 CLAUDE.md：使用者在所有專案共用的開發原則，每個 session 開始都會讀。",
             "直接放回 ~/.claude/CLAUDE.md。"),
        Item("settings", ".claude/settings.json", "claude/settings.json",
             "全域 settings.json：hook 掛載、權限規則、語言、自動模式說明、模型設定等。",
             "放回 ~/.claude/settings.json（restore 會把新電腦原本的檔留成 .bak-時間，原本有的特殊設定再從那份合併回來）。"
             "hook 指令寫的是 assistant-speaker-for-c 在這台的實際位置；換電腦後重新執行安裝程式（install.sh／install.ps1），它會把 hook 指令補成新位置。"),
        Item("hooks", ".claude/hooks", "claude/hooks",
             "使用者自己寫的全域 hook 程式，settings.json 的 hooks 會呼叫它們。",
             "整個資料夾放回 ~/.claude/hooks/，並確認 settings.json 的 hooks 有掛上。"),
        Item("scheduled-tasks", ".claude/scheduled-tasks", "claude/scheduled-tasks",
             "Claude 桌面 App 的排程任務內容（每個資料夾一個任務的 SKILL.md）。",
             "放回 ~/.claude/scheduled-tasks/。排程的時間表存在 App 裡，還原後在 App 的排程頁確認或重新建立。"),
        Item("plugin-sources", ".claude/plugins/known_marketplaces.json", "claude/plugins/known_marketplaces.json",
             "plugin 市集的來源清單（只有清單，不含 plugin 本體）。",
             "不要直接覆蓋。在新電腦用 Claude Code 的 /plugin 依清單重新加入市集、重新安裝需要的 plugin。"),
        Item("gitignore-global", ".gitignore_global", "home/.gitignore_global",
             "全域 gitignore：每個專案都會套用的忽略清單。",
             "放回 ~/.gitignore_global，並確認 ~/.gitconfig 的 core.excludesfile 指向它。"),
        Item("gitconfig", ".gitconfig", "home/.gitconfig",
             "全域 git 設定（名字、信箱、excludesfile、認證方式）。",
             "放回 ~/.gitconfig；認證方式若是 gh，新電腦要先裝 gh 並 gh auth login。"),
    ]


def _skill_item(name: str) -> Item:
    return Item(f"skill:{name}", f".claude/skills/{name}", f"claude/skills/{name}",
                f"使用者自己寫的全域 skill「{name}」，在任何專案都能用。",
                f"整個資料夾放回 ~/.claude/skills/{name}/。")


def items(home: Path) -> list[Item]:
    result = _fixed_items() + [_skill_item(name) for name in own_skills(home)]
    projects = home / ".claude" / "projects"
    if projects.is_dir():
        seen: dict[str, int] = {}
        for folder in sorted(projects.iterdir()):
            if state.is_off_limits(folder.name):
                continue
            memory = folder / "memory"
            if not memory.is_dir() or not any(memory.iterdir()):
                continue
            if "scratch-workspaces" in folder.name:  # 桌面 App 的臨時資料夾（No folder 的 session），session 刪了就沒了，還原也用不到
                continue
            name, rel = project_name(folder.name, home)
            seen[name] = seen.get(name, 0) + 1
            if seen[name] > 1:
                name = f"{name}-{seen[name]}"
            target = rel if rel.startswith(CODEBASE_PREFIX) else (f"~/{rel}" if rel else "~")
            result.append(Item(f"memory:{name}", f".claude/projects/{folder.name}/memory", f"claude/memory/{name}",
                               f"Claude 在專案 {target} 的記憶檔（使用者的習慣、決定、專案背景）。",
                               f"放回 ~/.claude/projects/<編碼後的路徑>/memory/，編碼方式是把 {target} 的完整路徑裡的英數字以外的字元都換成 -"
                               f"（Codebase/ 指的是那台放專案的資料夾）。"
                               f"restore 指令會自動算。", project=rel))
    return result


# ---- 執行備份 ----


def _text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None


def collect(src: Path) -> tuple[list[Path], list[tuple[Path, str]]]:
    """src（檔案或資料夾）裡可以收的檔案，以及不收的（路徑, 原因）。備份與 skill 安裝包共用同一套規則。"""
    if src.is_file():
        return [src], []
    if not src.is_dir():
        return [], []
    base = src.resolve()
    files: list[Path] = []
    refused: list[tuple[Path, str]] = []
    for root, dirs, names in os.walk(src):
        dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git", "node_modules") and not d.startswith(".")]
        refused += [(Path(root) / d, "是連結") for d in dirs if _is_link(Path(root) / d)]  # os.walk 本來就不會走進去
        for name in names:
            path = Path(root) / name
            if _skip_name(name):
                continue
            if _SECRET_FILE.match(name):
                refused.append((path, "檔名看起來是金鑰或環境變數檔"))
            elif not path.resolve().is_relative_to(base):
                refused.append((path, "是連結，指到這個資料夾以外"))
            else:
                files.append(path)
    return sorted(files), sorted(refused)


def _files_of(src: Path) -> list[Path]:
    return collect(src)[0]


def _too_long(path: Path) -> bool:
    """超過 Windows 預設的路徑上限：檔案 260 個字、資料夾 248 個字。"""
    return state.IS_WINDOWS and (len(str(path)) >= 260 or len(str(path.parent)) >= 248)


def _long(path: Path) -> Path:
    """Windows 預設打不開太長的路徑，前面加上 \\\\?\\ 就可以。git 從別台電腦拿來的檔案，放到這台可能剛好超過。"""
    return Path(f"\\\\?\\{path}") if state.IS_WINDOWS and not str(path).startswith("\\\\") else path


def _save(dest: Path, text: str) -> bool:
    """寫進備份工作區。路徑太長、這台寫不進去就回傳 False，只少這一個檔；其他錯誤（例如磁碟滿了）整次都要算失敗。"""
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        _write(dest, text)
    except FileNotFoundError:  # Windows 對太長的路徑說的是找不到
        if _too_long(dest):
            return False
        raise
    return True


def build(home: Path, out: Path) -> tuple[list[Item], list[str]]:
    """把備份寫到 out（整個重建）。回傳（項目, 跳過的原因清單）。"""
    state.clear_tree(_long(out))
    out.mkdir(parents=True)
    home_str = str(home)
    skipped: list[str] = []
    done: list[Item] = []
    for item in items(home):
        src = home / item.source
        files, refused = collect(src)
        skipped += [f"{_hide_home(f'~/{path.relative_to(home).as_posix()}', home)}：{why}，沒有備份" for path, why in refused]
        for path in files:
            rel = path.relative_to(src) if src.is_dir() else Path(Path(item.dest).name)
            shown = _hide_home(f"~/{path.relative_to(home).as_posix()}", home)
            text = _text(path)
            if text is None:
                skipped.append(f"{shown}：不是文字檔，沒有備份")
                continue
            if find_secret(text):
                skipped.append(f"{shown}：看起來含有金鑰或權杖，沒有備份")
                continue
            if item.key.startswith("memory:"):
                found = find_local_info(text.replace(home_str, ""))
                if found:
                    skipped.append(f"{shown}：含有本機資訊（{'、'.join(found)}），沒有備份")
                    continue
            if item.key == "gitconfig":  # git 自動產生的註解裡有這台電腦的主機名稱，不需要
                text = "".join(l for l in text.splitlines(keepends=True) if not l.lstrip().startswith(("#", ";")))
            dest = out / item.dest / rel if src.is_dir() else out / item.dest
            content = _hide_home(text, home)
            if not _save(dest, content):
                skipped.append(f"{shown}：路徑太長，沒有備份")
                continue
            item.sent[dest.relative_to(out).as_posix()] = confirm.blob(content.encode("utf-8"))
            if _executable(path):
                dest.chmod(0o755)
            item.files.append(rel.as_posix())
        if item.files:
            done.append(item)
    for item in done:
        item.source = _hide_home(item.source, home).replace("\\", "/")
    _write_manifest(out, done)
    _write_readme(out, done)
    _write(
        out / "SKIPPED.md",
        "# 沒有備份的檔案\n\n備份時掃描到可能是祕密或本機資訊的檔案，為了安全沒有放進 repo。"
        "請自己確認這些檔案；要保留的話，把裡面的敏感內容移到 repo 以外的地方。\n\n"
        + ("\n".join(f"- {s}" for s in skipped) if skipped else "目前沒有。") + "\n",
    )
    by_hand = [one for one in redo.collect(home, skipped, out.parent.parent / PROJECT_ROOT / out.name) if not find_secret(one["name"])]
    _write(out / redo.FILE, _hide_home(json.dumps({"items": by_hand}, ensure_ascii=False, indent=1), home) + "\n")
    return done, skipped


GLOBAL_OURS = ("README.md", "MANIFEST.json", "SKIPPED.md", redo.FILE)  # 全域備份的資料夾裡，由程式產生的


def _write_manifest(out: Path, done: list[Item]) -> None:
    data = {
        "format": 1,
        "home_token": HOME_TOKEN,
        "home_encoded_token": HOME_ENCODED_TOKEN,
        "items": [
            {"key": i.key, "source": "~/" + i.source, "backup": i.dest, "what": i.what, "restore": i.restore, "files": i.files}
            | ({"project": "~/" + i.project if i.project else "~"} if i.project is not None else {})
            for i in done
        ],
    }
    data["platform"] = state.platform_name()
    _write(out / "MANIFEST.json", json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _write_readme(out: Path, done: list[Item]) -> None:
    rows = "\n".join(
        f"| `{i.dest}{'/' if len(i.files) != 1 or i.files[0] != Path(i.dest).name else ''}` | `~/{i.source}` | {i.what} | {i.restore} |" for i in done if not i.key.startswith(("skill:", "memory:"))
    )
    skills = [i for i in done if i.key.startswith("skill:")]
    memories = [i for i in done if i.key.startswith("memory:")]
    skill_list = "\n".join(f"- `claude/skills/{i.key[6:]}/`" for i in skills) or "- （無）"
    memory_list = "\n".join(
        f"- `{i.dest}/`：專案 `{i.project if i.project.startswith(CODEBASE_PREFIX) else '~/' + i.project}`" if i.project else f"- `{i.dest}/`：家目錄"
        for i in memories
    ) or "- （無）"
    machine = {"mac": "Mac", "windows": "Windows"}.get(out.name, out.name)
    install = (
        "執行 Windows 的安裝檔"
        if state.IS_WINDOWS else "打開 Mac 的安裝檔，把 App 拖進「應用程式」再打開"
    )
    ctl = "shared/skills/assistant-speaker-for-c/backupctl"
    text = f"""# 全域設定備份：{machine}（語音助教 assistant-speaker-for-c）

這個資料夾是 **{machine}** 那台的 Claude Code 全域設定備份，由 `assistant_speaker_for_c/backup.py` 產生，**不要手動修改**：每次備份都會整個重建。
其他電腦的備份在旁邊的資料夾（`global_backup/` 底下每台一份：mac、windows，同一種系統的第二台是 mac-2、windows-2），各寫各的，互不覆蓋。
每天中午 12:00 自動執行（Mac 用 launchd，Windows 用工作排程器），有變更才提交並推上 GitHub。

## 給新電腦上的 Claude：怎麼還原

1. 先照 repo 根目錄 README 的安裝步驟裝好 assistant-speaker-for-c（{install}）。
2. 在 repo 資料夾用 Bash 先看會做什麼（不會寫入任何檔案）。預設用這台自己的備份，沒有就用同一種系統裡最近更新的；要指定這一份就加 `--from {out.name}`。新電腦跟這份備份不是同一種系統時，只能預覽：

   ```bash
   {ctl} restore
   ```

3. 跟使用者確認後再真的還原。已經存在的檔案會先改名成 `.bak-時間` 再覆蓋：

   ```bash
   {ctl} restore --apply
   ```

4. 專案用 git clone 下載回來之後，`{ctl} project-restore <專案名稱>` 把專案自己的 CLAUDE.md、skill 和 hook 放回去；沒有用 git 的專案會整個拿回來。
5. `{ctl} redo` 列出這台還缺什麼、要怎麼重做，照著請使用者處理。大致的種類見下面「沒有備份、要重新設定的東西」。

規則：
- 備份裡所有家目錄路徑都換成了 `{HOME_TOKEN}`，編碼後的家目錄（`~/.claude/projects` 底下資料夾名稱的開頭，路徑裡英數字以外的字元換成 `-`）換成了 `{HOME_ENCODED_TOKEN}`，還原時會換回新電腦的值。手動複製時要自己換。
- `settings.json` 若新電腦已經有，restore 會先備份舊檔再覆蓋；之後請比對 `.bak-` 檔，把新電腦特有的設定合併回來。
- `claude/plugins/known_marketplaces.json` 不會被還原，只當清單參考，用 `/plugin` 重新加入、安裝。
- 每個項目的來源、用途、還原方式也記在 `MANIFEST.json`，程式照它的檔案清單還原；放回哪裡由項目名稱決定，改 `source` 沒有用。

## 資料夾結構

| 備份位置 | 原本在哪 | 做什麼用 | 怎麼還原 |
|---|---|---|---|
{rows}
| `claude/skills/<名稱>/` | `~/.claude/skills/<名稱>/` | 使用者自己寫的全域 skill，在任何專案都能用 | 整個資料夾放回原位 |
| `claude/memory/<專案名稱>/` | `~/.claude/projects/<編碼後的專案路徑>/memory/` | Claude 在各專案的記憶檔（使用者的習慣、決定、專案背景） | restore 依 MANIFEST.json 記的專案路徑自動算出資料夾名稱（路徑裡英數字以外的字元換成 `-`；`Codebase/` 開頭的接到那台放專案的資料夾） |
| `MANIFEST.json` | — | 每個項目的來源、用途、還原方式與檔案清單，restore 讀這份 | — |
| `SKIPPED.md` | — | 掃描到疑似祕密或本機資訊而沒有備份的檔案 | 使用者自己處理 |
| `REDO.json` | — | 備份裡沒有內容、換電腦要自己重做的：只記名稱，例如有哪些金鑰檔、MCP 連線、外掛、專案從哪裡下載 | `{ctl} redo` 會列出這台還缺的 |

### 備份到的全域 skill

{skill_list}

指向 assistant-speaker-for-c 的 skill 連結不在這裡，本體就在 repo 的 `skills/`，由安裝程式重新建立連結。

### 備份到的專案記憶

{memory_list}

## 沒有備份、要重新設定的東西

| 項目 | 為什麼沒備份 | 新電腦怎麼處理 |
|---|---|---|
| 對話紀錄、輸入歷史、檔案修改歷史 | 太大，也太私人 | 不需要；要接手工作用 `/handoff` |
| 快取、除錯、遙測、暫存 | 會自動重建 | 不需要 |
| `~/.claude.json`（MCP 連線與登入狀態） | 可能含權杖 | 重新登入 Claude Code，重新連接需要的 MCP |
| 微軟語音金鑰 | 祕密，絕不進 repo | 到 Azure 入口網站重新複製金鑰，放進 `~/.config/assistant-speaker-for-c/azure.env`（只有自己能讀），見 repo 的 README |
| plugin 本體 | 可以重新安裝 | 依 `claude/plugins/known_marketplaces.json` 用 `/plugin` 重裝 |
| 排程任務的時間表 | 存在 App 裡 | 在 Claude 桌面 App 的排程頁重新建立 |
| `SKIPPED.md` 列出的檔案 | 疑似含祕密或本機資訊 | 使用者自己決定 |
"""
    _write(out / "README.md", text)


def _base() -> Path:
    """做全域備份和專案備份用的 clone，只有程式會用到。使用者看的那一份是 github.clone()。"""
    return state.state_dir() / "program-repo"


def origin() -> str:
    """全域與專案備份放在 GitHub 上的網址。還沒選就不能備份，不能改用程式自己的 repo：那裡可能是公開的。"""
    chosen = github.place()
    if not chosen:
        raise BackupError(NO_PLACE)
    return chosen["url"]


def _require_private(url: str) -> None:
    try:
        github.require_private(url)
    except github.GitHubError as error:
        raise BackupError(str(error)) from None


NO_PLACE = "還沒選備份要放哪裡。打開語音助教，到「設定」頁的「備份位置」登入 GitHub；沒有用 App 的話，登入 gh 之後執行 backupctl place。"


def choose_place() -> dict:
    """備份放在登入的 GitHub 帳號，並打開「備份」。回傳跟 github.connect 一樣。"""
    done = github.connect()
    features.set_enabled("backup", True)
    if done["created"]:  # 新建的就是要用來備份，每天中午的也一起打開
        features.set_enabled("global_backup", True)
    return done


class BackupError(RuntimeError):
    pass


def _git(*args: str, cwd: Path | None = None, check: bool = False) -> subprocess.CompletedProcess:
    """失敗時拋的 GitHubError，由 _backup_lock() 換成 BackupError。"""
    return github.git(*args, cwd=cwd or _base(), check=check)


def _ignored(ws: Path, target: str) -> list[str]:
    """寫進備份、卻被 gitignore 擋掉而進不了 git 的檔案（git add 會默默略過它們）。"""
    out = _git("ls-files", "--others", "--ignored", "--exclude-standard", "-z", "--", target, cwd=ws).stdout
    return [f.removeprefix(target + "/") for f in out.split("\0") if f and Path(f).name != ".DS_Store"]


# ---- 備份工作區 ----
#
# 備份在自己的 clone 底下一個專用的 worktree（.backup-worktree/，不指向任何分支）裡做，不碰任何開發中的資料夾。
# 每次先對齊遠端的預設分支，建好、提交，再推到遠端的預設分支：兩台電腦都會推到同一個分支。

WORKTREE = ".backup-worktree"


def _default_branch() -> str:
    head = _git("symbolic-ref", "--short", "refs/remotes/origin/HEAD").stdout.strip()  # 例如 origin/main
    return head.split("/", 1)[1] if head.startswith("origin/") else "main"


def workspace() -> Path:
    """備份要寫進、提交的地方，已經對齊 GitHub 上最新的。"""
    url = origin()
    try:
        return _aligned(url)
    except (BackupError, github.GitHubError):
        if not _discard_broken():
            raise
        return _aligned(url)


def _discard_broken() -> bool:
    return github.discard_broken(_base(), _base() / WORKTREE)


def _aligned(url: str) -> Path:
    if not same_remote(_base(), url):
        state.remove_tree(_long(_base()))
        github.start_clone(_base(), url)
    branch = _default_branch()
    fetched = _git("fetch", "-q", "origin", branch)
    if fetched.returncode != 0:
        raise BackupError(f"抓不到遠端的 {branch}：{fetched.stderr.strip()[:200]}")
    tree = _base() / WORKTREE
    if not (tree / ".git").exists():
        _git("worktree", "prune")
        _git("worktree", "add", "-q", "--detach", str(tree), f"origin/{branch}", check=True)
    else:
        # 這個工作區只放程式產生的備份，對齊遠端不會丟掉任何人的東西
        _git("reset", "-q", "--hard", f"origin/{branch}", cwd=tree, check=True)
        _git("clean", "-fdxq", cwd=tree, check=True)  # 上次做到一半留下的檔案，會被當成那個位置有人用
    return _inside(tree)


def _inside(tree: Path) -> Path:
    """備份在這個工作區的哪個資料夾，沒有就建立。"""
    folder = tree / github.INSIDE
    folder.mkdir(exist_ok=True)
    return folder


def same_remote(clone: Path, url: str) -> bool:
    """這個 clone 是不是從這個網址來的。換過備份位置之後，舊的 clone 要重新拿。"""
    if not (clone / ".git").exists():
        return False
    done = _git("config", "--get", "remote.origin.url", cwd=clone)
    if done.returncode not in (0, 1) and not github.broken(clone):  # 1 是沒有這個設定
        raise github._git_error("config", done)  # 例如使用者的 git 設定檔壞了：不能當成換了位置，把好好的 clone 刪掉
    return done.stdout.strip() == url


def output_root() -> Path:
    """最近一次備份實際寫在哪（儀表板讀 SKIPPED.md、專案清單用）。"""
    return _base() / WORKTREE / github.INSIDE


def backup_dir() -> str:
    """這台的全域備份在 repo 裡的位置。只能寫自己這台的子資料夾：build 會整個刪掉重建。"""
    return f"{BACKUP_ROOT}/{github.slot(output_root())}"


def project_dir() -> str:
    """這台的專案備份在 repo 裡的位置。每台各自存。"""
    return f"{PROJECT_ROOT}/{github.slot(output_root())}"


PUSH_RETRIES = 5  # 另一台一次備份好幾個專案時，會每隔幾秒推一次，只重試一次常常又被搶先


def _push(ws: Path) -> subprocess.CompletedProcess:
    """推到遠端的預設分支。被拒絕（另一台剛好先推）就 rebase 到最新的再推，最多重試 PUSH_RETRIES 次；
    兩台寫不同資料夾，會衝突的只有剛好同時認領同一個位置，下一次備份就會換別的位置。不是被搶先的失敗（斷線、沒有權限）重試也沒用，直接回報。"""
    ws, branch = github.clone_of(ws), _default_branch()
    push = ("push", "-q", "origin", f"HEAD:refs/heads/{branch}")
    pushed = _git(*push, cwd=ws)
    for attempt in range(PUSH_RETRIES):
        if pushed.returncode == 0:
            break
        if attempt:
            time.sleep(random.uniform(1, 4))  # 隨機：兩台同時重試時不要一直撞在一起
        if _git("fetch", "-q", "origin", branch, cwd=ws).returncode != 0:
            break
        nothing_new = _git("merge-base", "--is-ancestor", f"origin/{branch}", "HEAD", cwd=ws).returncode == 0
        if attempt and nothing_new:
            break
        # 不認改名：不同電腦的檔案內容可能一樣，認了會把別台的修改合併到這台的位置
        rebased = _git("rebase", "-q", "-X", "no-renames", f"origin/{branch}", cwd=ws)
        if rebased.returncode != 0:
            _git("rebase", "--abort", cwd=ws)
            return rebased
        pushed = _git(*push, cwd=ws)
    return pushed


BUSY = "另一個備份正在執行，這次略過。"
SCHEDULE_WAIT = 120  # 秒。排程剛好遇到別的備份就等它做完，不然那天就沒有備份。全域和設定各等一次，跟兩次的傳輸時限加起來要在排程工作的 2 小時以內


@contextlib.contextmanager
def _backup_lock(wait: float = 0):
    """動備份工作區都要拿。排程、儀表板的按鈕、session 裡的 /assistant-speaker-for-c-backup 可能同時跑：一次只做一個，拿不到就略過（TimeoutError）。
    git 的錯誤在這裡換成 BackupError。"""
    with state.FileLock("backup.lock", wait=wait), github.transfer_budget():
        try:
            github.clear_stale_locks(_base())  # 工作區自己的鎖定檔也在這個 clone 的 .git 裡
            yield
        except github.GitHubError as error:
            raise BackupError(str(error)) from error
        finally:
            _forget_skipped()


def _notify(message: str) -> None:
    state.notify("語音助教：全域備份", message)


def run(push: bool = True, wait: float = 0) -> str:
    """wait：遇到別的備份正在執行時最多等幾秒。使用者按的不等，馬上告訴他。"""
    try:
        with _backup_lock(wait):
            result, skipped = _run_locked(push)
            if "失敗" in result and _discard_broken():
                result, skipped = _run_locked(push)
    except TimeoutError:
        # 正在跑的那個做完會拿掉這一行（_forget_skipped）；沒做完的話，畫面才不會一直停在更早的成功
        state.write_atomic(_last_file(), f"{time.strftime('%Y-%m-%d %H:%M:%S')} {BUSY}\n{_last_result()}")
        if wait:  # 等過了還是輪不到：那一行很快就會被拿掉，不說的話沒有人知道今天沒有備份
            _notify(BUSY)
        return BUSY
    except Exception as error:  # 排程裡跑的：失敗一定要留紀錄、跳通知，不能讓上一次的「成功」一直掛著
        state.log_error("backup.run", error)
        result = f"備份失敗：{error}"
        _record(result)
        _notify(result)
        return result
    _record(result)
    _show(result)
    if skipped or "失敗" in result:
        _notify(result)
    try:
        features.mark_run("global_backup")
    except Exception as error:
        state.log_error("backup.mark_run", error)
    return result


def _show(result: str) -> None:
    """從 repo 執行的，推上去之後讓 repo 裡的備份資料夾也跟上，打開就看得到最新的。裝好的看不到那個資料夾，下次對齊時就會有。"""
    if PUSHED in result and github.clone().parent != state.state_dir():
        from assistant_speaker_for_c.modeling import vault

        vault.catch_up()


PUSHED = "推上 GitHub。"


def _run_locked(push: bool) -> tuple[str, list[str]]:
    home = _home()
    if push:
        _require_private(origin())
    ws = workspace()
    slot, claimed = github.claim(ws)
    target = f"{BACKUP_ROOT}/{slot}"
    done, skipped = build(home, ws / target)
    _git("add", "--", target, *claimed, cwd=ws, check=True)
    ignored = _ignored(ws, target)
    skipped += [f"{name}：被 gitignore 擋掉，沒有進 git" for name in ignored]
    sent = {name: content for item in done for name, content in item.sent.items() if name not in ignored}
    if not github.staged(ws, target, *claimed):
        result = f"沒有變更（{len(done)} 個項目），不用提交。"
    else:
        message = f"全域設定備份（{slot}）{time.strftime('%Y-%m-%d')}\n\n由 assistant_speaker_for_c/backup.py 自動產生。"
        commit = _git("commit", "-q", "-m", message, "--", target, *claimed, cwd=ws)
        if commit.returncode != 0:
            result = f"提交失敗：{commit.stderr.strip()[:300]}"
        elif push:
            pushed = _push(ws)
            result = f"已提交並{PUSHED}" if pushed.returncode == 0 else f"已提交，但推送失敗：{pushed.stderr.strip()[:300]}"
        else:
            result = "已提交（沒有推送）。"
    if push and "失敗" not in result:
        result += _confirm(target, sent, GLOBAL_OURS)
    if skipped:
        result += f" 有 {len(skipped)} 個檔案沒有備份（疑似祕密、本機資訊、連結等），見 {target}/SKIPPED.md。"
    return result, skipped


def _confirm(target: str, sent: dict[str, str], ours: tuple[str, ...]) -> str:
    """target 是這次整個重建的資料夾，sent 和 ours 是裡面的檔案。"""
    return confirm.confirm(origin(), {f"{target}/{name}": content for name, content in sent.items()}, (target,), frozenset(f"{target}/{name}" for name in ours))


def _last_file() -> Path:
    return state.state_dir() / "backup-last.txt"


def _record(result: str) -> None:
    state.write_atomic(_last_file(), f"{time.strftime('%Y-%m-%d %H:%M:%S')} {result}\n")


def _last_result() -> str:
    """上次真的跑完的結果。最上面那一行如果是「這次略過」，不算。"""
    try:
        text = state.read_text(_last_file())
    except FileNotFoundError:
        return ""
    first, _, rest = text.partition("\n")
    return rest if first.endswith(BUSY) else text


def _forget_skipped() -> None:
    """備份專案或還原時，全域備份剛好輪到就會略過。做完了，畫面要回到上次的結果，不能一直停在「這次略過」。"""
    if _last_file().exists() and (last := _last_result()) != state.read_text(_last_file()):
        state.write_atomic(_last_file(), last)


# ---- 專案備份（使用者叫了才跑） ----

PROJECT_ROOT = "project_backup"
PROJECT_FILES = ("CLAUDE.md", "CLAUDE.local.md", "skills-lock.json", ".claude/settings.json")  # skills-lock.json 是外部 skill 的安裝清單；settings.json 掛著專案的 hook 和權限
PROJECT_HOOKS = ".claude/hooks"  # 專案的 hook 程式
PROJECT_TIMES = "project-backups.json"  # 狀態資料夾裡，記各專案上次備份成功的時間
PROJECT_SKILLS = ".claude/skills"  # 專案層級 skill


def _stored_path(rel: Path) -> Path:
    """全域 gitignore 擋掉的名稱在備份裡換個名字，不然檔案寫了卻進不了 git：
    .claude/ 存成 claude/（跟全域備份同一個寫法），CLAUDE.local.md 存成 CLAUDE.local.md.txt。"""
    parts = rel.parts
    if parts and parts[0] == ".claude":
        return Path("claude", *parts[1:])
    return Path("CLAUDE.local.md.txt") if rel == Path("CLAUDE.local.md") else rel


def _original_path(stored: str) -> str:
    """_stored_path 反過來：備份裡的路徑 → 在專案裡的路徑。"""
    return "CLAUDE.local.md" if stored == "CLAUDE.local.md.txt" else f".{stored}" if stored.startswith("claude/") else stored


def left_out(project: Path) -> list[str]:
    """專案的 .claude/ 裡沒有備份的。沒有用 git 的專案整個資料夾都備份，不算。"""
    folder = project / ".claude"
    if not folder.is_dir() or project_files.wanted(project):
        return []
    return sorted(f".claude/{path.name}" for path in folder.iterdir() if path.name not in ("skills", "hooks", "settings.json", "worktrees", ".DS_Store"))


LOCAL_PATCH_FILES = ("LOCAL-PATCHES.md",)  # 外部 skill 裡記錄本機修改的檔，仍要備份


def external_skills(project: Path) -> dict[str, str]:
    """從外面安裝、可以重新安裝的專案層級 skill：名稱 → 來源說明。不是使用者自己寫的，不備份內容。

    判斷依據（任一成立）：列在專案根目錄的 skills-lock.json；SKILL.md 開頭標了 version；標了 agent_created: false。
    """
    found: dict[str, str] = {}
    try:
        lock = json.loads((project / "skills-lock.json").read_text(encoding="utf-8")).get("skills", {})
    except (FileNotFoundError, ValueError, AttributeError):
        lock = {}
    folder = project / PROJECT_SKILLS
    if not folder.is_dir():
        return found
    for skill in sorted(p for p in folder.iterdir() if p.is_dir() and not p.name.startswith(".")):
        if skill.name in lock and isinstance(lock[skill.name], dict):
            found[skill.name] = f"skills-lock.json：{lock[skill.name].get('source', '來源未記')}"
            continue
        head = (_text(skill / "SKILL.md") or "")[:1500]
        front = head.split("---", 2)[1] if head.startswith("---") and head.count("---") >= 2 else ""
        version = re.search(r"^version:\s*(\S+)", front, re.M)
        if version:
            found[skill.name] = f"外部套件，版本 {version.group(1)}"
        elif re.search(r"^agent_created:\s*false\s*$", front, re.M):
            found[skill.name] = "外部取得（見該 skill 的 README 或 LICENSE）"
    return found


def project_backup(project: Path, push: bool = True) -> str:
    """把一個專案的 CLAUDE.md、專案層級 skill 和 hook 備份到 project_backup/<平台>/<專案資料夾名稱>/。只動自己這台的那一份。
    沒有用 git 的專案，整個資料夾的檔案也備份，見 project_files.py。"""
    try:
        files = _files_backup(project.resolve()) if push else None
        with _backup_lock():
            result = _project_backup_locked(project, push, files)
            if "失敗" in result and _discard_broken():
                result = _project_backup_locked(project, push, files)
        _show(result)
    except TimeoutError:
        return f"{project.name}：另一個備份正在執行，這次略過，請稍後再試。"
    except BackupError as error:
        result = f"{project.name}：備份失敗：{error}"
    if "失敗" in result:
        state.notify("語音助教：專案備份", result)
    return result


def _files_backup(project: Path) -> dict | None:
    """沒有用 git 的專案，整個資料夾的檔案。可能要傳很久，所以不拿備份的鎖，全域備份時間到了才不會略過。"""
    if state.is_off_limits(project) or not project.is_dir() or project == REPO.parent.resolve() or not project_files.wanted(project):
        return None
    _require_private(origin())
    with _backup_lock():
        slot = github.slot(workspace())  # 對齊過才知道這台的位置
    try:
        return {**project_files.backup(project, slot), "slot": slot}
    except github.GitHubError as error:
        raise BackupError(str(error)) from error


def project_backup_times() -> dict[str, float]:
    """各專案上次備份成功的時間。內容沒變時不會有新的提交，所以不能只看 git 紀錄。"""
    try:
        data = json.loads(state.read_text(state.state_dir() / PROJECT_TIMES))
    except (FileNotFoundError, ValueError):  # 讀不到的不算空的：再寫回去會蓋掉其他專案的時間
        return {}
    return data if isinstance(data, dict) else {}


def _mark_project_backup(name: str) -> None:
    """呼叫時已經拿著備份鎖，不會跟另一個備份互相蓋掉。"""
    times = project_backup_times() | {name: time.time()}
    state.write_atomic(state.state_dir() / PROJECT_TIMES, json.dumps(times, ensure_ascii=False, indent=2))


def _project_contents(project: Path, home: Path) -> tuple[dict[str, str], list[str], dict[str, str]]:
    """一個專案要備份的內容：備份裡的路徑 → 內容、沒有備份的檔案與原因、從外面安裝的 skill。"""
    skipped: list[str] = []
    contents: dict[str, str] = {}
    external = external_skills(project)
    sources = [project / f for f in (*PROJECT_FILES, PROJECT_HOOKS)]
    skills_dir = project / PROJECT_SKILLS
    if skills_dir.is_dir():
        for skill in sorted(p for p in skills_dir.iterdir() if not p.name.startswith(".")):
            if _is_link(skill):  # 本體不在這個專案裡
                skipped.append(f"{PROJECT_SKILLS}/{skill.name}：是連結")
            elif skill.name in external:  # 外部 skill 只留本機修改紀錄
                sources += [skill / f for f in LOCAL_PATCH_FILES if (skill / f).exists()]
            else:
                sources.append(skill)
    for src in sources:
        files, refused = collect(src)
        if src.exists() and not src.resolve().is_relative_to(project):
            files, refused = [], [(src, "是連結，指到專案以外")]
        skipped += [f"{path.relative_to(project).as_posix()}：{why}" for path, why in refused]
        for path in files:
            rel = Path(path.relative_to(project).as_posix())
            text = _text(path)
            if text is None:
                skipped.append(f"{rel}：不是文字檔")
            elif find_secret(text):
                skipped.append(f"{rel}：看起來含有金鑰或權杖")
            elif found := find_local_info(text.replace(str(home), "")):
                skipped.append(f"{rel}：含有本機資訊（{'、'.join(found)}）")
            else:
                contents[_stored_path(rel).as_posix()] = _hide_home(text, home)
    return contents, skipped, external


def project_changes(name: str) -> dict:
    """跟上次備份的內容比對，看這個專案要不要再備份。只讀不寫，也不碰 git。"""
    project = project_path(name)
    if state.is_off_limits(project) or not project.is_dir():
        return {"name": name, "state": "gone", "files": []}
    contents, _, _ = _project_contents(project.resolve(), _home())
    saved_at = output_root() / project_dir() / name
    saved = {
        path.relative_to(saved_at).as_posix(): (_text(path) or "")
        for path in saved_at.rglob("*") if path.is_file() and path.relative_to(saved_at).as_posix() not in OURS
    }
    files = sorted(rel for rel in contents.keys() | saved.keys()
                   if (contents.get(rel, "").replace("\r\n", "\n") != saved.get(rel, "") or (rel in contents) != (rel in saved))
                   and not (rel not in saved and _too_long(saved_at / rel)))  # 再備份一次也放不進去
    if project_files.wanted(project.resolve()):
        files = list(dict.fromkeys(files + project_files.changes(project.resolve())))
    return {"name": name, "state": "changed" if files else "same", "files": files}


OURS = ("README.md", project_files.LISTING)  # 專案備份的資料夾裡，由程式產生的
SKIPPED_TITLE = "## 沒有備份的檔案"
SKIPPED_SHOWN = 3  # 結果裡最多寫出幾個，其他的看 README


def _skipped_before(out: Path) -> set[str]:
    """上次備份的 README 列出來的「沒有備份的檔案」。"""
    listed = (_text(out / "README.md") or "").partition(f"\n{SKIPPED_TITLE}")[2]
    return {line[2:] for line in listed.splitlines() if line.startswith("- ")}


def _skipped_note(skipped: list[str], before: set[str], target: str) -> str:
    """只寫出上次沒說過的。每次都一樣的整串印出來，真的該看的那一個反而會被蓋過去。"""
    if not skipped:
        return ""
    where = f"，清單在 {target}/README.md。"
    new = [one for one in skipped if one not in before]
    if not new:
        return f" 有 {len(skipped)} 個檔案沒有備份，跟上次一樣{where}"
    new.sort(key=lambda one: one.endswith("：不是文字檔"))  # 疑似金鑰、本機資訊的先寫
    more = f"…等 {len(new)} 個" if len(new) > SKIPPED_SHOWN else ""
    return f" 有 {len(skipped)} 個檔案沒有備份，這次新增的：{'；'.join(new[:SKIPPED_SHOWN])}{more}{where}"


def _project_backup_locked(project: Path, push: bool, files: dict | None = None) -> str:
    project = project.resolve()
    home = _home()
    if state.is_off_limits(project):
        return f"{project.name} 列在不碰的資料夾，沒有備份。"
    if not project.is_dir():
        return f"找不到資料夾：{_hide_home(str(project), home)}"
    if project == REPO.parent.resolve():
        return f"{project.name} 就是這份程式本身，不用另外備份。"
    name = project.name
    if push:
        _require_private(origin())
    ws = workspace()
    slot, claimed = github.claim(ws)
    target = f"{PROJECT_ROOT}/{slot}/{name}"
    out = ws / target
    before = _skipped_before(out)
    state.clear_tree(_long(out))
    contents, skipped, external = _project_contents(project, home)
    copied = [stored for stored, text in contents.items() if _save(out / stored, text)]
    for stored in copied:
        if _executable(project / _original_path(stored)):
            (out / stored).chmod(0o755)
    skipped += [f"{stored}：路徑太長" for stored in contents if stored not in copied]
    if files:
        skipped = list(dict.fromkeys(skipped + [f"{rel}：{why}" for rel, why in files["refused"].items()]))
    if not copied and not skipped and not external and not files:
        return f"{name} 沒有 CLAUDE.md、專案層級 skill 或 hook，沒有東西要備份。"
    codebase = state.codebase_dir().resolve()
    if project.is_relative_to(codebase):
        rel_project = f"{CODEBASE_PREFIX}/{project.relative_to(codebase).as_posix()}（{CODEBASE_PREFIX} 是放專案的資料夾）"
    else:
        rel_project = _hide_home(str(project), home).replace(HOME_TOKEN, "~")
    out.mkdir(parents=True, exist_ok=True)
    listing = "\n".join(f"- `{c}`" for c in copied) or "- （無）"
    external_text = "\n".join(f"- `{n}`：{src}" for n, src in external.items()) or "- （無）"
    skipped_text = "\n".join(f"- {s_}" for s_ in skipped) or "- （無）"
    left = "\n".join(f"- `{one}`" for one in left_out(project)) or "- （無）"
    whole = ""
    if files:
        _write(out / project_files.LISTING, json.dumps({"bytes": files["bytes"], "files": files["files"]}, ensure_ascii=False, indent=0) + "\n")
        whole = f"""## 整個專案的檔案

這個專案沒有用 git，所以整個資料夾也備份了：{files["count"]} 個檔案，{project_files.amount(files["bytes"])}，清單在 `{project_files.LISTING}`。
檔案在同一個 repo 的 `{project_files.ref(slot, name)}`，不在分支上，一般下載這個 repo 時不會跟著下載。可以重新安裝或產生的（node_modules、.venv 等）沒有放。
還原：`backupctl project-restore {name}`，只補上沒有的檔案。或自己拿：`git fetch <這個 repo 的網址> {project_files.ref(slot, name)}`，再 `git checkout FETCH_HEAD`。

"""
    machine = {"mac": "Mac", "windows": "Windows"}.get(slot, slot)
    _write(
        out / "README.md",
        f"""# {name} 的專案設定備份（{machine}）

由 assistant-speaker-for-c 的 `backupctl project` 在 {machine} 那台產生（使用者叫了才跑），每次整個重建，不要手改。
每台各自存：同一個 repo 底下 `project_backup/mac/`、`project_backup/windows/` 分開（同一種系統的第二台是 mac-2、windows-2），互不覆蓋。

- 原本的位置：`{rel_project}`
- 內容：專案根目錄的 CLAUDE.md（及 CLAUDE.local.md、skills-lock.json）、專案的 hook 和設定（`.claude/hooks/`、`.claude/settings.json`），以及使用者自己寫的專案層級 skill（`.claude/skills/`）。`.claude/` 在這裡存成 `claude/`，因為原名會被全域 gitignore 擋掉。
  從外面安裝的 skill 不備份內容，只列在下面，還原時重新安裝；它們若有本機修改紀錄（LOCAL-PATCHES.md）則一併備份。
  這些檔案照規則不進專案自己的 git，所以備份在這裡。
- 還原：先把專案下載回原本的位置，再執行 `backupctl project-restore {name}`：先列出會做什麼，加 `--apply` 才寫入。自己放的話，把這個資料夾裡除了 README.md 和 {project_files.LISTING} 以外的檔案，照相同的相對路徑放回專案資料夾，`claude/` 放回 `.claude/`，`CLAUDE.local.md.txt` 改回 `CLAUDE.local.md`（原名會被全域 gitignore 擋掉）；內容裡的 `{HOME_TOKEN}` 換成新電腦的家目錄。

{whole}## 備份到的檔案

{listing}

## `.claude/` 裡沒有備份的（還原後需要的話自己重做）

{left}

## 外部安裝的 skill（沒有備份內容，要重新安裝）

{external_text}

{SKIPPED_TITLE}（不是文字檔、疑似祕密、本機資訊或連結，請自己處理）

{skipped_text}
""",
    )
    _git("add", "-A", "--", target, *claimed, cwd=ws, check=True)
    ignored = _ignored(ws, target)
    saved = len(copied) - len(set(ignored) & set(copied))
    sent = {rel: confirm.blob(text.encode("utf-8")) for rel, text in contents.items() if rel in copied and rel not in ignored}
    if not github.staged(ws, target, *claimed):
        result = f"{name}：沒有變更（{saved} 個檔案）。"
    else:
        commit = _git("commit", "-q", "-m", f"專案設定備份（{slot}）：{name}", "--", target, *claimed, cwd=ws)
        if commit.returncode != 0:
            return f"提交失敗：{commit.stderr.strip()[:300]}"
        if push:
            try:
                pushed = _push(ws)
                problem = "" if pushed.returncode == 0 else pushed.stderr.strip()[:300] or "沒有說明原因"
            except github.GitHubError as error:  # 等太久
                problem = str(error)
            if problem:  # 沒推上去就不算備份成功；提交也拿掉，畫面才不會把它當成有備份
                _git("reset", "-q", "--hard", f"origin/{_default_branch()}", cwd=github.clone_of(ws))
                return f"{name}：備份失敗，沒有推上 GitHub，請稍後再備份一次：{problem}"
        result = f"{name}：已備份 {saved} 個檔案" + (f"（外部 skill {len(external)} 個只記來源）" if external else "") + (
            f"並{PUSHED}" if push else "（沒有推送）。")
    if files and files["changed"]:
        result += f"這個專案沒有用 git，整個資料夾也備份了：這次傳了 {project_files.amount(files['sent'])}，一共 {files['count']} 個檔案、{project_files.amount(files['bytes'])}，都從 GitHub 下載回來核對過。"
    elif files:
        result += f"整個資料夾的 {files['count']} 個檔案也沒有變更。"
    if push:
        result += _confirm(target, sent, OURS)  # 不一樣會拋錯，不能記成備份過了
    _mark_project_backup(name)
    result += _skipped_note(skipped, before, target)
    if ignored:  # README 寫好之後才知道，清單裡沒有，所以每次都寫出來
        result += f" 有 {len(ignored)} 個檔案被 gitignore 擋掉，沒有進 git：" + "；".join(ignored)
    return result


def project_path(name: str) -> Path:
    """專案名稱（例如 my-project）對到 Codebase 資料夾底下的 <名稱>；給路徑就直接用路徑。"""
    if "/" in name or "\\" in name or name.startswith("~") or Path(name).is_absolute():
        return Path(name).expanduser()
    return state.codebase_dir() / name


def manual(args: list[str]) -> int:
    """/assistant-speaker-for-c-backup 的入口：global 是全域備份，其他是專案名稱，可以混著、一次帶多個。

    手動備份不看總開關（總開關管的是每天中午的自動備份）。
    """
    names = [a for a in args if not a.startswith("--")]
    if not names:
        print("要備份什麼？global 是全域備份，或給專案名稱，例如：/assistant-speaker-for-c-backup global my-project other-project")
        return 1
    push = "--no-push" not in args
    if any(n.lower() == "global" for n in names):
        print("全域：" + run(push=push))
    for name in dict.fromkeys(n for n in names if n.lower() != "global"):
        path = project_path(name)
        if not path.is_dir():
            print(f"{name}：找不到 {path}，沒有備份。")
            continue
        print(project_backup(path, push=push))
    return 0


# ---- 還原 ----


def _encode(path: Path) -> str:
    return re.sub(r"[^A-Za-z0-9-]", "-", str(path))


def restore_plan(home: Path, backup: Path) -> tuple[list[tuple[Path, Path]], list[str]]:
    plan: list[tuple[Path, Path]] = []
    refused: list[str] = []
    for entry in json.loads((backup / "MANIFEST.json").read_text(encoding="utf-8"))["items"]:
        found, wrong = entry_plan(entry, home, backup)
        plan += found
        refused += wrong
    return plan, refused


def _place_for(entry: dict, home: Path) -> Path | None:
    """MANIFEST 的一項在這台的位置，由項目名稱決定，跟備份時收的是同一個地方。裡面寫的 source 只給人看：
    照著它放，改過的備份就能寫到家目錄的任何地方。備份不會有的項目是 None。"""
    kind, _, name = entry["key"].partition(":")
    if kind == "memory":
        rel_project = entry.get("project", "~").removeprefix("~").lstrip("/")
        return home / ".claude" / "projects" / _encode(_project_dir(rel_project, home)) / "memory"
    if kind == "skill":
        return home / _skill_item(name).source if name and Path(name).name == name and _own_skill(name) else None
    return next((home / item.source for item in _fixed_items() if item.key == entry["key"]), None)


def _linked(path: Path, home: Path) -> bool:
    """在連結的 skill 裡（例如語音助教自己的，指到程式）：跟著寫過去，改到的是別的地方的檔案。"""
    skills = home / ".claude" / "skills"
    return any(_is_link(part) for part in (path, *path.parents) if part != skills and part.is_relative_to(skills))


def entry_plan(entry: dict, home: Path, backup: Path) -> tuple[list[tuple[Path, Path]], list[str]]:
    """MANIFEST 的一項：（備份裡的檔案 → 這台要放的位置），以及不能放的和原因。"""
    if entry["key"] == "plugin-sources":
        return [], []
    place = _place_for(entry, home)
    if place is None:
        return [], [f"{entry['key']}（位置不對）"]
    src_dir = backup / entry["backup"]
    plan, refused = [], []
    for rel in entry["files"]:
        src, dst = (src_dir / rel, place / rel) if src_dir.is_dir() else (src_dir, place)
        if ".." in dst.parts or not dst.is_relative_to(place) or not src.resolve().is_relative_to(backup.resolve()):
            refused.append(f"{entry['key']} 的 {rel}（位置不對）")
        elif _linked(dst, home):
            refused.append(f"{entry['key']} 的 {rel}（這台的是連結）")
        elif _too_long(dst):  # 照放會做到一半出錯，後面的都拿不回來
            refused.append(f"{entry['key']} 的 {rel}（路徑太長）")
        elif src.is_file():
            plan.append((src, dst))
    return plan, refused


UNWRITABLE = "檔案是唯讀的，或正被別的程式使用"


def _put_back(target: Path, text: str, executable: bool, keep: Path) -> None:
    """換掉這台的一個檔案，原本的先留一份在 keep；沒有就新增。中途失敗時原本的還在，權限也照原本的。

    唯讀或正被別的程式開著時拋 PermissionError：呼叫的地方只少放這一個，後面的照樣放。"""
    real = _long(target.resolve())  # 有人把設定檔做成連結，指到自己管理的資料夾：換掉內容，不要換掉連結
    real.parent.mkdir(parents=True, exist_ok=True)
    mode = 0o644
    if real.exists():
        if not os.access(real, os.W_OK):  # Mac 上換檔案不管唯讀，要自己看
            raise PermissionError(errno.EACCES, UNWRITABLE)
        mode = stat.S_IMODE(real.stat().st_mode)
        keep = _long(keep)
        keep.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(real, keep)
    state.write_atomic(real, text)
    real.chmod(mode | (mode & 0o444) >> 2 if executable else mode)  # 可以讀的人才可以執行


def diff_lines(old: str, new: str) -> list[str]:
    """差在哪幾行，疑似含金鑰的不顯示。"""
    lines = difflib.unified_diff(old.splitlines(), new.splitlines(), "這台現在的", "備份裡的", lineterm="", n=1)
    return ["（這一行疑似含金鑰，不顯示）" if find_secret(line) else line for line in lines]


def _show_diff(old: str, new: str) -> None:
    """settings.json、hook 和 git 設定都能決定之後執行什麼，還原前要看得到差在哪。"""
    lines = diff_lines(old, new)
    for line in lines[:80]:
        print(f"    {line}")
    if len(lines) > 80:
        print(f"    …還有 {len(lines) - 80} 行")


def _keep_guard(text: str, home: Path) -> str:
    """換掉 settings.json 時，這台開著的金鑰檔防護要留著。"""
    from assistant_speaker_for_c import install

    if not install.guard_state(home)[0]:
        return text
    try:
        settings = install._parse(text.encode("utf-8"))
        return json.dumps(install.keep_guard(settings, home), ensure_ascii=False, indent=2) + "\n"
    except ValueError as error:
        raise BackupError(f"備份裡的 Claude Code 設定檔{error}，沒有還原：放回來的話，這台開著的金鑰檔防護會失效。") from None


def restore(apply: bool, source: str | None = None) -> int:
    home = _home()
    if source and not github.system(source):
        print("--from 只能是 mac、windows，或 windows-2 這種同一種系統的另一台。")
        return 1
    if source and github.system(source) != state.platform_name() and apply:
        # 另一台的 settings.json 寫的是那台的 hook 路徑，記憶資料夾名稱也依那台的路徑編碼，直接套用會裝壞。
        print(f"--from {source} 只能預覽，不能 --apply：兩台的路徑與 hook 指令不同。要用的項目請手動挑出來改好再放。")
        return 1
    try:
        with _backup_lock():
            return _restore_locked(home, source, apply)
    except TimeoutError:
        print("另一個備份正在執行，請稍後再試。")
    except BackupError as error:
        print(error)
    return 1


def _restore_locked(home: Path, source: str | None, apply: bool) -> int:
    workspace()  # 剛裝好時這台還沒有備份，先從 GitHub 拿
    source = source or github.source(output_root(), BACKUP_ROOT)
    backup = _long(output_root() / BACKUP_ROOT / source)  # 有備份工作區就讀它（跟遠端同步，最新）
    if not (backup / "MANIFEST.json").exists():
        print(f"找不到 {BACKUP_ROOT}/{source}/MANIFEST.json，沒有可以還原的備份。")
        return 1
    print(f"用的是 {BACKUP_ROOT}/{source} 這一份。")
    stamp, left = time.strftime("%Y%m%d%H%M%S"), 0
    plan, refused = restore_plan(home, backup)
    for what in refused:
        print(f"略過：{what}")
    for src, dst in plan:
        shown = f"~/{dst.relative_to(home).as_posix()}" if dst.is_relative_to(home) else str(dst)
        saved = src.read_text(encoding="utf-8")
        text = _show_home(saved, home)
        here = _text(dst) if dst.exists() else None
        if here is not None and _hide_home(here, home) == saved:  # 用備份裡的寫法比：只差斜線不算不同
            print(f"相同，略過：{shown}")
            continue
        if shown == "~/.claude/settings.json":
            text = _keep_guard(text, home)
        action = "覆蓋（原檔先備份）" if dst.exists() else "新增"
        print(f"{action}：{shown}")
        if shown in ("~/.claude/settings.json", "~/.gitconfig") or shown.startswith("~/.claude/hooks/"):
            _show_diff(here or "", text)
        if apply:
            try:
                _put_back(dst, text, _executable(src), dst.with_name(f"{dst.name}.bak-{stamp}"))
            except PermissionError:
                left += 1
                print(f"  沒有放回去：{UNWRITABLE}")
    if not apply:
        print("\n以上只是預覽，沒有寫入任何檔案。確認後加 --apply 執行。")
    if left:
        print(f"\n有 {left} 個檔案沒有放回去，處理好再執行一次。")
    if github.system(source) == state.platform_name():
        from assistant_speaker_for_c import project_restore

        project_restore.print_missing(backup)
    return 1 if left else 0


def show_redo() -> int:
    """列出這台還缺什麼、要自己重做什麼。"""
    from assistant_speaker_for_c import project_restore

    try:
        with _backup_lock():
            tree = workspace()
            project_restore.print_missing(tree / BACKUP_ROOT / github.source(tree, BACKUP_ROOT))
    except TimeoutError:
        print("另一個備份正在執行，請稍後再試。")
        return 1
    except BackupError as error:
        print(error)
        return 1
    return 0


# ---- 每天中午的排程（Mac：launchd；Windows：工作排程器） ----

LABEL = "com.assistant-speaker-for-c.global-backup"
WINDOWS_TASK = "assistant-speaker-for-c\\global-backup"
WINDOWS_ARGS = ["-m", "assistant_speaker_for_c.backup", "run"]


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def schedule_installed() -> bool:
    if state.IS_WINDOWS:
        from assistant_speaker_for_c import winsched

        return winsched.exists(WINDOWS_TASK)
    return plist_path().exists()


def install_schedule() -> str:
    if state.IS_WINDOWS:
        from assistant_speaker_for_c import winsched

        return winsched.install(
            WINDOWS_TASK, WINDOWS_ARGS, daily_at="12:00",
            done="已排程：每天中午 12:00 備份（工作排程器）。",
        )
    python = state.venv_python()
    log = state.state_dir() / "backup-launchd.log"
    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key>
  <array><string>{python}</string><string>-m</string><string>assistant_speaker_for_c.backup</string><string>run</string></array>
  <key>WorkingDirectory</key><string>{REPO}</string>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin</string></dict>
  <key>StartCalendarInterval</key>
  <dict><key>Hour</key><integer>12</integer><key>Minute</key><integer>0</integer></dict>
  <key>StandardOutPath</key><string>{log}</string>
  <key>StandardErrorPath</key><string>{log}</string>
</dict>
</plist>
"""
    path = plist_path()
    problem = state.load_agent(path, plist)
    return f"排程載入失敗：{problem}" if problem else "已排程：每天中午 12:00 備份。"


def main(argv: list[str]) -> int:
    if sys.stdout is None:  # 排程用 pythonw 執行，沒有主控台：輸出與錯誤寫進狀態資料夾，不然失敗了沒人知道
        log = open(state.state_dir() / "backup-task.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log
        print(f"== {time.strftime('%Y-%m-%d %H:%M:%S')} backup {' '.join(argv)}")
    command = argv[0] if argv else "status"
    if command == "run":
        if not features.enabled("global_backup") and "--force" not in argv:
            print("總開關的「全域備份」是關的，沒有執行。用 /assistant-speaker-for-c 打開，或加 --force。")
            return 0
        print(run(push="--no-push" not in argv, wait=SCHEDULE_WAIT))
        from assistant_speaker_for_c.modeling import vault

        if "--no-push" not in argv and vault.started():
            print(vault.daily())
    elif command == "status":
        try:
            print(state.read_text(_last_file()).strip() or "還沒備份過。")
        except FileNotFoundError:
            print("還沒備份過。")
    elif command == "restore":
        source = argv[argv.index("--from") + 1] if "--from" in argv and argv.index("--from") + 1 < len(argv) else None
        return restore(apply="--apply" in argv, source=source)
    elif command == "redo":
        return show_redo()
    elif command == "project-restore":
        from assistant_speaker_for_c import project_restore

        return project_restore.main(argv[1:])
    elif command == "project":
        names = [a for a in argv[1:] if not a.startswith("--")]
        for target in [project_path(n) for n in names] or [Path.cwd()]:
            print(project_backup(target, push="--no-push" not in argv))
    elif command == "place":
        try:
            chosen = choose_place()
        except github.GitHubError as error:
            print(error)
            return 1
        print(f"備份放在 {chosen['owner']} 的 {chosen['repo']}" + ("（剛建立的私人 repo）。" if chosen["created"] else "。"))
        if features.enabled("global_backup"):
            print("「備份」和「全域備份」已經打開，每天中午 12:00 自動備份。要關掉的話，在 Claude Code 說「/assistant-speaker-for-c off 全域備份」或「/assistant-speaker-for-c off 備份」。")
        else:
            print("「備份」已經打開，要關掉的話，在 Claude Code 說「/assistant-speaker-for-c off 備份」。要每天中午自動備份全域設定，再說「/assistant-speaker-for-c on 全域備份」。")
    elif command == "manual":
        return manual(argv[1:])
    elif command == "install-schedule":
        result = install_schedule()
        print(result)
        return 1 if "失敗" in result else 0
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
