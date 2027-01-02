"""備份放在使用者自己的 GitHub：登入、找到或建立私人 repo，並記住這台選的帳號。

- 全域、專案、人物和設定都在同一個 repo（NAME）的同一個資料夾（INSIDE；空的就是整個 repo）裡。
- 選的帳號記在狀態資料夾的 backup-place.json。沒有這個檔就是還沒選，不會備份。
- 只用私人的 repo：備份裡有使用者的設定、記憶和角色圖。選的時候檢查一次，每次推送之前再檢查一次，免得後來被改成公開。
- 登入交給 GitHub 官方的 gh，憑證由它存進系統的鑰匙圈，這裡不讀也不存。安裝檔裡附了一份。
- 各種備份共用的 git 也在這裡：時限、檢查有沒有失敗、清掉當機留下的鎖定檔、認出壞掉的 clone。
- 每台電腦在備份裡的位置名稱也在這裡決定，同一種系統有兩台時才不會互相蓋掉，見 slot()。
"""

from __future__ import annotations

import contextlib
import itertools
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from assistant_speaker_for_c import state

NAME = "assistant-speaker-for-c-backup"
INSIDE = ""  # 程式的 repo 是公開的，備份不能放進去，另外有一個私人的 repo，整個都是備份
KEEP = ".gitkeep"  # git 記不住空資料夾，要靠這個檔案留著。整理備份的時候不能刪
# 備份要原封不動：使用者自己的全域忽略規則（例如不收 CLAUDE.md）、程式的 repo 的忽略和換行規則，都不能套用到裡面的檔案
RULES = {".gitignore": "!*\n.DS_Store\n", ".gitattributes": "* -text\n"}
DEVICE_PAGE = "https://github.com/login/device"
TIMEOUT = 60
_login: dict = {"running": False, "code": "", "error": ""}
_login_lock = threading.Lock()

README = """# 語音助教的備份

由語音助教自動建立和更新，不要手改。這個 repo 要保持私人：裡面有你的設定、Claude 的記憶和角色圖。Claude Code 的設定、記憶、專案的 CLAUDE.md、交接與用量紀錄備份前會掃描，看起來有金鑰的檔案會跳過。

- `global_backup/<平台>/`：Claude Code 的全域設定、自己寫的 skill、記憶
- `project_backup/<平台>/`：各專案的 CLAUDE.md、專案 skill 和 hook
- `refs/files/<平台>/<專案>`：沒有用 git 的專案，整個資料夾的檔案。不在分支上，下載這個 repo 時不會跟著下載
- `characters/`、`style-dna/`：做好的角色和畫風規格
- `settings/<平台>/`：語音助教的開關、聲音、外觀等設定
- `records-<平台>` 分支：做到一半的角色，以及打開開關才有的交接和用量紀錄，只留最新一份
- `refs/usage/<電腦代號>`：打開「用量在幾台電腦之間同步」才有的，每個對話的標題和用量，只留最新一份。不是分支
- `machines/`：每個 `<平台>` 是哪一台電腦的。平台是 mac 或 windows，同一種系統的第二台是 mac-2、windows-2

還原：裝好語音助教，在第一次設定時按「從備份拿回來」。備份裡沒有內容、要自己重做的（金鑰、MCP 連線、外掛等）也會列出來。
"""


class GitHubError(RuntimeError):
    pass


# ---- 放在哪裡 ----

def _record() -> Path:
    return state.state_dir() / "backup-place.json"


def place() -> dict | None:
    """這台選的帳號 owner，和備份的網址 url。還沒選就是 None。"""
    try:
        data = json.loads(state.read_text(_record()))
    except (FileNotFoundError, ValueError):
        return None
    return {**data, "url": _url(data["owner"], NAME)} if isinstance(data, dict) and data.get("owner") else None


def clone() -> Path:
    """備份在這台的那一份，內容跟 GitHub 上的一樣，見 modeling/vault.py。

    從 repo 執行的，就是 repo 裡那個同名的空資料夾（不進程式的 git）。裝好的程式更新時整個換掉，所以放在狀態資料夾；
    備份本來就在程式的 repo 裡的（INSIDE）也是，才不會碰到開發中的檔案。"""
    if INSIDE or state.packaged() or state.isolated():
        return state.state_dir() / NAME
    return state.REPO.parent / NAME


