"""Tests for the background task journal, the multi-chat store and the
resource governor. Pure Python — no Qt, no network, no API key."""

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.chat_store import ChatStore                       # noqa: E402
from core.task_manager import TaskManager, describe         # noqa: E402
from core import resource_governor as rg                    # noqa: E402


class ChatStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_starts_with_one_active_chat(self):
        s = ChatStore(self.root)
        self.assertEqual(len(s.list()), 1)
        self.assertTrue(s.active_id)

    def test_messages_survive_restart_and_title_is_automatic(self):
        s = ChatStore(self.root)
        s.append("user", "build me a website for my shop")
        s.append("assistant", "Sure, what should it sell?")
        s2 = ChatStore(self.root)                      # "restart"
        self.assertEqual(s2.active_id, s.active_id)
        msgs = s2.messages()
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant"])
        self.assertEqual(s2.info(s2.active_id)["title"], "build me a website for my shop")
        self.assertIn("JARVIS: Sure", s2.context_text())

    def test_separate_chats_and_switching(self):
        s = ChatStore(self.root)
        a = s.active_id
        s.append("user", "chat A message")
        b = s.create("Trading bot")
        s.append("user", "chat B message")
        self.assertEqual(s.active_id, b)
        self.assertEqual(s.find("trading"), b)
        s.set_active(a)
        self.assertEqual(s.messages()[0]["text"], "chat A message")
        self.assertEqual(s.messages(b)[0]["text"], "chat B message")

    def test_torn_last_line_is_ignored(self):
        s = ChatStore(self.root)
        s.append("user", "ok line")
        with open(self.root / f"{s.active_id}.jsonl", "a", encoding="utf-8") as fh:
            fh.write('{"role": "user", "text": "half writ')
        self.assertEqual(len(ChatStore(self.root).messages()), 1)

    def test_delete_keeps_one_chat(self):
        s = ChatStore(self.root)
        only = s.active_id
        new_active = s.delete(only)
        self.assertNotEqual(new_active, only)
        self.assertEqual(len(s.list()), 1)

    def test_lost_index_is_rebuilt(self):
        s = ChatStore(self.root)
        s.append("user", "keep me")
        (self.root / "index.json").write_text("{broken", encoding="utf-8")
        s2 = ChatStore(self.root)
        self.assertEqual(s2.messages()[0]["text"], "keep me")


class TaskManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "tasks.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_tasks_run_in_parallel_up_to_limit(self):
        running = {"now": 0, "peak": 0}

        async def runner(tool, args):
            running["now"] += 1
            running["peak"] = max(running["peak"], running["now"])
            await asyncio.sleep(0.05)
            running["now"] -= 1
            return f"{tool} ok {args.get('n')}"

        done = []

        async def main():
            tm = TaskManager(runner, max_parallel=2, notify=done.append, path=self.path)
            tm.attach_loop(asyncio.get_running_loop())
            for n in range(5):
                tm.submit("web_search", {"n": n}, title=f"search {n}")
            while len(done) < 5:
                await asyncio.sleep(0.01)
            return tm

        tm = asyncio.run(main())
        self.assertEqual(running["peak"], 2)
        self.assertTrue(all(t["status"] == "done" for t in done))
        self.assertIn("→", describe(done[0]))
        self.assertEqual(len(json.loads(self.path.read_text())), 5)
        self.assertEqual(tm.list(status="active"), [])

    def test_restart_resumes_safe_tasks_and_holds_others(self):
        # Simulate a crash: journal says two tasks were running.
        self.path.write_text(json.dumps([
            {"id": "aaa111", "tool": "web_search", "args": {}, "title": "safe",
             "status": "running", "created": 1, "attempts": 1, "resumable": True},
            {"id": "bbb222", "tool": "send_message", "args": {}, "title": "risky",
             "status": "running", "created": 2, "attempts": 1, "resumable": False},
        ]))
        ran = []

        async def runner(tool, args):
            ran.append(tool)
            return "fine"

        async def main():
            tm = TaskManager(runner, max_parallel=2, path=self.path)
            rec = tm.attach_loop(asyncio.get_running_loop())
            await asyncio.sleep(0.05)
            return tm, rec

        tm, rec = asyncio.run(main())
        self.assertEqual([t["id"] for t in rec["resumed"]], ["aaa111"])
        self.assertEqual([t["id"] for t in rec["waiting"]], ["bbb222"])
        self.assertEqual(ran, ["web_search"])
        self.assertEqual(tm.get("bbb222")["status"], "interrupted")

    def test_cancel_and_failure(self):
        async def runner(tool, args):
            if tool == "boom":
                raise ValueError("bad")
            await asyncio.sleep(5)
            return "never"

        out = []

        async def main():
            tm = TaskManager(runner, max_parallel=2, notify=out.append, path=self.path)
            tm.attach_loop(asyncio.get_running_loop())
            slow = tm.submit("slow", {})
            tm.submit("boom", {})
            await asyncio.sleep(0.05)
            tm.cancel(slow["id"])
            await asyncio.sleep(0.05)
            return tm, slow["id"]

        tm, slow_id = asyncio.run(main())
        self.assertEqual(tm.get(slow_id)["status"], "cancelled")
        self.assertEqual(out[0]["status"], "failed")
        self.assertIn("bad", out[0]["error"])


class GovernorTests(unittest.TestCase):
    def test_tiers_follow_hardware(self):
        weak = rg.Hardware(cpu_logical=2, cpu_physical=2, ram_gb=4)
        mid = rg.Hardware(cpu_logical=4, cpu_physical=4, ram_gb=8)
        big = rg.Hardware(cpu_logical=16, cpu_physical=8, ram_gb=32, gpu_name="RTX")
        self.assertEqual(rg.compute_limits(weak).tier, "low")
        self.assertEqual(rg.compute_limits(mid).tier, "medium")
        self.assertEqual(rg.compute_limits(big).tier, "high")
        self.assertEqual(rg.compute_limits(weak).max_parallel_tasks, 1)
        self.assertEqual(rg.compute_limits(weak).reserve_cores, 0)

    def test_user_mode_overrides(self):
        big = rg.Hardware(cpu_logical=16, ram_gb=32)
        self.assertEqual(rg.compute_limits(big, {"mode": "eco"}).tier, "low")
        self.assertEqual(rg.compute_limits(big, {"max_cpu_percent": 30}).max_cpu_percent, 30)

    def test_throttles_under_load_and_recovers(self):
        g = rg.ResourceGovernor(hw=rg.Hardware(cpu_logical=8, ram_gb=16), cfg={})
        base = g.frame_ms(active=True)
        g.update(95.0)
        g.update(95.0)
        self.assertTrue(g.under_pressure)
        self.assertGreater(g.frame_ms(active=True), base)
        for _ in range(20):
            g.update(10.0)
        self.assertFalse(g.under_pressure)
        self.assertEqual(g.frame_ms(active=True), base)


if __name__ == "__main__":
    unittest.main()
