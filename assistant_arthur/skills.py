"""列出使用者的全域 skill，並把勾選的 skill 打包成安裝包（zip）。給儀表板的「Skill」頁籤用。

- 每次呼叫都直接讀 ~/.claude/skills，不快取：二十幾個 SKILL.md 只讀開頭，幾毫秒就好，資訊永遠是最新的。
- 說明直接用每個 skill 自己 SKILL.md 開頭的 description，不呼叫 LLM。
- 排除 synced（Claude 官方內建、從帳號同步下來的）、.trash 與隱藏資料夾。
- 分類是使用者定的（兩層），存在狀態資料夾的 skill-categories.json，由 category_sync.py 在幾台電腦之間同步。沒登記的標成「未分類」，由使用者決定放哪裡，不要自己猜。
- 要先裝 assistant-arthur 才能用的 skill（needs_repo）看是不是連結到這個 repo，跟分類無關。
- 安裝包：skills/<名稱>/ 的實際內容（連結會解開）＋ install.sh ＋ 安裝說明。家目錄路徑換成 {{HOME}}，
  install.sh 安裝時換回；看起來含金鑰的檔不放進去，並寫在說明裡。
"""

from __future__ import annotations

import io
import json
import os
import re
import time
import zipfile
from pathlib import Path

from assistant_arthur import backup, state

REPO = Path(__file__).resolve().parent.parent
EXCLUDE = {"synced", ".trash"}
UNSORTED = "未分類"
# 不是文字、不用掃描就能放進安裝包的檔案；其他讀不成 UTF-8 的（例如 UTF-16 文字檔）沒辦法檢查，不放
BINARY = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".icns", ".ttf", ".otf", ".woff", ".woff2", ".mp3", ".wav", ".pdf"}

# 第一層 → 第二層 → skill 名稱。順序就是儀表板上的順序。
CATEGORIES_FILE = "skill-categories.json"  # 狀態資料夾裡，使用者自己的分類；有這個檔就整份用它，不跟下面的混在一起
DEFAULT_CATEGORIES: dict[str, dict[str, list[str]]] = {
    "助教阿蛇": {
        "控制與說話": ["arthur", "speak"],
        "備份與交接": ["arthur-backup", "handoff", "work-journal"],
        "用量": ["start-record-token", "stop-record-token"],
    },
}


def parse(text: str) -> dict[str, dict[str, list[str]]]:
    return {str(group): {str(sub): [str(name) for name in names] for sub, names in subs.items()} for group, subs in json.loads(text).items()}


def dump(tree: dict) -> str:
    return json.dumps(tree, ensure_ascii=False, indent=2) + "\n"


def own_categories() -> dict[str, dict[str, list[str]]] | None:
    """使用者自己的分類；還沒有就是 None。"""
    try:
        return parse(state.read_text(state.state_dir() / CATEGORIES_FILE))
    except FileNotFoundError:
        return None
    except (ValueError, AttributeError, TypeError) as error:  # 檔案改壞了：當作沒有，頁面不能整個打不開
        state.log_error("skill-categories", error)
        return None


def categories() -> dict[str, dict[str, list[str]]]:
    """兩層分類 → skill 名稱。"""
    own = own_categories()
    return DEFAULT_CATEGORIES if own is None else own


def category_of(name: str) -> tuple[str, str]:
    """回傳（第一層, 第二層）；沒登記的是（未分類, 空字串）。"""
    for group, subs in categories().items():
        for sub, names in subs.items():
            if name in names:
                return group, sub
    return UNSORTED, ""


def category_tree() -> list[dict]:
    return [{"name": group, "subs": list(subs)} for group, subs in categories().items()]


def lock() -> state.FileLock:
    return state.FileLock("skill-categories.lock", wait=5)


def write_categories(data: dict) -> None:
    state.write_atomic(state.state_dir() / CATEGORIES_FILE, dump(data))


def _name(value) -> str:
    text = " ".join(str(value or "").split())
    if not text or len(text) > 30 or text == UNSORTED:
        raise ValueError(f"分類名稱要 1 到 30 個字，也不能叫「{UNSORTED}」。")
    return text


def set_category(skill: str, group: str, sub: str) -> None:
    """把一個 skill 放進分類，沒有這個分類就建立；group 是空的就變回未分類。"""
    if skill not in {item["name"] for item in list_skills()}:
        raise ValueError("沒有這個 skill。")
    place(skill, (_name(group), _name(sub)) if group else None)


def place(skill: str, where: tuple[str, str] | None) -> None:
    with lock():
        put(skill, where)


def put(skill: str, where: tuple[str, str] | None) -> None:
    """已經拿著 lock() 的人用的 place()。"""
    data = {g: {s: [n for n in names if n != skill] for s, names in subs.items()} for g, subs in categories().items()}
    if where:
        data.setdefault(where[0], {}).setdefault(where[1], []).append(skill)
    write_categories(data)


