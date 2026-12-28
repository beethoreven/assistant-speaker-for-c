#!/usr/bin/env python3
"""實際啟動 App 檢查一輪：live-check.py <執行檔> <狀態資料夾的上層> [聲音檔]

用獨立的狀態資料夾，不碰正在使用的設定；全程靜音。確認沒有搶走前景、能換角色、說話時會對嘴、斷線就停、
能跟對話接上、Claude 提問時會等使用者（這裡不會替使用者回答）。
"""
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

binary, state_home = sys.argv[1], Path(sys.argv[2])
sound = sys.argv[3] if len(sys.argv) > 3 else None
env = {**os.environ, "XDG_STATE_HOME": str(state_home), "ASSISTANT_SPEAKER_FOR_C_DESKTOP_MUTED": "1"}
address = str(state_home / "assistant-speaker-for-c" / "desktop.sock")
failures = []


def front() -> str:
    asn = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True).stdout.strip()
    return subprocess.run(["lsappinfo", "info", "-only", "name", asn], capture_output=True, text=True).stdout.strip().split("=")[-1].strip('"')


def ask(**request) -> dict:
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(30)
        s.connect(address)
        s.sendall(json.dumps(request).encode() + b"\n")
        return json.loads(s.makefile().readline())


def status() -> dict:
    return ask(cmd="status")["status"]


def check(name: str, passed: bool, detail="") -> None:
    print("通過" if passed else "失敗", name, detail)
    if not passed:
        failures.append(name)


before = front()
app = subprocess.Popen([binary], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
try:
    seen = set()
    for _ in range(16):
        time.sleep(0.25)
        seen.add(front())
    check("啟動時沒有搶走前景", "assistant-speaker-for-c-desktop" not in seen, f"{before} → {sorted(seen)}")
    time.sleep(4)  # 張數每 2 秒算一次，第一次包含載入角色的時間，不準
    now = status()
    check("載入角色", bool(now["avatar"]), now["avatar"])
    check("閒置時降低張數", 12 <= now["frames_per_second"] <= 22, f"{now['frames_per_second']:.1f}")
    cpu = lambda: sum(float(p) * w for p, w in zip(reversed(subprocess.run(["ps", "-o", "time=", "-p", str(app.pid)], capture_output=True, text=True).stdout.strip().split(":")), (1, 60, 3600)))
    a = cpu(); time.sleep(5); b = cpu()
    memory = next((l for l in subprocess.run(["footprint", str(app.pid)], capture_output=True, text=True).stdout.splitlines() if "Footprint:" in l), "")
    print("資訊 閒置 CPU", f"{(b - a) / 5 * 100:.1f}%", memory.split("Footprint:")[-1].strip()[:12])
    others = [item["id"] for item in now["avatars"] if item["id"] != now["avatar"]]
    if others:
        ask(cmd="avatar", id=others[0]); time.sleep(1.2)
        check("換角色", status()["avatar"] == others[0], others[0])
        ask(cmd="avatar", id=now["avatar"]); time.sleep(1.2)
    ask(cmd="work", session="t", state="thinking"); check("思考", status()["face"] == "思考", status()["face"])
    ask(cmd="work", session="t", state="done"); check("完成後換表情", status()["face"] not in ("思考", "平常"), status()["face"])
    if sound:
        started = time.time()
        with socket.socket(socket.AF_UNIX) as s:
            s.connect(address); s.sendall(json.dumps({"cmd": "play", "path": sound, "face": "難過"}).encode() + b"\n")
            time.sleep(1.5); talking = status()
            check("說話中的表情", talking["speaking"] and talking["face"] == "難過", talking["face"])
        time.sleep(0.6); check("斷線就停止說話", not status()["speaking"])
        reply = ask(cmd="play", path=sound); check("播完才回覆", reply["ok"], f"{time.time() - started:.1f} 秒")
        check("檔案不存在會回報錯誤", not ask(cmd="play", path="/沒有.mp3")["ok"])
    check("別的程式不能冒充對話或提問", not ask(cmd="session", session="x", cwd="/")["ok"] and not ask(cmd="ask", session="x", tool="Bash", input={})["ok"])
    bridge = subprocess.Popen([binary, "--bridge", "s1", "--cwd", "/tmp"], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    time.sleep(0.6); check("對話接上", status()["sessions"] == 1)
    question = {"session_id": "s1", "cwd": "/tmp", "tool_name": "Bash", "tool_input": {"command": "ls"}}
    asking = subprocess.Popen([binary, "--ask"], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    asking.stdin.write(json.dumps(question)); asking.stdin.close(); time.sleep(1.2)
    check("提問時等使用者，不搶前景", status()["asks"] == 1 and asking.poll() is None and "assistant-speaker-for-c-desktop" not in front(), front())
    asking.kill(); time.sleep(0.4); check("不用問了就收起來，沒有送出回答", status()["asks"] == 0 and asking.stdout.read() == "")
    bridge.stdin.close(); time.sleep(0.4); check("對話結束就離開清單", status()["sessions"] == 0 and bridge.wait(timeout=3) == 0)
    ask(cmd="show", visible=False); time.sleep(0.5); a = cpu(); time.sleep(3); b = cpu()
    check("藏起來後不耗資源", (b - a) / 3 < 0.01, f"{(b - a) / 3 * 100:.1f}%")
    asking = subprocess.Popen([binary, "--ask"], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    asking.stdin.write(json.dumps(question)); asking.stdin.close(); time.sleep(1.2)
    check("藏起來時不留住提問，讓 Claude 自己問", asking.poll() is not None and asking.stdout.read() == "" and status()["asks"] == 0); asking.kill()
    ask(cmd="show", visible=True)
    second = subprocess.run([binary], env=env, capture_output=True, text=True, timeout=10)
    check("第二次啟動會自己結束", "已經在執行" in second.stderr, second.stderr.strip())
    ask(cmd="quit")
    try:
        check("收到結束指令就正常結束", app.wait(timeout=5) == 0)
    except subprocess.TimeoutExpired:
        check("收到結束指令就正常結束", False)
finally:
    app.terminate()
    output = app.communicate(timeout=10)[0].strip()
    if output:
        print("App 輸出：", output)
sys.exit(1 if failures else 0)
