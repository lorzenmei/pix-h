"""Regression tests for multi-chat interruption on a shared (slow / overloaded) model.

Covers the three root causes found on glm-5.4:
  1. A reconnecting WebSocket used to hard-kill every running Pi session on the old hub
     (dangling toolCall, no error) -> sessions are now adopted / detached, stop() is graceful.
  2. A terminal retry failure used to break the RPC reader or start another replay
     chain -> only Pi retries provider errors and the same session stays usable.
  3. Coordinator queue timeout (90 s) aborted slow multi-chat admissions -> raised to 300 s.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import config_store  # noqa: E402
import pix_web_server  # noqa: E402
from conversation_hub import ConversationHub  # noqa: E402
from run_guards import (  # noqa: E402
    CONTINUE_DEFAULT, RunGuards, is_cancelled_request_error,
)
from turn_lifecycle import TurnLifecycle  # noqa: E402


class _FakeProc:
    def __init__(self):
        self.returncode = None
        self.stdin = None
        self.waited = 0

    async def wait(self):
        self.waited += 1
        self.returncode = 0


class _FakeSession:
    """Minimal AsyncPiSession stand-in exposing only what ConversationHub touches."""

    def __init__(self, project="", session_file="", running=False, online=True):
        self.project, self.session_file, self.running, self.online = project, session_file, running, online
        self._proc = _FakeProc()
        self.sent = []
        self.sink = None
        self.stopped = 0

    def rebind_send(self, send):
        self.sink = send

    def _pi_alive(self):
        return self._proc is not None and self._proc.returncode is None

    async def send_cmd(self, cmd):
        self.sent.append(cmd)
        return "rid"

    async def stop(self, *, graceful=True, force=False):
        self.stopped += 1
        self.online = False
        self.running = False


class RetrySettlementTests(unittest.TestCase):
    def test_retry_failure_falls_back_to_attempt_error_and_cancellation_is_aborted(self):
        for event, expected in (({}, ("error", "attempt failed")),
                                ({"finalError": "Retry cancelled"}, ("aborted", ""))):
            with self.subTest(event=event):
                turn = TurnLifecycle()
                turn.observe({"type": "agent_start"})
                turn.observe({"type": "message_end", "message": {"role": "assistant", "stopReason": "error",
                                                                "errorMessage": "attempt failed"}})
                turn.observe({"type": "agent_end", "willRetry": True})
                turn.observe({"type": "auto_retry_end", "success": False, **event})
                self.assertIsNotNone(turn.probe_key)
                result = turn.finish(native=True)
                self.assertEqual((result.status, result.error), expected)

    def test_turn_lifecycle_keeps_error_text_and_clears_on_user_abort(self):
        tl = TurnLifecycle()
        tl.observe({"type": "agent_start"})
        tl.observe({"type": "message_end", "message": {
            "role": "assistant", "stopReason": "error",
            "errorMessage": "custom API error (529): overloaded", "content": []}})
        tl.observe({"type": "agent_end"})
        result = tl.finish(native=True)
        self.assertEqual(result.status, "error")
        self.assertIn("529", result.error)

        tl.observe({"type": "agent_start"})
        tl.observe({"type": "message_end", "message": {
            "role": "assistant", "stopReason": "error", "errorMessage": "boom", "content": []}})
        tl.acknowledge_abort(tl.run_id)
        result2 = tl.finish(native=True)
        self.assertEqual(result2.status, "aborted")
        self.assertEqual(result2.error, "")

    def test_cancelled_request_is_resumed_unless_the_user_aborted(self):
        self.assertTrue(is_cancelled_request_error("Request cancelled"))
        self.assertTrue(is_cancelled_request_error("Retry cancelled"))
        self.assertFalse(is_cancelled_request_error("custom API error (529): overloaded"))

        async def _run():
            s = object.__new__(pix_web_server.AsyncPiSession)
            s._guards = RunGuards()
            s._guards.new_user_turn()
            s.online, s.running, s._proc = True, False, _FakeProc()
            s._proc.stdin = object()
            s._user_abort_sent = False
            sent, notices = [], []
            async def send_cmd(cmd, **kw):
                sent.append(cmd); return "rid"
            async def _emit(pkt):
                notices.append(pkt)
            s.send_cmd, s._emit = send_cmd, _emit
            from turn_lifecycle import TurnResult
            await s._maybe_auto_continue(TurnResult("r1", "error", 1, 1, "", "Request cancelled"))
            self.assertEqual(len(notices), 1)
            self.assertIn("请求被中断", notices[0]["text"])
            self.assertEqual(sent[0]["message"], CONTINUE_DEFAULT)
            self.assertTrue(sent[0]["_pixAutoContinue"])

            # An explicit user stop must never be auto-resumed.
            s._guards.new_user_turn()
            s._user_abort_sent = True
            sent.clear(); notices.clear()
            await s._maybe_auto_continue(TurnResult("r2", "error", 1, 1, "", "Request cancelled"))
            self.assertEqual(sent, [])
            self.assertEqual(notices, [])
        asyncio.run(_run())

    def test_retry_exhaustion_preserves_reader_and_allows_next_prompt(self):
        async def _run():
            stream = asyncio.StreamReader()
            packets, sent = [], []

            async def sink(packet):
                packets.append(packet)

            s = pix_web_server.AsyncPiSession(sink)
            s._proc = _FakeProc()
            s._proc.stdout = stream
            s._proc.stdin = object()
            s.online = True

            async def send_cmd(cmd):
                sent.append(cmd)
                return "rid"

            s.send_cmd = send_cmd

            def feed(*records):
                stream.feed_data(b"".join(json.dumps(r).encode() + b"\n" for r in records))

            reader = asyncio.create_task(s._read_stdout())
            try:
                failure = "Request timed out: UND_ERR_CONNECT_TIMEOUT"
                feed({"type": "agent_start"}, {"type": "auto_retry_start", "attempt": 1},
                     {"type": "message_end", "message": {"role": "assistant", "stopReason": "error",
                                                          "errorMessage": "previous attempt"}},
                     {"type": "agent_end"}, {"type": "auto_retry_end", "success": False, "finalError": failure},
                     {"type": "agent_settled"})
                await asyncio.sleep(0)
                self.assertTrue(s.online)
                self.assertFalse(s.running)
                self.assertFalse(reader.done())
                self.assertEqual(s.last_completion.status, "error")
                self.assertEqual(packets[-1]["event"]["finalError"], failure)
                self.assertFalse(any(cmd["type"] == "prompt" for cmd in sent))

                await s.send_cmd({"type": "prompt", "message": "second"})
                feed({"type": "agent_start"}, {"type": "message_end", "message": {
                    "role": "assistant", "stopReason": "stop", "content": "working"}},
                     {"type": "agent_end"}, {"type": "agent_settled"})
                await asyncio.sleep(0)
                self.assertEqual(s.last_completion.reply, "working")
                self.assertNotIn("finalError", packets[-1]["event"])
            finally:
                stream.feed_eof()
                await reader
        asyncio.run(_run())


class HubAdoptionTests(unittest.TestCase):
    def setUp(self):
        ConversationHub._adoptable.clear()

    def tearDown(self):
        ConversationHub._adoptable.clear()

    def test_close_detaches_running_session_and_next_hub_adopts_it(self):
        async def _run():
            old = ConversationHub(lambda pkt: None, None)
            s = _FakeSession("C:/p", "C:/p/s.jsonl", running=True, online=True)
            old.sessions.append(s); old.queues[s] = []; old.current = s
            old._remember_adoptable(s)
            await old.close(keep_running=True)
            self.assertEqual(s.stopped, 0, "a running turn must not be killed when its socket goes away")
            self.assertIsNone(s.sink)
            self.assertIn(s, ConversationHub._adoptable.values())

            # The reconnecting client selects the same project+session -> adoption, no new process.
            new = ConversationHub(lambda pkt: None, None)
            async def factory(send):
                raise AssertionError("must not spawn a twin session while the old one is alive")
            new.factory = factory
            adopted = await new.select("C:/p", "C:/p/s.jsonl", False, view=1)
            self.assertIs(adopted, s)
            self.assertIsNotNone(s.sink)
            self.assertEqual(s.stopped, 0)
            self.assertTrue(any(c.get("type") == "get_state" for c in s.sent))

            # Idle sessions are still stopped on close; keep_running=False stops everything.
            s.running = False
            await new.close(keep_running=True)
            self.assertEqual(s.stopped, 1)

            s2 = _FakeSession("C:/p", "C:/p/t.jsonl", running=True)
            h3 = ConversationHub(lambda pkt: None, None)
            h3.sessions.append(s2); h3.queues[s2] = []
            await h3.close(keep_running=False)
            self.assertEqual(s2.stopped, 1)
        asyncio.run(_run())

    def test_stop_refuses_to_kill_a_running_turn(self):
        async def _run():
            s = object.__new__(pix_web_server.AsyncPiSession)
            proc = _FakeProc()
            s.running, s.online, s._proc = True, True, proc
            s._send = object()
            await s.stop()
            self.assertIs(s._proc, proc)
            self.assertTrue(s.running)
            self.assertIsNone(s._send, "detach the sink instead of killing the in-flight turn")
        asyncio.run(_run())

    def test_stale_hub_cannot_stop_or_rebind_an_adopted_session(self):
        async def _run():
            old = ConversationHub(lambda pkt: None, None)
            s = _FakeSession("C:/p", "C:/p/s.jsonl", running=True, online=True)
            old.sessions.append(s); old.queues[s] = []; old.current = s
            old._claim(s)
            old._remember_adoptable(s)

            new = ConversationHub(lambda pkt: None, None)
            adopted = await new.select("C:/p", "C:/p/s.jsonl", False, view=2)
            self.assertIs(adopted, s)
            self.assertEqual(s.owner_token, new.uid)
            sink = s.sink

            # The half-open old socket finally closes AFTER the new hub took over.
            await old.close(keep_running=True)
            self.assertEqual(s.stopped, 0, "the stale hub must not kill the adopted session")
            self.assertIs(s.sink, sink, "the stale hub must not detach the new sink")
            self.assertIs(new.current, s)

            # Even an explicit stale release must not stop the live process.
            await old.release(s)
            self.assertEqual(s.stopped, 0)
        asyncio.run(_run())

    def test_stale_adoptable_entry_is_pruned(self):
        dead = _FakeSession("C:/p", "C:/p/gone.jsonl", running=False, online=False)
        dead._proc.returncode = 1
        ConversationHub._adoptable[ConversationHub._adopt_key("C:/p", "C:/p/gone.jsonl")] = dead
        hub = ConversationHub(lambda pkt: None, None)
        self.assertIsNone(hub._take_adoptable("C:/p", "C:/p/gone.jsonl"))
        self.assertEqual(ConversationHub._adoptable, {})


class CoordinatorTimeoutTests(unittest.TestCase):
    def test_queue_timeout_default_raised_for_slow_shared_models(self):
        self.assertEqual(config_store.EXECUTION_RESOURCE_DEFAULTS["queue_timeout_seconds"], 300)
        import request_coordinator
        self.assertEqual(request_coordinator.DEFAULT_SETTINGS["queue_timeout_seconds"], 300)


if __name__ == "__main__":
    unittest.main()