def save_categories(tree: list, before: list | None = None) -> list[str]:
    """使用者整理好的分類：改名、刪除、調整順序。拿掉的分類裡的 skill 變成未分類，skill 本身不動。回傳換了地方的 skill。

    before：開始整理時的樣子。整理的時候另一台的修改剛好同步進來，就合在一起，不會被蓋掉。"""
    from assistant_arthur import category_sync

    data = _checked(tree)
    with lock():
        now = categories()
        if before is not None:
            data = category_sync.merge(_checked(before), data, now)[0]
        write_categories(data)
    old, new = category_sync.places(now), category_sync.places(data)
    return [name for name in {**old, **new} if old.get(name) != new.get(name)]


def _checked(tree: list) -> dict[str, dict[str, list[str]]]:
    data: dict[str, dict[str, list[str]]] = {}
    seen: set[str] = set()
    for item in tree:
        group = _name(item["name"])
        if group in data:
            raise ValueError(f"「{group}」重複了。")
        data[group] = {}
        for part in item["subs"]:
            sub = _name(part["name"])
            if sub in data[group]:
                raise ValueError(f"「{group}」底下的「{sub}」重複了。")
            data[group][sub] = [name for name in map(str, part["skills"]) if name not in seen]
            seen.update(data[group][sub])
    return data


def editable_categories() -> list[dict]:
    return [{"name": group, "subs": [{"name": sub, "skills": names} for sub, names in subs.items()]} for group, subs in categories().items()]


def skills_dir() -> Path:
    return backup._home() / ".claude" / "skills"


def _frontmatter(text: str) -> dict[str, str]:
    """讀 SKILL.md 開頭 --- 之間的 name 與 description（支援單行與 | > 多行寫法）。"""
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    block = text[3:end] if end != -1 else ""
    out: dict[str, str] = {}
    lines = block.splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"^(name|description):\s*(.*)$", line)
        if not m:
            continue
        key, value = m.group(1), m.group(2).strip()
        if value in ("|", ">", "|-", ">-"):
            more = []
            for nxt in lines[i + 1:]:
                if nxt and not nxt.startswith((" ", "\t")):
                    break
                more.append(nxt.strip())
            value = " ".join(x for x in more if x)
        out[key] = value.strip().strip('"').strip("'")
    return out


def _short(description: str) -> str:
    """清單上的簡短說明：從頭取完整的句子，至少 30 字（「出新版。」這種太短的會接下一句），最多約 140 字；完整的放在展開後。"""
    sentences = [x for x in re.split(r"(?<=[。！？])|(?<=[.!?])\s+", description) if x and x.strip()]
    out = ""
    for sentence in sentences:
        if len(out) >= 30:
            break
        out = (out + (" " if out and out[-1].isascii() else "") + sentence.strip()).strip()
    return out if len(out) <= 140 else out[:138] + "…"


def _files(folder: Path) -> list[Path]:
    return backup._files_of(folder)


def list_skills() -> list[dict]:
    root = skills_dir()
    if not root.is_dir():
        return []
    result = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if entry.name in EXCLUDE or entry.name.startswith(".") or backup._skip_name(entry.name) or not entry.is_dir():
            continue
        real = entry.resolve()
        if (real / ".claude-plugin").is_dir() and not (real / "SKILL.md").exists():
            continue  # 放在同一個資料夾的外掛（例如桌面人物的），不是 skill
        text = backup._text(real / "SKILL.md") or ""
        meta = _frontmatter(text)
        files = _files(real)
        linked = entry.is_symlink() or entry.is_junction()  # Windows 是用目錄連結（junction）掛的
        group, sub = category_of(entry.name)
        description = meta.get("description", "")
        result.append({
            "name": entry.name,
            "title": meta.get("name") or entry.name,
            "short": _short(description) if description else "（SKILL.md 沒有寫 description）",
            "description": description,
            "group": group,
            "sub": sub,
            "needs_repo": linked and REPO in real.parents,
            "files": len(files),
            "size": sum(f.stat().st_size for f in files),
            "updated": max((f.stat().st_mtime for f in files), default=real.stat().st_mtime),  # 空的資料夾也要有時間：App 收到 null 會整頁讀不出來
            "has_skill_md": bool(text),
        })
    return result


