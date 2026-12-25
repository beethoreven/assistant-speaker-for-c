"""讀 Claude Code 的對話紀錄檔（JSONL）。"""

from __future__ import annotations

import json
import re
from pathlib import Path

_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
_NOTICE = re.compile(r"<task-notification>.*</task-notification>", re.S)


def _prompt_text(entry: dict) -> str | None:
    """使用者真正打的字；工具結果、系統插入的訊息回傳 None。"""
    if entry.get("type") != "user" or entry.get("isMeta"):
        return None
    if entry.get("isCompactSummary") or entry.get("isVisibleInTranscriptOnly"):  # 長對話自動壓縮的摘要
        return None
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return None
        content = "\n".join(
            b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"
        )
    if not isinstance(content, str):
        return None
    text = _REMINDER.sub("", content)
    # 斜線指令在紀錄裡是標籤，轉回使用者打的樣子，例如 /speak stop
    command = re.search(r"<command-name>(.*?)</command-name>", text, re.S)
    if command:
        args = re.search(r"<command-args>(.*?)</command-args>", text, re.S)
        text = f"{command.group(1).strip()} {args.group(1).strip() if args else ''}"
    return text.strip() or None


def _added_text(entry: dict) -> str:
    """使用者在 Claude 做事途中打的字：不是一般的使用者訊息，記成附件。背景通知和別的對話傳來的也是這種附件，看 origin 分。"""
    added = entry.get("attachment")
    if not isinstance(added, dict) or added.get("type") != "queued_command" or (added.get("origin") or {}).get("kind") != "human":
        return ""
    content = added.get("prompt")
    if isinstance(content, list):  # 有貼圖的
        content = "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return _REMINDER.sub("", content).strip() if isinstance(content, str) else ""


def start_folder(transcript_path: str | Path) -> str:
    """這個對話開始時的資料夾。session 中途會切到子資料夾，要依專案分類時用這個，不用當下的位置。"""
    try:
        with Path(transcript_path).open(encoding="utf-8", errors="replace") as fh:
            for _, line in zip(range(200), fh):
                if '"cwd"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict) and entry.get("cwd"):
                    return str(entry["cwd"])
    except OSError:
        pass
    return ""


def turns(transcript_path: str) -> list[dict]:
    """依使用者訊息切成一輪一輪，每輪記下使用者原文、途中又說的話、Claude 的內容區塊，與最後一次有動靜的時間。"""
    result: list[dict] = []
    current: dict | None = None
    with Path(transcript_path).open(encoding="utf-8") as fh:
        for line in fh:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if entry.get("isSidechain"):
                continue
            content = (entry.get("message") or {}).get("content")
            prompt = _prompt_text(entry)
            if prompt is not None:
                current = {"user": prompt, "added": [], "blocks": [], "time": entry.get("timestamp")}
                result.append(current)
            elif added := _added_text(entry):
                if current is None:
                    current = {"user": "", "added": [], "blocks": [], "time": entry.get("timestamp")}
                    result.append(current)
                current["added"].append(added)
            elif entry.get("type") == "assistant":
                if current is None:  # 從壓縮摘要接著開始的紀錄，前面沒有使用者打的話
                    current = {"user": "", "added": [], "blocks": []}
                    result.append(current)
                current["time"] = entry.get("timestamp")
                if isinstance(content, list):
                    current["blocks"].extend(b for b in content if isinstance(b, dict))
    return result


def said(turn: dict) -> list[str]:
    """這一輪裡使用者親手打的話。背景工作做完的通知也會開始新的一輪，紀錄裡跟使用者打的字長得一樣，不算。"""
    first = [turn["user"]] if turn["user"] and not _NOTICE.search(turn["user"]) else []
    return first + turn["added"]


def final_text(blocks: list[dict]) -> str:
    """一輪裡最後一次呼叫工具之後的文字，也就是使用者看到的最終回覆。"""
    last_tool = max(
        (i for i, b in enumerate(blocks) if b.get("type") == "tool_use"), default=-1
    )
    return "\n".join(
        b.get("text", "") for b in blocks[last_tool + 1 :] if b.get("type") == "text"
    ).strip()


def last_user_prompt(transcript_path: str) -> str:
    """使用者最近一輪親手打的話。途中又說的接在後面，開頭那句的要求（例如用英文寫）仍然算數。"""
    try:
        all_turns = turns(transcript_path)
    except OSError:
        return ""
    return next(("\n".join(words) for t in reversed(all_turns) if (words := said(t))), "")


def previous_reply(transcript_path: str) -> str:
    """上一輪（不含正在進行的這一輪）Claude 的最終回覆。"""
    try:
        all_turns = turns(transcript_path)
    except OSError:
        return ""
    for turn in reversed(all_turns[:-1]):
        text = final_text(turn["blocks"])
        if text:
            return text
    return ""
