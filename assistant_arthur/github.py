"""備份放在使用者自己的 GitHub：登入、找到或建立私人 repo，並記住這台選的位置。

- 位置記在狀態資料夾的 backup-place.json。沒有這個檔就是還沒選，不會備份，也不會改用程式自己的 repo：那裡可能是公開的。
- 新使用者只有一個 repo，全域、專案、人物和設定都放在裡面。帳號裡已經有分成兩個的舊備份就沿用。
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

from assistant_arthur import state

NAME = "assistant-arthur-backup"
OLD_GLOBAL, OLD_CHARACTERS = "assistant-arthur", "assistant-arthur-characters"
DEVICE_PAGE = "https://github.com/login/device"
TIMEOUT = 60
_login: dict = {"running": False, "code": "", "error": ""}
_login_lock = threading.Lock()

README = """# 助教阿蛇的備份

由助教阿蛇自動建立和更新，不要手改。這個 repo 要保持私人：裡面有你的設定、Claude 的記憶和角色圖。Claude Code 的設定、記憶、專案的 CLAUDE.md、交接與用量紀錄備份前會掃描，看起來有金鑰的檔案會跳過。

- `global_backup/<平台>/`：Claude Code 的全域設定、自己寫的 skill、記憶
- `project_backup/<平台>/`：各專案的 CLAUDE.md 和專案 skill
- `characters/`、`style-dna/`：做好的角色和畫風規格
- `settings/<平台>/`：助教阿蛇的開關、聲音、外觀等設定
- `records-<平台>` 分支：做到一半的角色，以及打開開關才有的交接和用量紀錄，只留最新一份
- `machines/`：每個 `<平台>` 是哪一台電腦的。平台是 mac 或 windows，同一種系統的第二台是 mac-2、windows-2

