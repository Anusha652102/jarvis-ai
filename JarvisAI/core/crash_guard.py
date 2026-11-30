"""
core/crash_guard.py — keep one bad callback from killing JARVIS.

WHY JARVIS "CRASHES AFTER A WHILE"
    PyQt6 calls qFatal() — an immediate abort of the whole process, no Python
    traceback, no save — whenever an exception escapes from a Qt slot, timer
    callback or paintEvent and no sys.excepthook has been installed. One
    unlucky None in a 60 fps animation step an hour into a session is enough:
    the window just vanishes. The same is true, more quietly, of exceptions in
    worker threads (they print and the feature silently dies) and of asyncio
    tasks whose exception nobody retrieves.

WHAT THIS DOES
    install()  — sys.excepthook, threading.excepthook and faulthandler, all
                 writing to logs/jarvis_crash.log with a timestamp. A Qt slot
                 exception is now logged and the app keeps running.
    asyncio_handler(loop)
               — loop.set_exception_handler that logs instead of dropping.
    supervise(name, factory)
               — runs a background coroutine forever, restarting it with a
                 back-off when it fails, so one failing optional loop (news
                 monitor, proactive check-in) can no longer tear down the live
                 session's TaskGroup.
    heartbeat()— writes logs/heartbeat.json every few seconds; the launcher
                 (run_jarvis.py) uses it to tell a frozen app from a busy one.
"""

from __future__ import annotations

import asyncio
import faulthandler
import json
import os
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Awaitable, Callable, Optional


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


LOG_DIR = _base_dir() / "logs"
CRASH_LOG = LOG_DIR / "jarvis_crash.log"
HEARTBEAT = LOG_DIR / "heartbeat.json"
_MAX_LOG_BYTES = 2 * 1024 * 1024

_installed = False
_fault_file = None
_log_lock = threading.Lock()
_ui_log: Optional[Callable[[str], None]] = None
_recent: dict[str, float] = {}


def _rotate() -> None:
    try:
        if CRASH_LOG.exists() and CRASH_LOG.stat().st_size > _MAX_LOG_BYTES:
            old = CRASH_LOG.with_suffix(".log.1")
            if old.exists():
                old.unlink()
            CRASH_LOG.rename(old)
    except OSError:
        pass


def log_exception(where: str, exc_type, exc, tb) -> None:
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    stamp = datetime.now().isoformat(timespec="seconds")
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with _log_lock:
            _rotate()
            with open(CRASH_LOG, "a", encoding="utf-8") as fh:
                fh.write(f"\n[{stamp}] {where}\n{text}")
    except OSError:
        pass
    try:
        sys.__stderr__.write(f"[CrashGuard] {where}: {exc_type.__name__}: {exc}\n")
    except Exception:
        pass
    # Tell the user once per minute per error kind, not on every frame.
    key = f"{where}:{exc_type.__name__}"
    now = time.monotonic()
    if _ui_log and now - _recent.get(key, 0) > 60:
        _recent[key] = now
        try:
            _ui_log(f"SYS: Recovered from an internal error in {where} "
                    f"({exc_type.__name__}). Details in logs/jarvis_crash.log.")
        except Exception:
            pass


def bind_ui_log(cb: Callable[[str], None]) -> None:
    global _ui_log
    _ui_log = cb


def install() -> None:
    """Idempotent. Call as early as possible in main.py."""
    global _installed, _fault_file
    if _installed:
        return
    _installed = True

    def _hook(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        # Keeping this hook in place is what stops PyQt6 from aborting.
        log_exception("main/Qt thread", exc_type, exc, tb)

    sys.excepthook = _hook

    def _thread_hook(args):
        if args.exc_type is SystemExit:
            return
        name = getattr(args.thread, "name", "thread")
        log_exception(f"thread '{name}'", args.exc_type, args.exc_value, args.exc_traceback)

    threading.excepthook = _thread_hook

    # Hard crashes (segfault in a C extension, a driver) still end the process,
    # but leave a Python stack behind so they can be fixed.
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        _fault_file = open(LOG_DIR / "jarvis_fault.log", "a", encoding="utf-8")
        faulthandler.enable(file=_fault_file, all_threads=True)
    except Exception:
        pass


def asyncio_handler(loop: asyncio.AbstractEventLoop) -> None:
    def _handler(lp, context):
        exc = context.get("exception")
        msg = context.get("message", "asyncio error")
        if exc is None:
            try:
                sys.__stderr__.write(f"[CrashGuard] asyncio: {msg}\n")
            except Exception:
                pass
            return
        if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt)):
            return
        log_exception(f"asyncio ({msg})", type(exc), exc, exc.__traceback__)

    loop.set_exception_handler(_handler)


async def supervise(name: str, factory: Callable[[], Awaitable[None]],
                    stop: Callable[[], bool] = lambda: False,
                    max_backoff: float = 120.0) -> None:
    """Run `factory()` until stop() is true, restarting it after a failure."""
    delay = 2.0
    while not stop():
        started = time.monotonic()
        try:
            await factory()
            return                      # finished normally
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log_exception(f"background loop '{name}'", type(exc), exc, exc.__traceback__)
            if time.monotonic() - started > 300:
                delay = 2.0             # it ran fine for a while; reset back-off
            await asyncio.sleep(delay)
            delay = min(max_backoff, delay * 2)


class Heartbeat:
    """Writes a tiny JSON file every `every` seconds from a daemon thread."""

    def __init__(self, every: float = 5.0):
        self.every = every
        self._stop = threading.Event()
        self._state = "starting"
        self._ui_ts = time.time()
        self._thread: Optional[threading.Thread] = None

    def set_state(self, state: str) -> None:
        self._state = str(state)

    def touch_ui(self) -> None:
        """Called from a Qt timer: proves the GUI thread is still turning."""
        self._ui_ts = time.time()

    def _run(self) -> None:
        while not self._stop.wait(self.every):
            try:
                LOG_DIR.mkdir(parents=True, exist_ok=True)
                tmp = HEARTBEAT.with_suffix(".tmp")
                tmp.write_text(json.dumps({
                    "pid": os.getpid(), "ts": time.time(), "ui_ts": self._ui_ts,
                    "state": self._state,
                }), encoding="utf-8")
                os.replace(tmp, HEARTBEAT)
            except OSError:
                pass

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="jarvis-heartbeat", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()


heartbeat = Heartbeat()
