"""
core/chat_panel.py — the 💬 CHATS window: saved conversations + background tasks.

A non-modal window opened from the HUD header. Left: every saved chat, newest
first, the current one marked. Right: that chat's transcript. Buttons create,
open (switch JARVIS to), rename and delete chats. The TASKS tab lists background
tasks with live status and lets the user cancel or resume them.

It talks only to a controller object (JarvisLive in main.py) through these
methods, all safe to call from the Qt thread:
    chat_list() chat_active() chat_messages(id) chat_new(title) chat_switch(id)
    chat_rename(id, title) chat_delete(id) task_list() task_cancel(id)
    task_resume(id) perf_status()
"""

from __future__ import annotations

import html
import time

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QInputDialog, QLabel, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QSplitter, QTabWidget, QTextBrowser, QVBoxLayout,
    QWidget,
)

_STYLE = """
QDialog, QWidget { background: #050b12; color: #cfefff; }
QListWidget, QTextBrowser { background: #08131d; border: 1px solid #12425a;
    border-radius: 4px; font-family: Consolas, 'Courier New', monospace; font-size: 10pt; }
QListWidget::item { padding: 6px 4px; border-bottom: 1px solid #0d2533; }
QListWidget::item:selected { background: #0e3a52; color: #ffffff; }
QPushButton { background: transparent; color: #4fd8ff; border: 1px solid #1b5f7d;
    border-radius: 3px; padding: 5px 10px; font-family: Consolas; font-size: 8pt; font-weight: bold; }
QPushButton:hover { color: #ffffff; border-color: #4fd8ff; background: #0b2a3a; }
QPushButton:disabled { color: #2f5566; border-color: #123344; }
QTabWidget::pane { border: 1px solid #12425a; }
QTabBar::tab { background: #08131d; color: #6fb5cc; padding: 6px 14px;
    font-family: Consolas; font-size: 8pt; }
QTabBar::tab:selected { color: #ffffff; background: #0e3a52; }
QLabel { font-family: Consolas; font-size: 8pt; color: #6fb5cc; }
"""

_STATUS_ICON = {
    "queued": "◌", "running": "◐", "done": "●", "failed": "✕",
    "cancelled": "⊘", "interrupted": "❙❙",
}


def _ago(ts) -> str:
    try:
        d = max(0, time.time() - float(ts))
    except (TypeError, ValueError):
        return ""
    if d < 60:
        return "just now"
    if d < 3600:
        return f"{int(d // 60)} min ago"
    if d < 86400:
        return f"{int(d // 3600)} h ago"
    return time.strftime("%d %b", time.localtime(float(ts)))