還原：裝好助教阿蛇，在第一次設定時按「從備份拿回來」。
"""


class GitHubError(RuntimeError):
    pass


# ---- 這台選的位置 ----

def _record() -> Path:
    return state.state_dir() / "backup-place.json"


def place() -> dict | None:
    """這台的備份放在哪裡：owner，以及 global、characters 兩個網址。還沒選就是 None。"""
    try:
        data = json.loads(state.read_text(_record()))
    except (FileNotFoundError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("global") and data.get("characters") else None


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
        raise GitHubError("找不到 gh（GitHub 的登入工具）。請重新安裝助教阿蛇。")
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


def git(*args: str, cwd: Path, check: bool = False) -> subprocess.CompletedProcess:
    """check：一定要成功的指令，失敗就拋 GitHubError。不檢查的話，git 自己出錯會被當成「已經對齊」或「沒有變更」。"""
    timeout = GIT_TIMEOUT
    if args[0] in TRANSFERS:
        timeout = max(0, min(TRANSFER_TIMEOUT, getattr(_budget, "until", math.inf) - time.monotonic()))
    try:
        done = state.run_limited(
            # 備份要原封不動：Windows 的 git 預設會改寫換行，拿回來的檔案就跟原本的不一樣；路徑太長的檔案則是略過不說。
            # 編碼：使用者把 git 的輸出設成別種時，_taken() 會讀成亂碼
            ["git", "-C", str(cwd), "-c", "core.autocrlf=false", "-c", "core.longpaths=true", "-c", "i18n.commitEncoding=UTF-8",
             "-c", "i18n.logOutputEncoding=UTF-8", *git_options(), *args], timeout=timeout,
            env=_env(cwd),
        )
    except subprocess.TimeoutExpired:
        raise GitHubError(f"git {args[0]} 等太久還沒做完，先停下來了。可能是 GitHub 沒有回應，或網路太慢。") from None
    if check and done.returncode != 0:
        raise _git_error(args[0], done)
    return done


def _env(cwd: Path) -> dict[str, str]:
    """背景執行時沒有人能輸入帳號密碼，直接失敗。

    CEILING：.git 壞掉的時候，git 會往上一層找別的 repo。家目錄本身是 repo 的人，對齊會丟掉他還沒提交的修改。"""
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CEILING_DIRECTORIES": str(cwd.parent)}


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
    from assistant_arthur.backup import _long

    if getattr(_budget, "discarded", False) or not (clone / ".git").exists():
        return False
    if not broken(tree if tree and (tree / ".git").exists() else clone):
        return False
    _budget.discarded = True
    state.log_error("github.clone", RuntimeError(f"{clone.name} 壞了，重新拿一份"))
    state.remove_tree(_long(clone))
    return True


# ---- 這台在備份裡的位置 ----
#
# 每台電腦的東西各放各的：settings/<位置>、global_backup/<位置>、project_backup/<位置>，和 records-<位置> 分支。
# 位置的名稱就是系統（mac、windows），同一種系統的第二台是 windows-2。machines/<位置> 記著它是哪一台的：
# 不能放進 settings/<位置>，1.1.0 以前的版本每次都會把那裡整個重寫；一個位置一個檔案，兩台同時認領不同的位置才不會衝突。

MACHINES = "machines"
AREAS = ("settings", "global_backup", "project_backup")
BACKUPS = ("備份：", "全域設定備份（", "專案設定備份（")  # 每一版備份的提交都是這樣開頭；使用者自己在 GitHub 上改的不是


def _read_json(name: str) -> dict:
    try:
        data = json.loads(state.read_text(state.state_dir() / name))
    except (FileNotFoundError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def machine() -> dict:
    """這台的代號 id（隨機的，跟電腦名稱無關），和 before：第一次產生代號時，這台已經在哪些網址備份過。

    之後不再更新：還沒認領就中斷的備份，留下的跡象跟備份過一模一樣。檔案壞掉時也不看：跡象可能是這台用新位置備份時留下的。
    這個檔不能備份或還原，不然兩台會變成同一台。"""
    if (data := _read_json("machine.json")).get("id"):
        return data
    with state.FileLock("machine.lock", wait=10):
        if (data := _read_json("machine.json")).get("id"):
            return data
        chosen, path = place() or {}, state.state_dir() / "machine.json"
        before = {chosen[kind] for kind in ("global", "characters") if chosen and _used(kind)} if not path.exists() else ()
        data = {"id": secrets.token_hex(16), "before": sorted(before)}
        state.write_atomic(path, json.dumps(data, indent=1))
        return data


def _used(kind: str) -> bool:
    """以前的版本在這台備份成功過。只能看還原時不會出現的跡象，新電腦才不會認領到別台的位置。"""
    if kind == "characters":  # 還原也會寫這個時間，但寫的是整數
        return isinstance(_read_json("character-backup.json").get("time"), float)
    root = state.state_dir()
    try:
        last = state.read_text(root / "backup-last.txt")
    except FileNotFoundError:
        last = ""
    return "推上 GitHub。" in last or "沒有變更" in last or any(  # 上一次剛好失敗，或只備份過專案：看這台提交過沒有
        "\tcommit" in log.read_text(encoding="utf-8", errors="replace") for log in root.glob("program-repo/.git/worktrees/*/logs/HEAD"))


def _owners(tree: Path) -> dict[str, str]:
    """位置 → 那一台的代號。1.1.0 以前的版本不會記。"""
    return {path.name: who for path in (tree / MACHINES).glob("*") if path.is_file() and (who := state.read_text(path).strip())}


def slot(tree: Path, kind: str) -> str:
    """這台在這份備份裡的位置；還沒認領過，就是備份時會認領的那一個。tree 是 clone，kind 是 global 或 characters。

    系統的名稱沒有人的話，這台以前備份過、或那裡是空的才能用。其他的一律往後找空的，不會蓋掉別台的。畫面每幾秒看一次，不開子程序。"""
    here, chosen = state.platform_name(), place()
    if not chosen:
        return here
    me, owners = machine(), _owners(tree)
    if own := [name for name, who in owners.items() if who == me["id"]]:
        return min(own, key=lambda name: (len(name), name))
    if here not in owners and chosen[kind] in me["before"]:
        return here
    return _free(tree)


def _free(tree: Path) -> str:
    here, owners = state.platform_name(), _owners(tree)
    names = itertools.chain([here], (f"{here}-{number}" for number in itertools.count(2)))
    return next(name for name in names if name not in owners and not any((tree / area / name).exists() for area in AREAS))


def claim(tree: Path, kind: str) -> tuple[str, list[str], str]:
    """備份之前認領這台的位置。回傳位置、要跟備份一起提交的檔案，和換掉的舊位置（沒有換就是空字串，推上去之後交給 tell_moved）。"""
    name, left, changed = slot(tree, kind), "", []
    if not place():
        return name, [], ""
    if _taken(tree, name, *(f"{area}/{name}" for area in AREAS)):
        left, name = name, _free(tree)
        changed = [f"{MACHINES}/{left}", *_move(tree, left, name)]
        (tree / MACHINES / left).unlink()  # 搬完才能刪，_move() 要靠它看出哪些是別台寫的
    if _owners(tree).get(name) != machine()["id"]:
        (tree / MACHINES).mkdir(exist_ok=True)
        (tree / MACHINES / name).write_text(machine()["id"] + "\n", encoding="utf-8", newline="\n")
    return name, [f"{MACHINES}/{name}", *changed], left


def signed(message: str) -> str:
    """備份的提交要寫是哪一台做的，_taken() 才分得出來。"""
    return f"{message}\n\nmachine: {machine()['id']}"


def _taken(tree: Path, name: str, *paths: str) -> bool:
    """這台的位置 name 底下，paths 有沒有被別台寫過。1.1.0 以前的版本不知道有 machines/，比這台晚加入的話會寫進來。
    看得出來：這台認領之後，還有不是這台做的備份。"""
    if _owners(tree).get(name) != machine()["id"]:
        return False
    claimed = git("log", "-1", "--format=%H", "--", f"{MACHINES}/{name}", cwd=tree).stdout.strip()
    if not claimed:  # 剛認領，還沒提交
        return False
    log = git("log", "--format=%x1e%B", f"{claimed}..HEAD", "--", *paths, cwd=tree).stdout
    return any(one.startswith(BACKUPS) and f"machine: {machine()['id']}" not in one for one in log.split("\x1e"))


def _move(tree: Path, left: str, name: str) -> list[str]:
    """把 left 裡還是這台的東西搬到 name，回傳動過的路徑。留著的話，別台之後認領 left，兩台的東西就混在一起。

    專案一個一個看，只搬這台備份過的：以前的版本時代就共用一個位置的話，裡面也有別台的專案。"""
    from assistant_arthur import backup

    moved, project, times = [], AREAS[-1], backup.project_backup_times()
    mine = [path.name for path in (tree / project / left).glob("*") if saved_at(tree, f"{project}/{left}", path.name) <= times.get(path.name, 0)]
    units = [f"{area}/{{}}" for area in AREAS[:-1]] + [f"{project}/{{}}/{one}" for one in mine]
    for unit in units:
        old, new = unit.format(left), unit.format(name)
        if (tree / old).exists() and not _taken(tree, left, old):
            (tree / new).parent.mkdir(parents=True, exist_ok=True)
            try:
                (tree / old).rename(tree / new)
            except OSError:  # Windows：裡面有檔案開著就搬不走
                raise GitHubError("備份要換位置，但有檔案正被別的程式使用，沒有做完。等一下再試一次。") from None
            moved += [old, new]
    return moved


def tell_moved(left: str, name: str) -> None:
    """推上去之後才說，不然沒搬成也會說。全域和人物可能在兩個 repo 各搬一次，同樣的話只說一次。"""
    told = state.state_dir() / "backup-moved.txt"
    if not left or told.exists() and state.read_text(told) == f"{left} {name}":
        return
    state.notify("助教阿蛇：備份換了位置", f"有一台電腦用舊版把備份也放進 {left}，這台改放 {name}，不會再互相蓋掉。請確認每一台都更新到最新版。")
    state.write_atomic(told, f"{left} {name}")


def computers(tree: Path, kind: str, area: str) -> dict[str, str]:
    """同一種系統、在 area 備份過的每一台：代號 → 位置。沒有記代號的用位置的名稱代替。area 是 AREAS 的其中一個。

    同一台在兩個 repo 裡的位置可能不同，所以認代號。這台的位置被別台寫過，裡面就是別台的。"""
    own, here, owners = slot(tree, kind), state.platform_name(), _owners(tree)
    names = sorted(path.name for path in (tree / area).glob(f"{here}*") if path.is_dir() and system(path.name) == here)
    own_key = own if _taken(tree, own, f"{area}/{own}") else machine()["id"]
    return {own_key if name == own else owners.get(name, name): name for name in names}


def saved_at(tree: Path, area: str, name: str) -> int:
    """這個位置最近一次更新的時間。"""
    return int(git("log", "-1", "--format=%ct", "--", f"{area}/{name}", cwd=tree).stdout or 0)


def source(tree: Path, kind: str, area: str, wanted: str = "") -> str:
    """還原用哪一個位置：使用者選的那一台（wanted，computers() 的代號）；沒選就用這台自己的，這台沒有就用同一種系統裡最近更新的。"""
    found = computers(tree, kind, area)
    if wanted:
        return found.get(wanted, "-")  # 那一台在這裡沒有備份：給一個不會存在的位置，不能換成別台的
    return found.get(machine()["id"]) or max(found.values(), key=lambda name: saved_at(tree, area, name), default=slot(tree, kind))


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
        raise GitHubError("找不到 gh（GitHub 的登入工具）。請重新安裝助教阿蛇。")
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

def _find(owner: str) -> dict:
    """這個帳號要用哪些 repo。create：NAME 還不存在，要新建。"""
    own = _private(owner, NAME)
    if own is False:
        raise GitHubError(f"{owner}/{NAME} 是公開的，備份只能放私人的 repo。請到 GitHub 改成私人，或把它改名。")
    found = {"global": NAME, "characters": NAME}
    if own is None and _private(owner, OLD_CHARACTERS):
        found["characters"] = OLD_CHARACTERS
        if _private(owner, OLD_GLOBAL):  # 公開的是程式，不是備份
            found["global"] = OLD_GLOBAL
    return {**found, "create": own is None and NAME in found.values()}


def job() -> dict:
    return {**_login, "page": DEVICE_PAGE}


def status() -> dict:
    """會連網路，只在打開設定時查；登入進行中只回報進度。"""
    chosen = place()
    result = {"git": git_ready(), "login": "", "found": [], "create": False, "problem": "", "job": job(),
              "place": {"owner": chosen["owner"], "repos": _names(chosen)} if chosen else None}
    if _login["running"] or not result["git"]:
        return result
    try:
        if user := account():
            result["login"] = user["login"]
            found = _find(user["login"])
            result.update(found=list(dict.fromkeys([found["global"], found["characters"]])), create=found["create"])
    except GitHubError as error:
        result["problem"] = str(error)
    return result


def _names(chosen: dict) -> list[str]:
    return list(dict.fromkeys(url.rsplit("/", 1)[-1].removesuffix(".git") for url in (chosen["global"], chosen["characters"])))


def connect() -> dict:
    """把備份位置定在目前登入的帳號；還沒有 repo 就建立一個私人的。回傳 place 和這次有沒有新建。"""
    user = account()
    if not user:
        raise GitHubError("還沒登入 GitHub。")
    owner = user["login"]
    found = _find(owner)
    if found["create"]:
        done = _run("repo", "create", f"{owner}/{NAME}", "--private", "--description", "助教阿蛇的備份，請保持私人")
        if done.returncode != 0:
            raise GitHubError(f"建立 {owner}/{NAME} 失敗：{done.stderr.strip()[-160:]}")
        if not _private(owner, NAME):
            raise GitHubError(f"{owner}/{NAME} 不是私人的，沒有拿來放備份。")
    chosen = {"owner": owner, **{key: _url(owner, found[key]) for key in ("global", "characters")}}
    if not _git_email():
        chosen.update(name=user["name"], email=f"{user['id']}+{owner}@users.noreply.github.com")
    before = place()
    state.write_atomic(_record(), json.dumps(chosen, ensure_ascii=False, indent=2))
    try:
        if NAME in (found["global"], found["characters"]):
            _start(_url(owner, NAME))
    except GitHubError:
        _record().unlink() if before is None else state.write_atomic(_record(), json.dumps(before, ensure_ascii=False, indent=2))
        raise
    return {"created": found["create"], "owner": owner, "repos": _names(chosen)}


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
        (Path(folder) / "README.md").write_text(README, encoding="utf-8", newline="\n")
        # 使用者自己的全域忽略規則（例如不收 CLAUDE.md）不能擋掉備份
        (Path(folder) / ".gitignore").write_text("!*\n", encoding="utf-8", newline="\n")
        for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-q", "-m", "說明這個備份的內容"), ("push", "-q", url, "HEAD:refs/heads/main")):
            done = git(*args)
            if done.returncode != 0:
                raise GitHubError(f"備份的 repo 準備失敗：{done.stderr.strip()[-160:]}")