def refresh(url: str) -> str:
    """核對完之後要多跟使用者說的話。從 repo 執行時，backup.py 會讓 repo 裡的備份資料夾跟上；裝好的沒有別的地方要更新。"""
    return ""


def clone_of(folder: Path) -> Path:
    """放備份的資料夾在哪一份 clone 裡。"""
    return folder.parent if INSIDE and folder.name == INSIDE else folder


def empty(clone: Path) -> None:
    """清空，準備重新拿一份。資料夾本身和 KEEP 留著：從 repo 執行的，那是程式的 repo 裡的。"""
    from assistant_speaker_for_c.backup import _long

    for path in list(clone.iterdir()) if clone.is_dir() else []:
        if path.is_dir() and not path.is_symlink():
            state.remove_tree(_long(path))
        elif path.name != KEEP:
            with contextlib.suppress(OSError):  # Windows：檔案開著就刪不掉
                path.unlink()


def git_options() -> list[str]:
    """給 git 的額外設定：用 gh 登入的帳號連線，沒設定過名字的電腦也能提交；使用者自己設定的提交簽章和檢查程式不套用，
    背景執行時簽不成或被擋下，備份就會全部失敗。只影響備份，不改使用者的全域設定。"""
    chosen = place()
    if not chosen:
        return []
    options = []
    if program := gh():
        helper = "credential.https://github.com.helper"
        options += ["-c", f"{helper}=", "-c", f'{helper}=!"{Path(program).as_posix()}" auth git-credential']
    if chosen.get("email"):
        options += ["-c", f"user.name={chosen['name']}", "-c", f"user.email={chosen['email']}"]
    return [*options, "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]


# ---- gh 與 git ----

def gh() -> str | None:
    bundled = state.venv_python().with_name("gh.exe" if state.IS_WINDOWS else "gh")
    if bundled.is_file():
        return str(bundled)
    return shutil.which("gh") or next((p for p in ("/opt/homebrew/bin/gh", "/usr/local/bin/gh") if Path(p).is_file()), None)


def git_ready() -> bool:
    """Mac 沒裝 Command Line Tools 時 /usr/bin/git 只是個空殼，一執行就跳出安裝視窗，所以先問系統裝了沒。"""
    found = shutil.which("git")
    if found == "/usr/bin/git" and not state.IS_WINDOWS:
        return subprocess.run(["xcode-select", "-p"], capture_output=True).returncode == 0
    return bool(found)


def install_git() -> None:
    if state.IS_WINDOWS:  # 沒有系統自己的安裝視窗，畫面直接帶使用者去下載
        raise GitHubError("請到 https://git-scm.com/downloads/win 下載並安裝 Git。")
    subprocess.run(["xcode-select", "--install"], capture_output=True)  # 跳出系統自己的安裝視窗


def _run(*args: str) -> subprocess.CompletedProcess:
    program = gh()
    if not program:
        raise GitHubError("找不到 gh（GitHub 的登入工具）。請重新安裝語音助教。")
    try:
        return state.run_limited([program, *args], timeout=TIMEOUT, env={**os.environ, "GH_PROMPT_DISABLED": "1"})
    except subprocess.TimeoutExpired:
        raise GitHubError("GitHub 一直沒有回應，請確認網路後再試一次。") from None


# ---- 備份用的 git：全域備份（backup.py）和人物備份（modeling/vault.py）共用 ----

GIT_TIMEOUT = 120  # 秒，本機的指令
TRANSFER_TIMEOUT = 600  # 秒，clone、fetch、push。被中斷不會續傳，給得太短，內容一大就每次都從頭來、每次都失敗
TRANSFER_TOTAL = 1500  # 秒，一次備份的傳輸連重試加起來。Windows 的排程工作整個只有 2 小時，裡面要做全域和設定兩次備份
TRANSFERS = ("clone", "fetch", "push")
# 只抓主分支：每台電腦的 records-* 分支可能很大，別台用不到。寫成萬用字元，GitHub 上還是空的時候 fetch 才不會失敗
MAIN = "+refs/heads/main*:refs/remotes/origin/main*"
_budget = threading.local()


@contextlib.contextmanager
def transfer_budget():
    """這裡面的傳輸加起來最多 TRANSFER_TOTAL 秒。拿著備份的鎖時用，才不會一直重試、一直握著。"""
    _budget.until = time.monotonic() + TRANSFER_TOTAL
    try:
        yield
    finally:
        _budget.until, _budget.discarded = math.inf, False


def git(*args: str, cwd: Path, check: bool = False, text: str | None = None, env: dict[str, str] | None = None, timeout: float = GIT_TIMEOUT) -> subprocess.CompletedProcess:
    """check：一定要成功的指令，失敗就拋 GitHubError。不檢查的話，git 自己出錯會被當成「已經對齊」或「沒有變更」。
    text：從標準輸入給它的內容。env：另外加的環境變數。timeout 不管傳輸的指令，它們有自己的時限。"""
    if args[0] in TRANSFERS:
        timeout = max(0, min(TRANSFER_TIMEOUT, getattr(_budget, "until", math.inf) - time.monotonic()))
    try:
        done = state.run_limited(
            # 備份要原封不動：Windows 的 git 預設會改寫換行，拿回來的檔案就跟原本的不一樣；路徑太長的檔案則是略過不說。
            # 編碼：使用者把 git 設成別種時，提交訊息在 GitHub 上會是亂碼
            ["git", "-C", str(cwd), "-c", "core.autocrlf=false", "-c", "core.longpaths=true", "-c", "i18n.commitEncoding=UTF-8",
             *git_options(), *args], timeout=timeout,
            env={**_env(cwd), **(env or {})}, **({} if text is None else {"text": text}),
        )
    except subprocess.TimeoutExpired:
        raise GitHubError(f"git {args[0]} 等太久還沒做完，先停下來了。可能是 GitHub 沒有回應，或網路太慢。") from None
    if check and done.returncode != 0:
        raise _git_error(args[0], done)
    return done


def _env(cwd: Path) -> dict[str, str]:
    """背景執行時沒有人能輸入帳號密碼，直接失敗。

    CEILING：.git 壞掉的時候，git 會往上一層找別的 repo。家目錄本身是 repo 的人，對齊會丟掉他還沒提交的修改；
    從 repo 執行的，備份會跑進程式自己的 repo。"""
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CEILING_DIRECTORIES": str(clone_of(cwd).parent)}


def _git_error(command: str, done: subprocess.CompletedProcess) -> GitHubError:
    if ".lock" in done.stderr and "File exists" in done.stderr:
        return GitHubError("前一次的 git 沒有正常結束，留下了鎖定檔。過十幾分鐘再試一次，會自動清掉。")
    if "unable to unlink" in done.stderr or "failed to remove" in done.stderr:  # Windows：檔案開著就換不掉
        return GitHubError("有檔案正被別的程式使用，沒有做完。等一下再試一次。")
    return GitHubError(f"git {command} 失敗：{done.stderr.strip()[-160:]}")


def staged(tree: Path, *paths: str) -> bool:
    """add 之後有沒有要提交的。只有 0 和 1 是答案，其他的是 git 自己出錯，不能當成沒有變更。"""
    done = git("diff", "--cached", "--quiet", "--", *paths, cwd=tree)
    if done.returncode not in (0, 1):
        raise _git_error("diff", done)
    return done.returncode == 1


def start_clone(tree: Path, url: str) -> None:
    """準備一份還沒抓內容的 clone，接著用 MAIN 去 fetch。直接用 git clone 會連 records-* 分支一起抓。"""
    tree.mkdir(parents=True, exist_ok=True)
    git("init", "-q", "-b", "main", cwd=tree, check=True)
    git("remote", "add", "origin", url, cwd=tree, check=True)


def clear_stale_locks(tree: Path) -> bool:
    """git 寫到一半當機或被強制結束會留下鎖定檔（例如 index.lock），之後每個指令都失敗，所以動手之前先清。回傳有沒有清掉。

    要拿著備份的鎖才能叫。比所有時限都舊的才清：上一個程式死掉後，它開的 git 可能還在寫。"""
    folder = tree / ".git"
    if folder.is_file():  # worktree：這裡只有一行字，真正的在它指到的地方
        folder = tree / folder.read_text(encoding="utf-8").removeprefix("gitdir:").strip()
    elif (tree / "HEAD").is_file():  # 只有物件、沒有工作區的
        folder = tree
    cleared = False
    for path in folder.rglob("*.lock"):
        try:
            if path.stat().st_mtime < time.time() - max(GIT_TIMEOUT, TRANSFER_TIMEOUT):
                path.unlink()
                cleared = True
        except OSError:  # 剛好不見了，或還有 git 開著它
            pass
    return cleared


def broken(tree: Path) -> bool:
    """這份 clone 自己壞了：斷電或強制關機時，寫到一半的檔案會變成空白，之後每次都失敗。

    只看本機的檔案，所以連不上、沒登入、推送被拒絕時都不算；使用者的 git 設定檔看不懂也不算。會讀過每一個物件，失敗之後才問。"""
    try:
        return state.run_limited(
            ["git", "-C", str(tree), "-c", "core.longpaths=true", "-c", "safe.directory=*", "fsck", "--no-dangling", "--no-progress"],
            timeout=GIT_TIMEOUT, env={**_env(tree), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}).returncode != 0
    except subprocess.TimeoutExpired:  # 沒看完，不能確定
        return False


def discard_broken(clone: Path, tree: Path | None = None) -> bool:
    """失敗之後叫：是 clone 自己壞了就刪掉，回傳 True，再做一次就會重新拿一份。一次備份最多刪一次。

    clone 只能是程式自己建的，不能是使用者開發中的 repo。tree 是它底下的工作區，從那裡看兩邊都看得到。要拿著備份的鎖才能叫。"""
    if getattr(_budget, "discarded", False) or not (clone / ".git").exists():
        return False
    if not broken(tree if tree and (tree / ".git").exists() else clone):
        return False
    _budget.discarded = True
    state.log_error("github.clone", RuntimeError(f"{clone.name} 壞了，重新拿一份"))
    empty(clone)
    return True


# ---- 這台在備份裡的位置 ----
#
# 每台電腦的東西各放各的：settings/<位置>、global_backup/<位置>、project_backup/<位置>，和 records-<位置> 分支。
# 位置的名稱就是系統（mac、windows），同一種系統的第二台是 windows-2。machines/<位置> 記著它是哪一台的：
# 一個位置一個檔案，兩台同時認領不同的位置才不會衝突。

MACHINES = "machines"
AREAS = ("settings", "global_backup", "project_backup")


def _read_json(name: str) -> dict:
    try:
        data = json.loads(state.read_text(state.state_dir() / name))
    except (FileNotFoundError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def machine() -> dict:
    """這台的代號 id（隨機的，跟電腦名稱無關）。這個檔不能備份或還原，不然兩台會變成同一台。"""
    if (data := _read_json("machine.json")).get("id"):
        return data
    with state.FileLock("machine.lock", wait=10):
        if not (data := _read_json("machine.json")).get("id"):
            data = {"id": secrets.token_hex(16)}
            state.write_atomic(state.state_dir() / "machine.json", json.dumps(data, indent=1))
        return data


def _owners(tree: Path) -> dict[str, str]:
    """位置 → 那一台的代號。隱藏檔不算：使用者用 Finder 打開過，會留下 .DS_Store。"""
    return {path.name: who for path in (tree / MACHINES).glob("[!.]*") if path.is_file() and (who := state.read_text(path).strip())}


def slot(tree: Path) -> str:
    """這台在備份裡的位置；還沒認領過，就是備份時會認領的那一個：往後找空的，不會蓋掉別台的。tree 是放備份的資料夾。
    畫面每幾秒看一次，不開子程序。"""
    if not place():
        return state.platform_name()
    me = machine()["id"]
    own = [name for name, who in _owners(tree).items() if who == me]
    return min(own, key=lambda name: (len(name), name)) if own else _free(tree)


def _free(tree: Path) -> str:
    here, owners = state.platform_name(), _owners(tree)
    names = itertools.chain([here], (f"{here}-{number}" for number in itertools.count(2)))
    return next(name for name in names if name not in owners and not any((tree / area / name).exists() for area in AREAS))


def claim(tree: Path) -> tuple[str, list[str]]:
    """備份之前認領這台的位置。回傳位置，和要跟備份一起提交的檔案。"""
    name = slot(tree)
    if not place():
        return name, []
    if _owners(tree).get(name) != machine()["id"]:
        (tree / MACHINES).mkdir(exist_ok=True)
        (tree / MACHINES / name).write_text(machine()["id"] + "\n", encoding="utf-8", newline="\n")
    return name, [f"{MACHINES}/{name}"]


def computers(tree: Path, area: str) -> dict[str, str]:
    """同一種系統、在 area 備份過的每一台：代號 → 位置。沒有記代號的用位置的名稱代替。area 是 AREAS 的其中一個。"""
    here, owners = state.platform_name(), _owners(tree)
    names = sorted(path.name for path in (tree / area).glob(f"{here}*") if path.is_dir() and system(path.name) == here)
    return {owners.get(name, name): name for name in names}


def saved_at(tree: Path, area: str, name: str) -> int:
    """這個位置最近一次更新的時間。"""
    return int(git("log", "-1", "--format=%ct", "--", f"{area}/{name}", cwd=tree).stdout or 0)


def source(tree: Path, area: str, wanted: str = "") -> str:
    """還原用哪一個位置：使用者選的那一台（wanted，computers() 的代號）；沒選就用這台自己的，這台沒有就用同一種系統裡最近更新的。"""
    found = computers(tree, area)
    if wanted:
        return found.get(wanted, "-")  # 那一台在這裡沒有備份：給一個不會存在的位置，不能換成別台的
    return found.get(machine()["id"]) or max(found.values(), key=lambda name: saved_at(tree, area, name), default=slot(tree))


def system(name: str) -> str:
    """位置是哪一種系統的：windows-2 是 windows。不是位置的名稱就是空字串。"""
    found = re.fullmatch(r"(mac|windows)(-\d+)?", name)
    return found[1] if found else ""


# ---- 帳號與私人 repo ----

def account() -> dict | None:
    """目前登入的帳號；沒登入就是 None。連不上 GitHub 時拋 GitHubError，不能當成沒登入。"""
    if _run("auth", "token", "--hostname", "github.com").returncode != 0:  # 只看有沒有，輸出丟掉
        return None
    done = _run("api", "user")
    if done.returncode == 0:
        data = json.loads(done.stdout)
        return {"login": data["login"], "id": data["id"], "name": data.get("name") or data["login"]}
    if "401" in done.stderr:  # 憑證過期或被撤銷
        return None
    raise GitHubError(f"連不上 GitHub：{done.stderr.strip()[-160:]}")


def _private(owner: str, name: str) -> bool | None:
    """True 私人、False 公開、None 沒有這個 repo。"""
    done = _run("api", f"repos/{owner}/{name}")
    if done.returncode == 0:
        data = json.loads(done.stdout)
        return bool(data["private"]) if data["full_name"].lower() == f"{owner}/{name}".lower() else None  # 改名後會轉到別的 repo
    if "404" in done.stderr:
        return None
    raise GitHubError(f"連不上 GitHub：{done.stderr.strip()[-160:]}")


def _parts(url: str) -> tuple[str, str] | None:
    found = re.fullmatch(r"https://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?", url)
    return (found[1], found[2]) if found else None


def require_private(url: str) -> None:
    """推送之前確認目的地還是私人的。不是、或確認不了，就拋 GitHubError，不能推。"""
    parts = _parts(url)
    if not parts:
        raise GitHubError(f"{url} 不是 GitHub 的 repo，沒有備份。")
    private = _private(*parts)
    if private is None:
        raise GitHubError(f"找不到 {'/'.join(parts)}，或登入的帳號看不到它。沒有備份。")
    if not private:
        raise GitHubError(f"{'/'.join(parts)} 是公開的，沒有備份。請到 GitHub 改成私人。")


# ---- 登入：畫面顯示代碼，使用者在瀏覽器輸入 ----

def login() -> None:
    program = gh()
    if not program:
        raise GitHubError("找不到 gh（GitHub 的登入工具）。請重新安裝語音助教。")
    with _login_lock:
        if _login["running"]:
            return
        _login.update(running=True, code="", error="")
    threading.Thread(target=_log_in, args=(program,), daemon=True).start()


def _log_in(program: str) -> None:
    error = "登入沒有完成，請再試一次。"
    try:
        hidden = {"creationflags": subprocess.CREATE_NO_WINDOW} if state.IS_WINDOWS else {}
        process = subprocess.Popen(
            [program, "auth", "login", "--hostname", "github.com", "--git-protocol", "https", "--web", "--skip-ssh-key"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
            env={**os.environ, "GH_BROWSER": "true"}, **hidden)  # 網頁由畫面打開，使用者才看得到要輸入的代碼
        for line in process.stdout:
            if found := re.search(r"\b[A-Z0-9]{4}-[A-Z0-9]{4}\b", line):
                _login["code"] = found.group()
            elif "error" in line.lower() or "failed" in line.lower():
                error = f"登入沒有完成：{line.strip()[-160:]}"
        if process.wait() == 0:
            error = ""
    except Exception as problem:  # 背景執行緒的錯誤要回報到畫面，不然會一直等
        state.log_error("github.login", problem)
        error = f"登入沒有完成：{problem}"
    _login.update(running=False, code="", error=error)


# ---- 給畫面看的狀況、選定位置 ----

def _missing(owner: str) -> bool:
    """這個帳號還沒有放備份的 repo，要新建。"""
    private = _private(owner, NAME)
    if private is False:
        raise GitHubError(f"{owner}/{NAME} 是公開的，備份只能放私人的 repo。請到 GitHub 改成私人，或把它改名。")
    return private is None


def job() -> dict:
    return {**_login, "page": DEVICE_PAGE}


def status() -> dict:
    """會連網路，只在打開設定時查；登入進行中只回報進度。"""
    chosen = place()
    result = {"git": git_ready(), "login": "", "repo": NAME, "create": False, "problem": "", "job": job(),
              "place": {"owner": chosen["owner"], "repo": NAME} if chosen else None}
    if _login["running"] or not result["git"]:
        return result
    try:
        if user := account():
            result["login"] = user["login"]
            result["create"] = _missing(user["login"])
    except GitHubError as error:
        result["problem"] = str(error)
    return result


def connect() -> dict:
    """把備份位置定在目前登入的帳號；還沒有 repo 就建立一個私人的。回傳 place 和這次有沒有新建。"""
    user = account()
    if not user:
        raise GitHubError("還沒登入 GitHub。")
    owner = user["login"]
    created = _missing(owner)
    if created:
        done = _run("repo", "create", f"{owner}/{NAME}", "--private", "--description", "語音助教的備份，請保持私人")
        if done.returncode != 0:
            raise GitHubError(f"建立 {owner}/{NAME} 失敗：{done.stderr.strip()[-160:]}")
        if not _private(owner, NAME):
            raise GitHubError(f"{owner}/{NAME} 不是私人的，沒有拿來放備份。")
    chosen = {"owner": owner}
    if not _git_email():
        chosen.update(name=user["name"], email=f"{user['id']}+{owner}@users.noreply.github.com")
    before = state.read_text(_record()) if _record().exists() else None
    state.write_atomic(_record(), json.dumps(chosen, ensure_ascii=False, indent=2))
    try:
        _start(_url(owner, NAME))
    except GitHubError:
        _record().unlink() if before is None else state.write_atomic(_record(), before)
        raise
    return {"created": created, "owner": owner, "repo": NAME}


def _url(owner: str, name: str) -> str:
    return f"https://github.com/{owner}/{name}.git"


def _git_email() -> str:
    return state.run_hidden(["git", "config", "--global", "user.email"], capture_output=True, text=True).stdout.strip()


def _start(url: str) -> None:
    """空的 repo 先放一份說明：沒有任何提交就沒有主分支，備份對不齊。建到一半中斷過的，下次也從這裡接著做。"""
    def git(*args: str) -> subprocess.CompletedProcess:
        try:
            return state.run_limited(["git", "-C", folder, *git_options(), *args], timeout=TIMEOUT, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        except subprocess.TimeoutExpired:
            raise GitHubError("GitHub 一直沒有回應，請確認網路後再試一次。") from None

    with tempfile.TemporaryDirectory() as folder:
        heads = git("ls-remote", "--heads", url)
        if heads.returncode != 0:
            raise GitHubError(f"連不上 {url}：{heads.stderr.strip()[-160:]}")
        if heads.stdout.strip():
            return
        root = Path(folder) / INSIDE
        root.mkdir(exist_ok=True)
        for name, content in {"README.md": README, KEEP: "", **RULES}.items():
            (root / name).write_text(content, encoding="utf-8", newline="\n")
        for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-q", "-m", "說明這個備份的內容"), ("push", "-q", url, "HEAD:refs/heads/main")):
            done = git(*args)
            if done.returncode != 0:
                raise GitHubError(f"備份的 repo 準備失敗：{done.stderr.strip()[-160:]}")
