"""/speak skill 呼叫的開關程式。

用法：speakctl [last|on|next|off|stop|status|voice [聲音]|rate [百分比]|pause [毫秒]]
      speakctl voice add [聲音] | voice remove 聲音
  last    立刻念上一則回覆（預設）
  on      這個 session 之後每則回覆都念
  next    只念下一則回覆
  off     關掉這個 session 的朗讀，並停止正在念的
  stop    只停止正在念的，開關不變
  status  顯示這個 session 的朗讀狀態
  voice   列出可以選的聲音，或換聲音（所有 session 共用），例如 voice 雲哲
  voice add     列出可以加進選單的聲音，或加一個
                （在這台電腦上執行的聲音，加第一個時要下載檔案）
  voice remove  從選單刪掉一個聲音，記著它的設定也一起清掉；之後可以再加回來
                （在這台電腦上執行的聲音，刪掉最後一個時下載的檔案也會刪掉）
  rate    顯示或設定語速（所有 session 共用），例如 rate +20%、rate -10%；0% 是原本的速度
  pause   顯示或設定句子之間的停頓（毫秒，所有 session 共用），例如 pause 150；微軟預設約 500
"""

from __future__ import annotations

import itertools
import os
import sys

from assistant_speaker_for_c import features, sections, speech, state, transcript, voices


def _switch_note() -> None:
    """總開關關著時，各 session 的設定都不會生效，不能只回「已開啟」。"""
    if not features.enabled("speak"):
        print("不過朗讀的總開關現在是關的，所以不會念。要打開請用 /assistant-speaker-for-c on 朗讀，或到儀表板打開。")


def _voice_note() -> None:
    """環境變數蓋過選好的聲音時要說，不然換了聲音卻沒變。"""
    if voice := voices.override():
        print(f"不過這個 session 設了環境變數 ASSISTANT_SPEAKER_FOR_C_AZURE_VOICE，念的時候會用 {voice.name}。")


def _print_voices(listed: list[voices.Voice], now: voices.Voice | None = None) -> None:
    for group, members in itertools.groupby(listed, key=lambda v: v.group):
        print(f"{group}：" + "；".join(f"{'→ ' if v == now else ''}{v.name}（{v.note}）" for v in members))


def _edit_menu(action: str, name: str) -> int:
    """新增或刪除選單上的聲音。"""
    if action == "remove":
        voice = voices.find(name)
        if not voice:
            print("選單上沒有這個聲音。用 speakctl voice 看選單上有哪些。")
            return 1
        try:
            now = voices.remove(voice)
        except ValueError as error:
            print(error)
            return 1
        print(f"已刪除{voice.name}，目前的聲音是{now.name}。要加回來用 speakctl voice add {voice.name}。")
        return 0
    choices, note = voices.offered()
    if note:
        print(note)
    if not name:
        _print_voices(sorted(choices, key=lambda v: v.group))
        if not choices:
            print("沒有可以加的聲音，選單上已經是全部。")
        return 0
    voice = next((v for v in choices if name.lower() in (v.id.lower(), v.name.lower())), None)
    if not voice:
        print("選單上已經有這個聲音。" if voices.find(name) else "沒有這個聲音可以加。用 speakctl voice add 看有哪些。")
        return 1
    if size := voices.download_size(voice):
        print(f"要先下載檔案（{size}），完成後才會加入……", flush=True)
    try:
        voices.add(voice)
    except Exception as error:
        print(f"沒有加入：{error}")
        return 1
    print(f"已加入{voice.name}（{voice.note}）。要用它念請執行 speakctl voice {voice.name}。")
    return 0


def main(argv: list[str]) -> int:
    command = argv[0] if argv else "last"
    session_id = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if command in ("last", "on", "next", "off", "status") and not session_id:
        print("找不到這個 session 的 ID（CLAUDE_CODE_SESSION_ID），無法設定朗讀。")
        return 1

    if command == "last":
        path = state.transcript_for(session_id)
        reply = transcript.previous_reply(path) if path else ""
        if not reply:
            print("找不到上一則回覆可以念。")
            return 1
        # 有固定區段就只念區段；沒有就整則念（這是使用者明確要求念的）
        speech.speak_async(sections.extract(reply) or reply, session_id)
        print("開始念上一則回覆。")
    elif command == "on":
        state.set_speak_mode(session_id, "on")
        print("已開啟：這個 session 之後每則回覆都會念出來。")
        _switch_note()
    elif command == "next":
        state.set_speak_mode(session_id, "next-pending")
        print("已設定：下一則回覆會念出來。")
        _switch_note()
    elif command == "off":
        state.silence(session_id)
        speech.stop()
        print("已關閉這個 session 的朗讀。")
    elif command == "stop":
        print("已停止。" if speech.stop() else "目前沒有在念。")
    elif command == "voice":
        if len(argv) >= 2 and argv[1] in ("add", "remove"):
            return _edit_menu(argv[1], " ".join(argv[2:]))
        if len(argv) < 2:
            _print_voices(voices.menu(), voices.saved())
        else:
            voice = voices.find(argv[1])
            if not voice:
                print("沒有這個聲音。不帶名稱執行 speakctl voice 會列出可以選的。")
                return 1
            voices.set_voice(voice)
            print(f"聲音已換成{voice.name}（{voice.note}），下一次朗讀開始生效。")
        _voice_note()
    elif command == "rate":
        if len(argv) < 2:
            print(f"目前語速：{state.speech_rate()}（0% 是原本的速度）")
        else:
            rate = state.normalize_rate(argv[1])
            if not rate:
                print("語速要是 -50% 到 +100% 之間的百分比，例如 +20%。")
                return 1
            state.set_speech_rate(rate)
            print(f"語速已設為 {rate}，下一次朗讀開始生效。")
    elif command == "pause":
        if len(argv) < 2:
            print(f"目前句子間停頓：{state.pause_ms()} 毫秒（微軟預設約 500）")
        else:
            pause = state.normalize_pause(argv[1])
            if pause is None:
                print("停頓要是 0 到 2000 之間的毫秒數，例如 150。")
                return 1
            state.set_pause_ms(pause)
            print(f"句子間停頓已設為 {pause} 毫秒，下一次朗讀開始生效。")
    elif command == "status":
        mode = state.speak_mode(session_id)
        label = {"on": "每則都念", "once": "只念下一則", "next-pending": "只念下一則", "off": "關閉", "silent": "關閉"}.get(mode, mode)
        print(f"這個 session 的朗讀：{label}，聲音 {voices.saved().name}，語速 {state.speech_rate()}，句子間停頓 {state.pause_ms()} 毫秒")
        _voice_note()
        if mode != "off":
            _switch_note()
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
