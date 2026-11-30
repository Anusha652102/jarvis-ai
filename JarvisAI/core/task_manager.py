"""
core/task_manager.py — background tasks that run side by side and are not
forgotten when JARVIS restarts.

HOW IT FITS
    The model calls `background_task` with the name of an ordinary tool and its
    arguments ("search these three things", "deep-reason about X", "summarise
    this PDF"). Instead of the conversation freezing until the tool returns, a
    task is journaled to memory/tasks.json and run on the asyncio loop while
    JARVIS keeps talking. Up to `max_parallel` tasks (from the resource
    governor, i.e. from what the PC can take) run at once; the rest queue.

    When one finishes, `notify(task)` is called — main.py turns that into a
    short message to the live session so JARVIS can tell the user.

    Every state change is written to disk before anything else happens, so
    after a crash or restart:
      * tasks that were queued/running are marked "interrupted";
      * the ones whose tool is read-only (resumable) are re-queued
        automatically (at most MAX_ATTEMPTS times in total);
      * the rest wait for the user to say "resume task <id>", because silently
        re-running something that sends a message or changes a file could do
        it twice.

    The tool itself still goes through main.py's normal _execute_tool path, so
    security.guard tiers, rate limits and confirmations apply unchanged.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Awaitable, Callable, Optional


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


DEFAULT_PATH = _base_dir() / "memory" / "tasks.json"
MAX_ATTEMPTS = 2
KEEP_FINISHED = 150
RESULT_LIMIT = 6000

ACTIVE = ("queued", "running")
FINISHED = ("done", "failed", "cancelled")

Runner = Callable[[str, dict], Awaitable[str]]


class TaskManager:
    def __init__(self, runner: Runner, *, max_parallel: int = 2,
                 notify: Optional[Callable[[dict], None]] = None,
                 is_resumable: Callable[[str, dict], bool] = lambda t, a: False,
                 path: Optional[Path] = None, timeout: float = 900.0):
        self._runner = runner
        self._notify = notify
        self._is_resumable = is_resumable
        self.path = Path(path) if path else DEFAULT_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_parallel = max(1, int(max_parallel))
        self.timeout = timeout
        self._lock = threading.RLock()
        self._tasks: dict[str, dict] = {}
        self._handles: dict[str, asyncio.Task] = {}
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._sem: Optional[asyncio.Semaphore] = None
        self._load()

    # ── persistence ──────────────────────────────────────────────────────
    def _load(self) -> None:
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(rows, list):
                for r in rows:
                    if isinstance(r, dict) and r.get("id") and r.get("tool"):
                        self._tasks[str(r["id"])] = r
        except FileNotFoundError:
            pass
        except Exception:
            # Keep a copy of a corrupt journal instead of overwriting it.
            try:
                os.replace(self.path, self.path.with_suffix(".corrupt.json"))
            except OSError:
                pass

    def _save(self) -> None:
        with self._lock:
            rows = sorted(self._tasks.values(), key=lambda r: r.get("created", 0))
            finished = [r for r in rows if r.get("status") in FINISHED]
            if len(finished) > KEEP_FINISHED:
                drop = {r["id"] for r in finished[:len(finished) - KEEP_FINISHED]}
                rows = [r for r in rows if r["id"] not in drop]
                for i in drop:
                    self._tasks.pop(i, None)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)

    def _set(self, task_id: str, **fields) -> dict:
        with self._lock:
            t = self._tasks[task_id]
            t.update(fields)
            t["updated"] = time.time()
            self._save()
            return dict(t)

    # ── startup ──────────────────────────────────────────────────────────
    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> dict:
        """Bind to the running loop and recover tasks from the last run.

        Returns {"resumed": [...], "waiting": [...]} for the startup message.
        """
        self._loop = loop
        self._sem = asyncio.Semaphore(self.max_parallel)
        resumed, waiting = [], []
        with self._lock:
            for t in sorted(self._tasks.values(), key=lambda r: r.get("created", 0)):
                if t.get("status") not in ACTIVE + ("interrupted",):
                    continue
                if t.get("status") in ACTIVE:
                    t["status"] = "interrupted"
                    t["note"] = "JARVIS stopped while this task was running."
                auto = (t.get("resumable") and t.get("attempts", 0) < MAX_ATTEMPTS
                        and not t.get("needs_user"))
                if auto:
                    t["status"] = "queued"
                    resumed.append(dict(t))
                else:
                    t["needs_user"] = True
                    waiting.append(dict(t))
            self._save()
        for t in resumed:
            self._launch(t["id"])
        return {"resumed": resumed, "waiting": waiting}

    # ── API used by main.py tools ────────────────────────────────────────
    def submit(self, tool: str, args: dict, title: str = "", chat_id: str = "") -> dict:
        if self._loop is None:
            raise RuntimeError("Task manager is not running yet.")
        tid = secrets.token_hex(3)
        while tid in self._tasks:
            tid = secrets.token_hex(3)
        now = time.time()
        task = {
            "id": tid, "title": (title or tool).strip()[:80], "tool": tool,
            "args": dict(args or {}), "chat_id": chat_id, "status": "queued",
            "created": now, "updated": now, "attempts": 0, "result": "",
            "error": "", "note": "",
            "resumable": bool(self._is_resumable(tool, dict(args or {}))),
        }
        with self._lock:
            self._tasks[tid] = task
            self._save()
        self._launch_threadsafe(tid)
        return dict(task)

    def resume(self, task_id: str) -> dict:
        t = self.get(task_id)
        if t is None:
            raise KeyError(task_id)
        if t["status"] in ACTIVE:
            return t
        self._set(task_id, status="queued", needs_user=False, error="", note="resumed by user")
        self._launch_threadsafe(task_id)
        return self.get(task_id)

    def cancel(self, task_id: str) -> dict:
        t = self.get(task_id)
        if t is None:
            raise KeyError(task_id)
        if t["status"] in FINISHED:
            return t
        h = self._handles.get(task_id)
        self._set(task_id, status="cancelled", note="cancelled by user", needs_user=False)
        if h is not None and self._loop is not None:
            self._loop.call_soon_threadsafe(h.cancel)
        return self.get(task_id)

    def get(self, task_id: str) -> Optional[dict]:
        with self._lock:
            t = self._tasks.get(str(task_id or "").strip().lstrip("#"))
            return dict(t) if t else None

    def list(self, status: str = "", chat_id: str = "", limit: int = 20) -> list[dict]:
        with self._lock:
            rows = [dict(t) for t in self._tasks.values()]
        if status == "active":
            rows = [r for r in rows if r["status"] in ACTIVE]
        elif status == "unfinished":
            rows = [r for r in rows if r["status"] in ACTIVE + ("interrupted",)]
        elif status:
            rows = [r for r in rows if r["status"] == status]
        if chat_id:
            rows = [r for r in rows if r.get("chat_id") == chat_id]
        rows.sort(key=lambda r: r.get("updated", 0), reverse=True)
        return rows[:limit]

    def running_count(self) -> int:
        with self._lock:
            return sum(1 for t in self._tasks.values() if t["status"] == "running")

    def shutdown(self) -> None:
        """Mark live tasks interrupted (they resume on next start if allowed)."""
        with self._lock:
            for t in self._tasks.values():
                if t["status"] in ACTIVE:
                    t["status"] = "interrupted"
                    t["note"] = "JARVIS was closed while this task was running."
            self._save()
        for h in list(self._handles.values()):
            try:
                h.cancel()
            except Exception:
                pass

    # ── execution ────────────────────────────────────────────────────────
    def _launch_threadsafe(self, task_id: str) -> None:
        loop = self._loop
        if loop is None:
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._launch(task_id)
        else:
            loop.call_soon_threadsafe(self._launch, task_id)

    def _launch(self, task_id: str) -> None:
        if task_id in self._handles and not self._handles[task_id].done():
            return
        h = asyncio.ensure_future(self._run(task_id), loop=self._loop)
        self._handles[task_id] = h
        h.add_done_callback(lambda _f, i=task_id: self._handles.pop(i, None))

    async def _run(self, task_id: str) -> None:
        assert self._sem is not None
        async with self._sem:
            t = self.get(task_id)
            if t is None or t["status"] != "queued":
                return
            self._set(task_id, status="running", started=time.time(),
                      attempts=int(t.get("attempts", 0)) + 1)
            try:
                result = await asyncio.wait_for(
                    self._runner(t["tool"], dict(t["args"])), timeout=self.timeout)
                final = self._set(task_id, status="done", finished=time.time(),
                                  result=str(result or "Done.")[:RESULT_LIMIT])
            except asyncio.CancelledError:
                cur = self.get(task_id) or {}
                if cur.get("status") != "cancelled":
                    # Shutdown, not the user: leave it for recovery.
                    self._set(task_id, status="interrupted",
                              note="JARVIS stopped while this task was running.")
                raise
            except asyncio.TimeoutError:
                final = self._set(task_id, status="failed", finished=time.time(),
                                  error=f"Timed out after {int(self.timeout)} s.")
            except Exception as exc:
                final = self._set(task_id, status="failed", finished=time.time(),
                                  error=f"{type(exc).__name__}: {exc}"[:500])
        if self._notify:
            try:
                self._notify(final)
            except Exception:
                pass


def describe(task: dict) -> str:
    """One line for the model / the log."""
    status = task.get("status", "?")
    line = f"#{task.get('id')} [{status}] {task.get('title')}"
    if status == "done" and task.get("result"):
        line += f" → {str(task['result'])[:160]}"
    elif status == "failed" and task.get("error"):
        line += f" → error: {task['error'][:160]}"
    elif status == "interrupted":
        line += " → interrupted by a restart; say 'resume task " + str(task.get("id")) + "'"
    return line