class ChatPanel(QDialog):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.ctrl = controller
        self.setWindowTitle("JARVIS — Chats & Tasks")
        self.setModal(False)
        self.resize(900, 560)
        self.setStyleSheet(_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        self._perf = QLabel("")
        self._perf.setWordWrap(True)
        root.addWidget(self._perf)

        tabs = QTabWidget()
        root.addWidget(tabs, 1)
        tabs.addTab(self._build_chats_tab(), "💬  CHATS")
        tabs.addTab(self._build_tasks_tab(), "⚙  BACKGROUND TASKS")

        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)

    # ── layout ───────────────────────────────────────────────────────────
    def _build_chats_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        split = QSplitter(Qt.Orientation.Horizontal)
        self._chat_list = QListWidget()
        self._chat_list.currentItemChanged.connect(lambda *_: self._show_selected())
        self._chat_list.itemDoubleClicked.connect(lambda *_: self._open_selected())
        self._transcript = QTextBrowser()
        self._transcript.setOpenExternalLinks(False)
        split.addWidget(self._chat_list)
        split.addWidget(self._transcript)
        split.setSizes([300, 600])
        lay.addWidget(split, 1)

        row = QHBoxLayout()
        for text, slot in (("＋ NEW CHAT", self._new_chat), ("▶ OPEN IN JARVIS", self._open_selected),
                           ("✎ RENAME", self._rename_selected), ("🗑 DELETE", self._delete_selected)):
            b = QPushButton(text)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, f=slot: f())
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        return w

    def _build_tasks_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        split = QSplitter(Qt.Orientation.Horizontal)
        self._task_list = QListWidget()
        self._task_list.currentItemChanged.connect(lambda *_: self._show_task())
        self._task_detail = QTextBrowser()
        split.addWidget(self._task_list)
        split.addWidget(self._task_detail)
        split.setSizes([420, 480])
        lay.addWidget(split, 1)
        row = QHBoxLayout()
        self._cancel_btn = QPushButton("⊘ CANCEL TASK")
        self._resume_btn = QPushButton("↻ RESUME TASK")
        self._cancel_btn.clicked.connect(lambda _c=False: self._task_action("cancel"))
        self._resume_btn.clicked.connect(lambda _c=False: self._task_action("resume"))
        row.addWidget(self._cancel_btn)
        row.addWidget(self._resume_btn)
        row.addStretch(1)
        lay.addLayout(row)
        return w

    # ── show / refresh ───────────────────────────────────────────────────
    def show_panel(self) -> None:
        self.refresh(force=True)
        self.show()
        self.raise_()
        self.activateWindow()
        self._timer.start(2000)

    def closeEvent(self, ev):
        self._timer.stop()
        super().closeEvent(ev)

    def hideEvent(self, ev):
        self._timer.stop()
        super().hideEvent(ev)

    def refresh(self, force: bool = False) -> None:
        try:
            self._perf.setText(self.ctrl.perf_status())
        except Exception:
            pass
        self._refresh_chats(force)
        self._refresh_tasks()

    def _refresh_chats(self, force: bool = False) -> None:
        try:
            rows = self.ctrl.chat_list()
            active = self.ctrl.chat_active()
        except Exception as exc:
            self._transcript.setPlainText(f"Could not read chats: {exc}")
            return
        sig = tuple((r["id"], r.get("title"), r.get("messages"), r["id"] == active) for r in rows)
        if not force and sig == getattr(self, "_chat_sig", None):
            return
        self._chat_sig = sig
        keep = self._selected_chat_id() or active
        self._chat_list.blockSignals(True)
        self._chat_list.clear()
        for r in rows:
            mark = "▶ " if r["id"] == active else "   "
            item = QListWidgetItem(
                f"{mark}{r.get('title', 'Chat')}\n     {r.get('messages', 0)} msgs · {_ago(r.get('updated'))}")
            item.setData(Qt.ItemDataRole.UserRole, r["id"])
            if r["id"] == active:
                f = QFont()
                f.setBold(True)
                item.setFont(f)
            self._chat_list.addItem(item)
            if r["id"] == keep:
                self._chat_list.setCurrentItem(item)
        self._chat_list.blockSignals(False)
        self._show_selected()

    def _refresh_tasks(self) -> None:
        try:
            rows = self.ctrl.task_list()
        except Exception:
            return
        sig = tuple((r["id"], r["status"], r.get("updated")) for r in rows)
        if sig == getattr(self, "_task_sig", None):
            return
        self._task_sig = sig
        self._tasks = {r["id"]: r for r in rows}
        keep = self._selected_task_id()
        self._task_list.blockSignals(True)
        self._task_list.clear()
        for r in rows:
            icon = _STATUS_ICON.get(r["status"], "?")
            item = QListWidgetItem(f"{icon}  #{r['id']}  {r.get('title', '')}\n"
                                   f"     {r['status']} · {r['tool']} · {_ago(r.get('updated'))}")
            item.setData(Qt.ItemDataRole.UserRole, r["id"])
            self._task_list.addItem(item)
            if r["id"] == keep:
                self._task_list.setCurrentItem(item)
        if not rows:
            self._task_list.addItem("No background tasks yet. Ask JARVIS to do something "
                                    "\"in the background\" or to do several things at once.")
        self._task_list.blockSignals(False)
        self._show_task()

    # ── chat actions ─────────────────────────────────────────────────────
    def _selected_chat_id(self):
        item = self._chat_list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _show_selected(self) -> None:
        cid = self._selected_chat_id()
        if not cid:
            self._transcript.clear()
            return
        try:
            msgs = self.ctrl.chat_messages(cid)
        except Exception as exc:
            self._transcript.setPlainText(str(exc))
            return
        if not msgs:
            self._transcript.setHtml("<p style='color:#5f8fa3'>No messages yet.</p>")
            return
        parts = []
        for m in msgs:
            role = m.get("role")
            who, col = {"user": ("YOU", "#ffffff"), "assistant": ("JARVIS", "#4fd8ff")}.get(
                role, ("NOTE", "#8aa7b3"))
            t = time.strftime("%d %b %H:%M", time.localtime(m.get("ts", 0)))
            parts.append(
                f"<p><span style='color:{col};font-weight:bold'>{who}</span> "
                f"<span style='color:#3d6577;font-size:8pt'>{t}</span><br>"
                f"<span style='color:#cfefff'>{html.escape(m.get('text', '')).replace(chr(10), '<br>')}"
                f"</span></p>")
        self._transcript.setHtml("".join(parts))
        sb = self._transcript.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _new_chat(self) -> None:
        title, ok = QInputDialog.getText(self, "New chat", "Title (optional):")
        if not ok:
            return
        try:
            self.ctrl.chat_new(title.strip())
        except Exception as exc:
            QMessageBox.warning(self, "New chat", str(exc))
        self.refresh(force=True)

    def _open_selected(self) -> None:
        cid = self._selected_chat_id()
        if not cid:
            return
        try:
            self.ctrl.chat_switch(cid)
        except Exception as exc:
            QMessageBox.warning(self, "Open chat", str(exc))
        self.refresh(force=True)

    def _rename_selected(self) -> None:
        cid = self._selected_chat_id()
        if not cid:
            return
        title, ok = QInputDialog.getText(self, "Rename chat", "New title:")
        if ok and title.strip():
            try:
                self.ctrl.chat_rename(cid, title.strip())
            except Exception as exc:
                QMessageBox.warning(self, "Rename chat", str(exc))
            self.refresh(force=True)

    def _delete_selected(self) -> None:
        cid = self._selected_chat_id()
        if not cid:
            return
        item = self._chat_list.currentItem()
        name = item.text().split("\n")[0].strip("▶ ").strip() if item else "this chat"
        if QMessageBox.question(
                self, "Delete chat",
                f"Delete “{name}” permanently? Its messages cannot be recovered.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.ctrl.chat_delete(cid)
        except Exception as exc:
            QMessageBox.warning(self, "Delete chat", str(exc))
        self.refresh(force=True)

    # ── task actions ─────────────────────────────────────────────────────
    def _selected_task_id(self):
        item = self._task_list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _show_task(self) -> None:
        tid = self._selected_task_id()
        t = getattr(self, "_tasks", {}).get(tid) if tid else None
        self._cancel_btn.setEnabled(bool(t and t["status"] in ("queued", "running", "interrupted")))
        self._resume_btn.setEnabled(bool(t and t["status"] in ("interrupted", "failed", "cancelled")))
        if not t:
            self._task_detail.clear()
            return
        body = t.get("result") or t.get("error") or t.get("note") or "…"
        args = ", ".join(f"{k}={str(v)[:60]}" for k, v in (t.get("args") or {}).items())
        self._task_detail.setHtml(
            f"<p><b style='color:#4fd8ff'>#{t['id']} — {html.escape(t.get('title', ''))}</b><br>"
            f"<span style='color:#6fb5cc'>{t['status']} · tool {html.escape(t['tool'])} · "
            f"attempts {t.get('attempts', 0)}</span><br>"
            f"<span style='color:#3d6577'>{html.escape(args)}</span></p>"
            f"<pre style='white-space:pre-wrap;color:#cfefff'>{html.escape(str(body))}</pre>")

    def _task_action(self, action: str) -> None:
        tid = self._selected_task_id()
        if not tid:
            return
        try:
            (self.ctrl.task_cancel if action == "cancel" else self.ctrl.task_resume)(tid)
        except Exception as exc:
            QMessageBox.warning(self, "Task", str(exc))
        self._task_sig = None
        self.refresh()
