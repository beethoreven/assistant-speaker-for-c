"""總開關：所有外掛功能集中在一個開關檔（狀態資料夾的 features.json），/assistant-speaker-for-c 控制台讀寫它。

規則：
- 新功能一律預設關閉（default=False），使用者開了才生效。
- 既有功能（語言檢查、交接紀錄、朗讀）上線前就一直在跑，預設維持開啟，避免更新後突然失效。
- 「朗讀」的總開關關掉時，每個 session 的 /speak on 都不生效；總開關打開時，仍要 session 自己 /speak on 才念。
- 開關可以分層（parent）：上一層關著時，下一層一律是關的，也不能打開；它原本的設定會留著，上一層打開就恢復。
- 有些開關連著 skill（skills）：關掉就把它們從 ~/.claude/skills 拿掉，打開再放回來。/assistant-speaker-for-c、/speak 是小助手本身，一直都在。
- 全新安裝只開小助手（start_fresh）；升級、重裝、還原備份的照原本的設定，沒寫到的用這裡的預設值。
- 每個功能實際跑一次就記下時間（runs.json），控制台列出「上次執行」。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path

from assistant_speaker_for_c import credential_guard, state

GUARD = credential_guard.KEY


@dataclass(frozen=True)
class Feature:
    key: str
    name: str
    what: str
    where: str
    default: bool
    parent: str = ""  # 上一層開關的 key
    tab: str = "overview"  # 開關放在儀表板的哪個頁籤
    skills: tuple[str, ...] = ()  # 跟著這個開關出現、消失的 skill


FEATURES: tuple[Feature, ...] = (
    Feature(
        "langcheck",
        "語言檢查",
        "回覆英文佔七成以上或簡體太多時，退回請 Claude 用繁體重寫",
        "hook-scripts/stop_hook.py、assistant_speaker_for_c/langcheck.py",
        True,
    ),
    Feature(
        "handoff",
        "交接紀錄",
        "每次回完話覆寫這個 session 的精簡交接檔，給下一個 session 接手，也能整理成工作日誌",
        "hook-scripts/stop_hook.py、assistant_speaker_for_c/handoff.py",
        True,
        skills=("handoff", "work-journal"),
    ),
    Feature(
        "speak",
        "朗讀",
        "session 用 /speak on 開了朗讀時，念回覆的三個固定區段",
        "hook-scripts/stop_hook.py、hook-scripts/prompt_hook.py、assistant_speaker_for_c/speech.py",
        True,
        tab="interaction",
    ),
    Feature(
        "step_announce",
        "念步驟名稱",
        "朗讀開著時，任務清單換到下一步就念「開始下一步：某某」",
        "hook-scripts/step_hook.py、assistant_speaker_for_c/steps.py",
        False,
        parent="speak",
        tab="interaction",
    ),
    Feature(
        "avatar",
        "桌面人物",
        "在桌面顯示 2D 人物：朗讀時由它說話、對嘴、換表情；沒開朗讀時安靜待著。跟直接點開或結束 App 一樣",
        "assistant_speaker_for_c/avatar.py、App 本身（repo 的 mac/、windows/）",
        False,
        tab="interaction",
    ),
    Feature(
        "avatar_chat",
        "跟人物對話",
        "在人物旁邊對 Claude 說話、回答 Claude 的問題和權限詢問；開新對話會打開 Claude 桌面版，在那裡按 Enter 送出。打開之後新開的對話才有",
        "assistant_speaker_for_c/avatar.py、mod/、~/.claude/settings.json 的 PermissionRequest hook",
        False,
        parent="avatar",
        tab="interaction",
    ),
    Feature(
        "backup",
        "備份",
        "把 Claude Code 的全域設定、專案的 CLAUDE.md 和 skill、做好的角色，備份到自己 GitHub 上的私人 repo；skill 的分類會在你的幾台電腦之間自動同步",
        "assistant_speaker_for_c/backup.py、assistant_speaker_for_c/modeling/vault.py、assistant_speaker_for_c/category_sync.py",
        True,
        skills=("assistant-speaker-for-c-backup",),
    ),
    Feature(
        "global_backup",
        "全域備份",
        "每天中午 12:00 自動備份 Claude Code 的全域設定、記憶和自己寫的 skill，有變更才推上 GitHub",
        "assistant_speaker_for_c/backup.py、排程（Mac：~/Library/LaunchAgents/com.assistant-speaker-for-c.global-backup.plist；"
        "Windows：工作排程器 \\assistant-speaker-for-c\\global-backup）",
        False,
        parent="backup",
    ),
    Feature(
        "records_backup",
        "備份交接與用量紀錄",
        "把交接紀錄、待辦和用量紀錄也備份到同一個私人 repo。裡面有對話標題和你交代過的事；GitHub 上只留最新一份",
        "assistant_speaker_for_c/settings_backup.py、assistant_speaker_for_c/modeling/vault.py",
        False,
        parent="global_backup",
    ),
    Feature(
        "usage",
        "用量紀錄",
        "看每個對話用了多少 token、約占上限多少，也能替一段工作單獨結算；打開用量頁才算，不花 token",
        "assistant_speaker_for_c/token_usage.py、assistant_speaker_for_c/token_report.py、assistant_speaker_for_c/tokenctl.py",
        True,
        skills=("start-record-token", "stop-record-token"),
    ),
    Feature(
        "usage_sync",
        "用量在幾台電腦之間同步",
        "把每個對話的標題、專案名稱和用量放到備份的私人 repo，每台的用量頁就看得到全部的對話；沒有對話內容。"
        "每台都要打開，也要先選好備份放在哪裡。每小時檢查一次，有新用量才上傳，不花 token",
        "assistant_speaker_for_c/usage_sync.py、私人 repo 的 refs/usage/",
        False,
        parent="usage",
    ),
    Feature(
        "token_weekly",
        "每週用量總結",
        "把每週的 token 用量存成小摘要，永久保留，舊的對話紀錄被清掉後還能比較；純計算，不花 token",
        "assistant_speaker_for_c/token_report.py、assistant_speaker_for_c/dashboard.py（儀表板開著時每 6 小時檢查一次）",
        False,
        parent="usage",
    ),
    Feature(
        GUARD,
        "金鑰檔防護",
        "Claude 可以找 .env、簽章檔、SSH 私鑰這些檔案，但不能打開、複製或修改；真的需要時由你暫時開放。"
        "只認得常見的檔名和指令，不是每一種讀法都擋得到",
        "hook-scripts/credential_hook.py、assistant_speaker_for_c/credential_guard.py、~/.claude/settings.json 的 PreToolUse hook",
        False,
        skills=(credential_guard.SKILL,),
    ),
)

BY_KEY = {f.key: f for f in FEATURES}
FRESH_ON = ("speak", "avatar_chat")  # 全新安裝時打開的：小助手本身
# 使用者用講的也要找得到：中文名稱對到 key
ALIASES = {f.name: f.key for f in FEATURES} | {"用量": "usage", "步驟": "step_announce", "語言": "langcheck", "交接": "handoff", "每週總結": "token_weekly", "人物": "avatar", "小助手": "avatar", "金鑰": GUARD, "auto-block-credential": GUARD}


def resolve(name: str) -> str | None:
    name = name.strip()
    return name if name in BY_KEY else ALIASES.get(name)


def _read(filename: str) -> dict:
    try:
        data = json.loads(state.read_text(state.state_dir() / filename))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def _write(filename: str, data: dict) -> None:
    path = state.state_dir() / filename
    state.write_atomic(path, json.dumps(data, ensure_ascii=False, indent=2))


def switched_on(key: str) -> bool:
    """這個開關自己的設定，不看上一層。壞掉的設定檔不能讓功能全掛：讀不到就用預設值。"""
    if key == "avatar":  # 人物是一個 App，使用者也會自己點開或結束，以它實際有沒有開著為準
        from assistant_speaker_for_c import avatar

        return avatar.running()
    if key == GUARD:  # hook 在不在 Claude Code 的設定檔裡，就是開著或關著
        from assistant_speaker_for_c import install

        return install.guard_state(Path.home())[0]
    feature = BY_KEY[key]
    value = _read("features.json").get(key)
    return feature.default if not isinstance(value, bool) else value


def locked_by(key: str) -> Feature | None:
    """上一層開關關著時回傳那個開關（這時候這個功能鎖定為關），沒有被鎖就是 None。"""
    parent = BY_KEY[key].parent
    return BY_KEY[parent] if parent and not enabled(parent) else None


def enabled(key: str) -> bool:
    """實際有沒有生效：自己開著，上一層也開著。"""
    return switched_on(key) and locked_by(key) is None


def blocked(key: str) -> str:
    """現在為什麼不能打開；可以開就是空字串。"""
    if parent := locked_by(key):
        return f"要先打開「{parent.name}」。"
    return _missing(key)


def _missing(key: str) -> str:
    """不管上一層，這個功能自己還缺什麼；不缺就是空字串。"""
    if key in ("backup", "global_backup", "records_backup"):
        from assistant_speaker_for_c import backup, github

        return "" if github.place() else backup.NO_PLACE
    if key == GUARD:
        from assistant_speaker_for_c import install

        return install.guard_state(Path.home())[1]
    return ""


def hidden_skills() -> set[str]:
    """開關關著，所以不放進 ~/.claude/skills 的 skill。"""
    return {name for f in FEATURES if f.skills and not enabled(f.key) for name in f.skills}


def start_fresh() -> None:
    """全新安裝：只開小助手，其他由使用者自己選。要在連結 skill 之前呼叫。"""
    with _lock(5):
        _write("features.json", {f.key: f.key in FRESH_ON for f in FEATURES if f.key not in ("avatar", GUARD)})


def _lock(wait: float) -> state.FileLock:
    """兩個檔都是先讀再改再寫，而且每個 session 的 hook、儀表板、/assistant-speaker-for-c 會同時來。"""
    return state.FileLock("features.lock", wait=wait)


def set_enabled(key: str, on: bool) -> None:
    if key == GUARD:
        if not on:
            raise ValueError(credential_guard.BY_USER)
        return switch_guard(True)
    with _lock(5):
        data = _read("features.json")
        data[key] = on
        _write("features.json", data)
    if key in ("avatar", "avatar_chat"):
        _apply(key, on)
    if any(f.key == key and f.skills for f in FEATURES):
        _apply_skills()


def switch_guard(on: bool) -> None:
    """金鑰檔防護掛上或拿掉。關掉只能由使用者執行的 credentialctl 呼叫。改不了 Claude Code 的設定檔就拋 ValueError，說明寫在裡面。"""
    from assistant_speaker_for_c import install

    if state.isolated() and state.real_home():
        raise ValueError("開發或測試用的狀態資料夾，不改這台真正的設定檔。")
    if on and (reason := _missing(GUARD)):
        raise ValueError(reason)
    credential_guard.close()
    install.change_settings(Path.home(), lambda settings: install.guard_hook(settings, on))
    _apply_skills()


def set_all(on: bool) -> dict[str, str]:
    """全部打開或關掉。還不能開的，連同它底下的，維持原本的設定；回傳這些的 key 和原因。"""
    skipped: dict[str, str] = {}
    if on != switched_on(GUARD):
        try:
            set_enabled(GUARD, on)
        except ValueError as error:
            skipped[GUARD] = str(error)
    for f in FEATURES if on else ():  # 上一層都排在前面
        if f.parent in skipped:
            skipped[f.key] = f"要先打開「{BY_KEY[f.parent].name}」。"
        elif reason := _missing(f.key):
            skipped[f.key] = reason
    with _lock(5):
        _write("features.json", {**_read("features.json"), **{f.key: on for f in FEATURES if f.key not in skipped and f.key != GUARD}})
    _apply("avatar", on)
    _apply("avatar_chat", on)
    _apply_skills()
    return skipped


def _apply(key: str, on: bool) -> None:
    """人物是另一個程式，開關要真的啟動、關閉它，或掛上它的外掛。失敗只記錄，開關照樣算數。"""
    from assistant_speaker_for_c import avatar

    try:
        result = avatar.apply(on) if key == "avatar" else avatar.apply_chat(on)
        if "失敗" in result or "還沒安裝" in result:
            state.log_error("avatar", RuntimeError(result))
    except (OSError, ValueError) as error:  # ValueError：Claude Code 的設定檔看不懂，沒有改
        state.log_error("avatar", error)


def _apply_skills() -> None:
    from assistant_speaker_for_c import install

    try:
        install.sync_skills()
    except OSError as error:  # 開關照樣算數，下次安裝或再撥一次就會補上
        state.log_error("skills", error)


def mark_run(key: str) -> None:
    try:
        with _lock(1):
            data = _read("runs.json")
            data[key] = time.time()
            _write("runs.json", data)
    except TimeoutError:  # 少記一次沒關係，不值得讓 hook 多等
        pass
    except OSError as error:  # 只是記錄上次執行時間，失敗不能讓呼叫它的功能跟著失敗
        state.log_error("mark_run", error)


def merge_runs(older: dict) -> None:
    """補上備份裡的執行時間；這台已經有的比較新，不蓋掉。"""
    with _lock(5):
        _write("runs.json", {**older, **_read("runs.json")})


def last_run(key: str) -> float | None:
    value = _read("runs.json").get(key)
    return value if isinstance(value, (int, float)) else None