INSTALL_SH = """#!/bin/bash
# 把這個安裝包裡的 skill 裝到 ~/.claude/skills/。已經有同名的會先移到 ~/.claude/skills-backup/。
set -euo pipefail
cd "$(dirname "$0")"
target="$HOME/.claude/skills"
backup="$HOME/.claude/skills-backup"  # 不能留在 skills 裡，不然舊版會被當成另一個 skill 載入
stamp="$(date +%Y%m%d%H%M%S)"
mkdir -p "$target"
for dir in skills/*/; do
  name="$(basename "$dir")"
  if [ -e "$target/$name" ] || [ -L "$target/$name" ]; then
    mkdir -p "$backup"
    mv "$target/$name" "$backup/$name.bak-$stamp"
    echo "已備份舊的 $name → $backup/$name.bak-$stamp"
  fi
  cp -R "$dir" "$target/$name"
  # 安裝包裡的家目錄路徑寫成 {{HOME}}，換回這台電腦的家目錄（Windows 的 Git Bash 換成 C:/Users/… 的寫法，不是 /c/Users/…）
  home_path="$(cygpath -m "$HOME" 2>/dev/null || printf '%s' "$HOME")"
  home_encoded="$(printf '%s' "$home_path" | sed 's/[^A-Za-z0-9-]/-/g')"
  { grep -rlE '[{][{]HOME(_ENCODED)?[}][}]' "$target/$name" 2>/dev/null || true; } | while IFS= read -r f; do
    HOME_PATH="$home_path" HOME_ENCODED="$home_encoded" perl -pi -e 's/\\{\\{HOME\\}\\}/$ENV{HOME_PATH}/g; s/\\{\\{HOME_ENCODED\\}\\}/$ENV{HOME_ENCODED}/g' "$f"
  done
  echo "已安裝 $name"
done
echo "完成。重新開啟 Claude Code 讓新的 skill 生效。"
"""


def package(names: list[str]) -> tuple[bytes, str, list[str], list[str]]:
    """把指定的 skill 打包。回傳（zip 內容, 檔名, 沒放進去的檔案說明, 放進去了但含有個人資訊的檔案說明）。"""
    available = {s["name"]: s for s in list_skills()}
    chosen = [n for n in dict.fromkeys(names) if n in available]
    if not chosen:
        raise ValueError("沒有選到任何 skill。")
    home = backup._home()
    skipped: list[str] = []
    personal: list[str] = []  # 照樣放進去：可能是裝到自己的另一台，少了這個檔 skill 會壞掉
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in chosen:
            real = (skills_dir() / name).resolve()
            files, refused = backup.collect(real)
            skipped += [f"{name}/{path.relative_to(real).as_posix()}：{why}" for path, why in refused]
            for path in files:
                rel = f"skills/{name}/{path.relative_to(real).as_posix()}"
                info = zipfile.ZipInfo(rel, time.localtime(path.stat().st_mtime)[:6])
                info.external_attr = (0o755 if backup._executable(path) or path.name.endswith(("ctl", ".sh")) else 0o644) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                text = backup._text(path)
                if text is None and path.suffix.lower() in BINARY:
                    zf.writestr(info, path.read_bytes())
                elif text is None:
                    skipped.append(f"{name}/{path.relative_to(real).as_posix()}：不是 UTF-8 文字檔，沒辦法檢查內容")
                elif backup.find_secret(text):
                    skipped.append(f"{name}/{path.relative_to(real).as_posix()}：看起來含有金鑰或權杖")
                else:
                    text = backup._hide_home(text, home)
                    if found := backup.find_local_info(text):
                        personal.append(f"{name}/{path.relative_to(real).as_posix()}：{'、'.join(found)}")
                    zf.writestr(info, text)
        sh = zipfile.ZipInfo("install.sh", time.localtime()[:6])
        sh.external_attr = 0o755 << 16
        zf.writestr(sh, INSTALL_SH)
        listing = "\n".join(f"- `{n}`：{available[n]['short']}" for n in chosen)
        arthur = [n for n in chosen if available[n]["needs_repo"]]
        if arthur:
            listing += ("\n\n注意：" + "、".join(f"`{n}`" for n in arthur) +
                        " 是助教阿蛇（assistant-arthur）的 skill，要先照 assistant-arthur 的 README 安裝好，才執行得了裡面的指令。")
        skipped_text = "\n".join(f"- {s}" for s in skipped) or "- （無）"
        personal_text = "\n".join(f"- {s}" for s in personal) or "- （無）"
        zf.writestr("安裝說明.md", f"""# Claude Code skill 安裝包

打包時間：{time.strftime('%Y-%m-%d %H:%M')}

## 內容

{listing}

## 安裝

1. 解壓縮這個 zip。
2. Mac：打開「終端機」，把解壓出來的 `install.sh` 拖進視窗，按 Return 執行。
   Windows：在解壓出來的資料夾按右鍵選「Open Git Bash here」，輸入 `./install.sh` 按 Enter。
   它會把 `skills/` 底下的每個 skill 複製到 `~/.claude/skills/`；已經有同名的會先移到 `~/.claude/skills-backup/`。
3. 重新開啟 Claude Code。

檔案裡的家目錄路徑寫成 `{{{{HOME}}}}`，install.sh 安裝時會換成這台電腦的家目錄。

## 沒有放進安裝包的檔案

{skipped_text}

## 傳給別人之前先看

這些檔案放進去了，但看起來含有信箱、電話或電腦位址。只裝在自己的電腦上就不用管。

{personal_text}
""")
    filename = f"skills-{time.strftime('%Y%m%d-%H%M')}.zip"
    return buffer.getvalue(), filename, skipped, personal
