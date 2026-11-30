"""
core/chat_store.py — several separate conversations that survive a restart.

Before this, JARVIS had exactly one conversation and it lived in RAM
(`_session_log`). A crash, a restart, or even a reconnect whose resume handle
had expired, and everything said so far was gone.

LAYOUT (all local, under memory/chats/)
    index.json      {"active": "<id>", "chats": {"<id>": {title, created,
                     updated, messages}}}  — rewritten atomically
    <id>.jsonl      one JSON object per line: {"role", "text", "ts"}
                     append-only, so a crash mid-write loses at most the
                     line being written; a torn last line is skipped on read.

Thread-safe: the receive loop, the Qt chat panel and the task manager all call
in from different threads.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Optional


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


DEFAULT_DIR = _base_dir() / "memory" / "chats"
_ID_RE = re.compile(r"^[a-f0-9]{12}$")
MAX_TEXT = 8000


def _now() -> float:
    return round(time.time(), 3)


def _atomic_write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _auto_title(text: str) -> str:
    words = re.sub(r"\s+", " ", str(text or "")).strip().split(" ")
    title = " ".join(words[:7]).strip(" .,!?:;")
    return (title[:60] or "New chat")


class ChatStore:
    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else DEFAULT_DIR
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._index = self._load_index()
        if not self._index["chats"]:
            self.create()
        elif self._index.get("active") not in self._index["chats"]:
            self._index["active"] = self._latest_id()
            self._save_index()

    # ── index ────────────────────────────────────────────────────────────
    def _index_path(self) -> Path:
        return self.root / "index.json"

    def _load_index(self) -> dict:
        try:
            data = json.loads(self._index_path().read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("chats"), dict):
                data["chats"] = {k: v for k, v in data["chats"].items()
                                 if _ID_RE.match(k) and isinstance(v, dict)}
                return data
        except Exception:
            pass
        # Rebuild from whatever .jsonl files exist (index lost or corrupt).
        chats = {}
        for f in self.root.glob("*.jsonl"):
            if _ID_RE.match(f.stem):
                st = f.stat()
                chats[f.stem] = {"title": "Recovered chat", "created": st.st_mtime,
                                 "updated": st.st_mtime, "messages": 0}
        return {"active": None, "chats": chats}

    def _save_index(self) -> None:
        _atomic_write(self._index_path(), self._index)

    def _latest_id(self) -> Optional[str]:
        chats = self._index["chats"]
        if not chats:
            return None
        return max(chats, key=lambda k: chats[k].get("updated", 0))

    def _check(self, chat_id: str) -> str:
        if not _ID_RE.match(str(chat_id or "")) or chat_id not in self._index["chats"]:
            raise KeyError(f"No chat with id {chat_id!r}")
        return chat_id

    # ── public API ───────────────────────────────────────────────────────
    @property
    def active_id(self) -> str:
        with self._lock:
            return self._index["active"]

    def create(self, title: str = "") -> str:
        with self._lock:
            cid = secrets.token_hex(6)
            now = _now()
            self._index["chats"][cid] = {
                "title": (title.strip()[:60] or "New chat"),
                "auto_title": not title.strip(),
                "created": now, "updated": now, "messages": 0,
            }
            self._index["active"] = cid
            (self.root / f"{cid}.jsonl").touch()
            self._save_index()
            return cid

    def set_active(self, chat_id: str) -> dict:
        with self._lock:
            self._check(chat_id)
            self._index["active"] = chat_id
            self._save_index()
            return self.info(chat_id)

    def info(self, chat_id: str) -> dict:
        with self._lock:
            self._check(chat_id)
            return {"id": chat_id, **self._index["chats"][chat_id]}

    def list(self) -> list[dict]:
        with self._lock:
            rows = [{"id": k, **v} for k, v in self._index["chats"].items()]
        rows.sort(key=lambda r: r.get("updated", 0), reverse=True)
        return rows

    def find(self, query: str) -> Optional[str]:
        """Resolve an id, an exact title, or a title fragment to a chat id."""
        q = str(query or "").strip()
        if not q:
            return None
        with self._lock:
            if q in self._index["chats"]:
                return q
            ql = q.lower()
            rows = self.list()
            for r in rows:
                if r["title"].lower() == ql:
                    return r["id"]
            for r in rows:
                if ql in r["title"].lower():
                    return r["id"]
        if q.isdigit():                       # "chat 2" in the listed order
            i = int(q) - 1
            if 0 <= i < len(rows):
                return rows[i]["id"]
        return None

    def rename(self, chat_id: str, title: str) -> dict:
        with self._lock:
            self._check(chat_id)
            meta = self._index["chats"][chat_id]
            meta["title"] = (str(title).strip()[:60] or meta["title"])
            meta["auto_title"] = False
            self._save_index()
            return self.info(chat_id)

    def delete(self, chat_id: str) -> str:
        """Delete a chat; returns the id that is active afterwards."""
        with self._lock:
            self._check(chat_id)
            self._index["chats"].pop(chat_id)
            try:
                (self.root / f"{chat_id}.jsonl").unlink()
            except OSError:
                pass
            if self._index["active"] == chat_id:
                self._index["active"] = self._latest_id()
            if not self._index["chats"]:
                return self.create()
            self._save_index()
            return self._index["active"]

    def append(self, role: str, text: str, chat_id: Optional[str] = None) -> None:
        text = str(text or "").strip()
        if not text:
            return
        with self._lock:
            cid = chat_id or self._index["active"]
            if cid not in self._index["chats"]:
                return
            line = json.dumps({"role": str(role)[:16], "text": text[:MAX_TEXT], "ts": _now()},
                              ensure_ascii=False)
            with open(self.root / f"{cid}.jsonl", "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
            meta = self._index["chats"][cid]
            meta["messages"] = int(meta.get("messages", 0)) + 1
            meta["updated"] = _now()
            if role == "user" and meta.get("auto_title", True):
                meta["title"] = _auto_title(text)      # first thing the user said
                meta["auto_title"] = False
            self._save_index()

    def messages(self, chat_id: Optional[str] = None, limit: int = 200) -> list[dict]:
        with self._lock:
            cid = chat_id or self._index["active"]
            path = self.root / f"{cid}.jsonl"
            if cid not in self._index["chats"] or not path.exists():
                return []
            out = []
            with open(path, encoding="utf-8", errors="replace") as fh:
                for raw in fh:
                    try:
                        row = json.loads(raw)
                        if isinstance(row, dict) and row.get("text"):
                            out.append(row)
                    except json.JSONDecodeError:
                        continue          # torn last line after a crash
            return out[-limit:] if limit else out

    def context_text(self, chat_id: Optional[str] = None, max_chars: int = 6000,
                     assistant_name: str = "JARVIS") -> str:
        """The tail of a chat as plain 'User: … / JARVIS: …' lines."""
        lines = []
        total = 0
        for row in reversed(self.messages(chat_id, limit=80)):
            who = "User" if row.get("role") == "user" else (
                assistant_name if row.get("role") == "assistant" else "Note")
            line = f"{who}: {row['text']}"
            if total + len(line) > max_chars:
                break
            lines.append(line)
            total += len(line) + 1
        return "\n".join(reversed(lines))
