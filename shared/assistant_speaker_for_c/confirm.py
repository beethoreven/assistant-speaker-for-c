"""確認備份成功：推上去之後，從 GitHub 重新下載，逐檔跟這台的原檔比，全部一樣才算。

- 原檔的檢查碼在讀原檔的時候就算好（blob），不是拿備份工作區裡的檔案來算：中間少寫、被忽略規則擋掉、換行被改過，都比得出來。
- 下載到自己的一份 clone（FOLDER），不用剛才推送的那一份：那裡本來就有這些檔案，等於拿自己跟自己比。
  git 收下載的內容時會重算檢查碼，所以檢查碼一樣，內容就一樣。
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from assistant_speaker_for_c import github, state

FOLDER, REF = "backup-check", "refs/heads/downloaded"
SHOWN = 5  # 不一樣的最多列幾個


def blob(content: bytes) -> str:
    """git 替這個內容算的檢查碼。"""
    return hashlib.sha1(b"blob %d\0" % len(content) + content, usedforsecurity=False).hexdigest()


def downloaded(url: str) -> dict[str, str]:
    """從 GitHub 重新下載，回傳備份資料夾裡的每個檔案：路徑 → 檢查碼。"""
    folder = state.state_dir() / FOLDER
    with state.FileLock("backup-check.lock", wait=github.TRANSFER_TIMEOUT):
        for last in (False, True):
            folder.mkdir(exist_ok=True)
            try:
                github.git("init", "-q", "--bare", cwd=folder, check=True)
                github.git("fetch", "-q", "--depth", "1", url, f"+refs/heads/main:{REF}", cwd=folder, check=True)
                listed = github.git("ls-tree", "-r", "-z", REF, cwd=folder, check=True)
                break
            except github.GitHubError as error:
                if last:
                    raise github.GitHubError(f"已經推上 GitHub，但下載回來核對時出錯，還不能確定有沒有備份好，請再備份一次。（{error}）") from None
            state.remove_tree(folder)  # 上次斷電弄壞的，重新拿一份
    inside = f"{github.INSIDE}/" if github.INSIDE else ""
    rows = (line.split("\t", 1) for line in listed.stdout.split("\0") if line)
    return {path.removeprefix(inside): head.split()[2] for head, path in rows if path.startswith(inside)}


def confirm(url: str, sent: dict[str, str], whole: tuple[str, ...] = (), ours: frozenset[str] = frozenset()) -> str:
    """sent：這台要備份的每個檔案，備份裡的路徑 → 原檔的檢查碼。回傳給使用者看的一句話；不一樣就拋 GitHubError，不能說成功。

    whole：整個由這次備份重建的資料夾，裡面多出來的也算不一樣。ours：那裡面由程式產生的說明檔，沒有原檔可以比。"""
    there = downloaded(url)
    wrong = [f"{path}（{'內容不一樣' if path in there else 'GitHub 上沒有'}）" for path, content in sorted(sent.items()) if there.get(path) != content]
    wrong += [f"{path}（這台沒有）" for path in sorted(there) if path.startswith(tuple(f"{folder}/" for folder in whole)) and path not in sent and path not in ours]
    if wrong:
        more = f"，還有 {len(wrong) - SHOWN} 個" if len(wrong) > SHOWN else ""
        raise github.GitHubError(f"從 GitHub 下載回來核對，有 {len(wrong)} 個檔案跟這台不一樣：{'、'.join(wrong[:SHOWN])}{more}。請再備份一次。")
    return f"備份成功：從 GitHub 下載回來核對過 {len(sent)} 個檔案，跟這台一樣。{github.refresh(url)}"
