"""
run_jarvis.py — start JARVIS and bring it back automatically if it crashes.

    python run_jarvis.py          (or double-click start_jarvis.bat on Windows)

What it does
  * starts main.py as a child process;
  * if JARVIS closes normally (you closed the window / said goodbye, exit
    code 0) the launcher exits too;
  * if JARVIS crashes (any other exit code) it is started again after a few
    seconds. Because chats and background tasks are saved on disk, the new
    JARVIS continues the same chat and resumes safe unfinished tasks;
  * if the window freezes completely (the GUI heartbeat in
    logs/heartbeat.json stops for FREEZE_SECONDS) the frozen process is ended
    and restarted;
  * more than MAX_RESTARTS crashes within WINDOW_SECONDS → it stops trying and
    tells you to look at logs/jarvis_crash.log, so a broken install cannot
    loop forever.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
MAIN = BASE / "main.py"
LOG_DIR = BASE / "logs"
HEARTBEAT = LOG_DIR / "heartbeat.json"
LAUNCH_LOG = LOG_DIR / "launcher.log"

MAX_RESTARTS = 5
WINDOW_SECONDS = 600
RESTART_DELAY = 4
FREEZE_SECONDS = 180
STARTUP_GRACE = 120          # model downloads / intro video on first start


def log(msg: str) -> None:
    line = f"[{datetime.now().isoformat(timespec='seconds')}] {msg}"
    print(line, flush=True)
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(LAUNCH_LOG, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def ui_heartbeat_age(pid: int) -> float | None:
    try:
        data = json.loads(HEARTBEAT.read_text(encoding="utf-8"))
    except Exception:
        return None
    if data.get("pid") != pid:
        return None
    return time.time() - float(data.get("ui_ts", data.get("ts", time.time())))


def run_once() -> int:
    env = dict(os.environ, JARVIS_SUPERVISED="1")
    proc = subprocess.Popen([sys.executable, str(MAIN)], cwd=str(BASE), env=env)
    started = time.time()
    log(f"JARVIS started (pid {proc.pid})")
    while True:
        try:
            code = proc.wait(timeout=5)
            return code
        except subprocess.TimeoutExpired:
            pass
        if time.time() - started < STARTUP_GRACE:
            continue
        age = ui_heartbeat_age(proc.pid)
        if age is not None and age > FREEZE_SECONDS:
            log(f"JARVIS window has been frozen for {int(age)} s — restarting it.")
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            return -999


def main() -> int:
    crashes: list[float] = []
    while True:
        try:
            code = run_once()
        except KeyboardInterrupt:
            log("Launcher stopped by keyboard.")
            return 0
        if code == 0:
            log("JARVIS closed normally.")
            return 0
        now = time.time()
        crashes = [t for t in crashes if now - t < WINDOW_SECONDS] + [now]
        log(f"JARVIS stopped unexpectedly (exit code {code}). "
            f"Crash {len(crashes)}/{MAX_RESTARTS} in the last {WINDOW_SECONDS // 60} min.")
        if len(crashes) > MAX_RESTARTS:
            log("Too many crashes in a row — not restarting. "
                "Check logs/jarvis_crash.log and logs/jarvis_fault.log.")
            return 1
        time.sleep(RESTART_DELAY)
        log("Restarting JARVIS — it will continue the saved chat.")


if __name__ == "__main__":
    sys.exit(main())
