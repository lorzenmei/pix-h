"""Drift guards for a running Pi turn: tool timeouts, silence watchdog, bounded auto-continue."""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import run_guards  # noqa: E402
from run_guards import RunGuards  # noqa: E402
import pix_web_server as server  # noqa: E402


class _Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class RunGuardsUnitTests(unittest.TestCase):
    def setUp(self):
        self.clock = _Clock()
        self.enterContext(patch.object(run_guards, "_clock", self.clock))

    def test_tool_deadline_matches_pix_floor_and_explicit_timeout(self):
        g = RunGuards()
        self.assertEqual(g.tool_deadline(None, "bash"), 315.0)            # 300s bash default + 15
        self.assertEqual(g.tool_deadline({"command": "ls"}, "bash"), 315.0)
        self.assertEqual(g.tool_deadline({"timeout": 900}, "bash"), 915.0)
        self.assertEqual(g.tool_deadline({"timeout": 10}, "bash"), 305.0)  # explicit tiny timeout -> floor (Pi kills it at 10s)
        self.assertEqual(g.tool_deadline({"path": "x"}, "read"), 305.0)   # non-bash sits at the floor
        self.assertEqual(g.tool_deadline({"timeout": "abc"}, "bash"), 315.0)
        self.assertEqual(run_guards.STREAM_SILENCE_TIMEOUT_S, 300.0)
        self.assertEqual(run_guards.MAX_STALL_RECOVERIES, 3)
        self.assertEqual(run_guards.MAX_AUTO_CONTINUES, 3)

    def test_subagent_windows_reserve_local_watchdog_time_and_respect_units(self):
        g = RunGuards()
        for name in ("subagent_run", "subagent_send"):
            with self.subTest(tool=name):
                self.assertEqual(g.tool_deadline(None, name), 630)
                self.assertEqual(g.tool_deadline({"timeout_ms": 900_000}, name), 915)
                self.assertEqual(g.tool_deadline({"timeout_seconds": 900}, name), 915)
                self.assertEqual(g.tool_deadline({"timeout_ms": 900}, name), 630)
        self.assertEqual(g.tool_deadline(None, "subagent_wait"), 615)
        self.assertEqual(g.tool_deadline({"timeout_seconds": 900}, "subagent_wait"), 915)
        self.assertEqual(g.tool_deadline({"timeout_seconds": 9999}, "subagent_wait"), 3615)
        self.assertEqual(g.tool_deadline({"timeout_seconds": 0}, "subagent_wait"), 615)
        self.assertEqual(g.tool_deadline({"timeout_seconds": -1}, "subagent_wait"), 305)
        self.assertEqual(g.tool_deadline({"timeout_seconds": float("inf")}, "subagent_wait"), 615)
        self.assertEqual(g.tool_deadline({"timeout_ms": 900_000}, "read"), 305)

    def test_abort_only_when_every_outstanding_tool_expired_and_only_once(self):
        g = RunGuards()
        g.tool_started("a", tool_name="bash")
        g.tool_started("b", tool_name="read")
        self.clock.advance(310)
        # b (305s floor) expired, a (315s) still alive → warn only, no abort.
        self.assertEqual(g.expired_tools(), ["b"])
        self.assertEqual(g.should_abort_for_tools(), (False, ["b"]))
        self.clock.advance(5)  # a expires too
        self.assertEqual(g.should_abort_for_tools(), (True, ["a", "b"]))
        self.assertEqual(g.should_abort_for_tools(), (False, []))  # never twice per run

    def test_rpc_linked_subagent_suppresses_false_codemode_timeout_until_it_returns(self):
        session = server.AsyncPiSession(None)
        g = session._guards
        session._observe_guards({'type': 'tool_execution_start', 'toolCallId': 'script', 'toolName': 'codemode'})
        session._observe_guards({'type': 'tool_execution_start', 'toolCallId': 'child', 'toolName': 'subagent_run',
                                'parentToolCallId': 'script'})
        for _ in range(40):
            self.clock.advance(15)
            session._observe_guards({'type': 'tool_execution_update', 'toolCallId': 'child'})
        self.assertEqual(g.expired_tools(), [])
        session._observe_guards({'type': 'tool_execution_end', 'toolCallId': 'child'})
        self.clock.advance(304)
        self.assertEqual(g.expired_tools(), [])
        self.clock.advance(1)
        self.assertEqual(g.should_abort_for_tools(), (True, ['script']))

    def test_expired_or_unlinked_child_does_not_hide_codemode_timeout(self):
        for parent in ('script', 'wrong'):
            with self.subTest(parent=parent):
                g = RunGuards()
                g.tool_started('script', tool_name='codemode')
                g.tool_started('child', tool_name='subagent_send', parent=parent)
                self.clock.advance(305)
                self.assertEqual(g.expired_tools(), [] if parent == 'script' else ['script'])
                self.clock.advance(325)
                self.assertEqual(g.should_abort_for_tools(), (True, ['script', 'child']))

    def test_partial_progress_keeps_a_long_tool_alive(self):
        g = RunGuards()
        g.tool_started("t", tool_name="bash")
        for _ in range(10):  # 10 × 200s partial results = 2000s of legitimate work
            self.clock.advance(200)
            self.assertEqual(g.expired_tools(), [], "deadline must be pushed out by partial results")
            g.tool_progress("t")
        self.assertEqual(g.should_abort_for_tools(), (False, []))
        self.clock.advance(314)
        self.assertEqual(g.expired_tools(), [])
        self.clock.advance(1)
        self.assertEqual(g.should_abort_for_tools(), (True, ["t"]), "expiry is fixed at 315s after the LAST update")
        g.tool_finished("t")
        self.assertEqual(g.tools, {})

    def test_silence_requires_no_running_tool_and_recovery_is_bounded(self):
        g = RunGuards()
        g.touch()
        self.assertFalse(g.is_silent())
        g.tool_started("x", tool_name="bash")
        self.clock.advance(10_000)
        self.assertFalse(g.is_silent())  # a tool is running: not silent
        g.tool_finished("x")
        self.assertFalse(g.is_silent())  # finishing counts as activity
        self.clock.advance(301)
        self.assertTrue(g.is_silent())
        self.assertTrue(g.can_recover_stall())
        self.assertFalse(g.can_recover_stall())  # in flight until the run settles
        for _ in range(2):
            g.stall_recovering = False
            self.assertTrue(g.can_recover_stall())
        g.stall_recovering = False
        self.assertFalse(g.can_recover_stall())  # 4th refused
        g.reset()
        self.assertEqual(g.stall_recoveries, 0)
        self.assertEqual(g.pending_recovery, None)

    def test_auto_continue_prompt_is_bounded(self):
        g = RunGuards()
        self.assertEqual(g.next_auto_continue("stall"), run_guards.CONTINUE_DEFAULT)
        self.assertEqual(g.next_auto_continue("truncated"), run_guards.CONTINUE_TRUNCATED)
        self.assertEqual(g.next_auto_continue("empty_reply"), run_guards.CONTINUE_DEFAULT)
        self.assertIsNone(g.next_auto_continue("stall"))  # 4th refused
        g.reset()
        self.assertIsNone(g.next_auto_continue("stall"))  # agent_start (reset) keeps the chain budget
        g.new_user_turn()
        self.assertIsNotNone(g.next_auto_continue("stall"))  # a real user prompt refreshes it


class _FakeSession(server.AsyncPiSession):
    """Real AsyncPiSession with the Pi subprocess replaced by a scripted event stream."""

    def __init__(self, events):
        super().__init__(self._on_send)
        self._script = events
        self.sent: list[dict] = []
        self.notices: list[str] = []

    async def _on_send(self, obj):
        if obj.get("type") == "system_notice":
            self.notices.append(str(obj.get("text")))

    def _pi_alive(self) -> bool:
        return True

    async def start(self, project, session_file="", start_empty=False, **kw):
        self.project, self.session_file, self.cwd = project, session_file, "."
        self.online = True
        self._reader_task = asyncio.create_task(self._read_stdout())
        self._stderr_task = asyncio.create_task(asyncio.sleep(3600))
        self._start_watchdog()
        return True, ""

    async def _read_stdout(self):
        for rec in self._script:
            if isinstance(rec, float):
                await asyncio.sleep(rec)
                continue
            await self.feed(rec)

    async def send_cmd(self, cmd, *, reply=None):
        self.sent.append(cmd)
        return "rid"

    async def feed(self, rec: dict) -> None:
        async with self._event_lock:
            self._observe_guards(rec)
            await self._handle_record(rec)

    def of_type(self, kind: str) -> list[dict]:
        return [c for c in self.sent if c.get("type") == kind]


class SessionGuardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(server.config_store, "get_lite_system_prompt", return_value=True))
        self.enterContext(patch.object(server.config_store, "get_subagents_enabled", return_value=False))
        self.enterContext(patch.object(server.memory_store, "memory_context_block", return_value=""))
        self.enterContext(patch.object(server.AsyncPiSession, "refresh_model_defaults", new=AsyncMock()))
        # Make the watchdog loop fast and deterministic.
        self.enterContext(patch.object(server, "WATCH_INTERVAL_S", 0.01))

    async def test_guided_drafts_are_not_streamed_or_recovered_as_success(self):
        session = _FakeSession([])
        session.online = True
        emitted = []

        async def receive(packet):
            emitted.append(packet)

        session.rebind_send(receive)
        delta = {'type': 'message_update', 'assistantMessageEvent': {'type': 'text_delta', 'delta': 'unreviewed'}}
        await session.feed({'type': 'agent_start'})
        await session.feed({'type': 'entry_appended', 'entry': {
            'customType': 'pix-advisor', 'data': {'guided': {'status': 'paused'}}}})
        await session.feed(delta)
        self.assertIsNone(session.partial_snapshot())
        await session.feed({'type': 'agent_settled'})
        self.assertNotIn('unreviewed', str(emitted))
        self.assertEqual(session.last_completion.status, 'error')
        self.assertFalse(session.of_type('prompt'))
        await session.feed({'type': 'agent_start'})
        await session.feed(delta)
        self.assertIn('unreviewed', str(emitted), 'ordinary streaming resumes next run')
        await session.stop()

    async def test_guided_timeout_does_not_poison_reused_session_or_next_review(self):
        session = _FakeSession([])
        session.online = True
        packets = []

        async def receive(packet):
            packets.append(packet['event'])

        def snapshot(task, status, kind='guided_final'):
            return {'type': 'entry_appended', 'entry': {'customType': 'pix-advisor', 'data': {
                'kind': kind, 'guided': {'taskId': task, 'status': status}}}}

        async def finish(reply):
            await session.feed({'type': 'message_end', 'message': {
                'role': 'assistant', 'stopReason': 'stop', 'content': reply}})
            await session.feed({'type': 'agent_settled'})
            return packets[-1]

        session.rebind_send(receive)
        await session.feed({'type': 'agent_start'})
        late = snapshot('timed-out', 'paused', 'guided_timeout')
        await session.feed(late)
        result = await finish('顾问审阅超时')
        self.assertEqual(result['outcome'], 'error')
        self.assertIn('超时', result['finalError'])
        self.assertFalse(session.of_type('prompt'))
        await session.feed(late)  # after settlement
        await session.feed({'type': 'agent_start'})
        await session.feed(late)  # delayed while the next task is active
        await session.feed({'type': 'message_update', 'assistantMessageEvent': {
            'type': 'text_delta', 'delta': 'normal stream'}})
        self.assertIn('normal stream', str(session.partial_snapshot()))
        self.assertEqual((await finish('next answer'))['outcome'], 'success')
        for status in ('verify', 'unverified', 'paused', 'approved', 'handoff', 'independent'):
            await session.feed({'type': 'agent_start'})
            await session.feed(snapshot(status, status))
            result = await finish('reply')
            self.assertNotIn('finalError', result)
            self.assertEqual(session.last_completion.reply, 'reply')
            self.assertEqual(result['outcome'], 'success' if status in ('approved', 'independent') else 'unknown')
        self.assertNotIn('智能指挥未通过验收', str(packets))
        await session.stop()

    async def test_hung_tool_warns_then_aborts_once_without_resend(self):
        with patch.object(run_guards, "TOOL_TIMEOUT_FLOOR_S", 0.05), \
             patch.object(run_guards, "BASH_DEFAULT_TIMEOUT_S", 0.0), \
             patch.object(run_guards, "TOOL_TIMEOUT_GRACE_S", 0.05):
            s = _FakeSession([
                {"type": "agent_start"},
                {"type": "tool_execution_start", "toolCallId": "t1", "toolName": "bash", "args": {"command": "sleep 999"}},
            ])
            await s.start("p")
            await asyncio.sleep(0.5)
            self.assertEqual(len(s.of_type("abort")), 1, "exactly one abort for a hung tool")
            self.assertFalse(s.of_type("prompt"), "must NOT auto-resend on tool timeout")
            self.assertTrue(any("工具长时间无响应" in n for n in s.notices))
            await s.stop()

    async def test_tool_progress_keeps_long_tool_alive(self):
        with patch.object(run_guards, "TOOL_TIMEOUT_FLOOR_S", 0.05), \
             patch.object(run_guards, "BASH_DEFAULT_TIMEOUT_S", 0.0), \
             patch.object(run_guards, "TOOL_TIMEOUT_GRACE_S", 0.05):
            s = _FakeSession([
                {"type": "agent_start"},
                {"type": "tool_execution_start", "toolCallId": "t1", "toolName": "bash"},
                0.03, {"type": "tool_execution_update", "toolCallId": "t1", "partialResult": {"content": [{"type": "text", "text": "50%"}]}},
                0.03, {"type": "tool_execution_update", "toolCallId": "t1", "partialResult": {"content": [{"type": "text", "text": "90%"}]}},
                0.03, {"type": "tool_execution_end", "toolCallId": "t1", "result": {"content": [{"type": "text", "text": "done"}]}},
            ])
            await s.start("p")
            await asyncio.sleep(0.3)
            self.assertFalse(s.of_type("abort"))
            await s.stop()

    async def test_silence_watchdog_aborts_then_auto_continues_once(self):
        with patch.object(run_guards, "STREAM_SILENCE_TIMEOUT_S", 0.05), \
             patch.object(server, "STREAM_SILENCE_TIMEOUT_S", 0.05):
            s = _FakeSession([{"type": "agent_start"}])
            await s.start("p")
            await asyncio.sleep(0.2)
            self.assertEqual(len(s.of_type("abort")), 1, "silence → one abort, then wait for Pi to settle")
            # Pi honours the abort → agent_settled → auto-continue fires exactly once.
            await s.feed({"type": "agent_settled"})
            await asyncio.sleep(0.05)
            prompts = s.of_type("prompt")
            self.assertEqual(len(prompts), 1)
            self.assertEqual(prompts[0]["message"], run_guards.CONTINUE_DEFAULT)
            self.assertNotIn("streamingBehavior", prompts[0])
            self.assertEqual(s._guards.auto_continues, 1)
            await s.stop()

    async def test_gives_up_when_pi_ignores_the_abort(self):
        """Per run: one abort, then wait for Pi. If Pi never settles, no more aborts."""
        with patch.object(run_guards, "STREAM_SILENCE_TIMEOUT_S", 0.05),              patch.object(server, "STREAM_SILENCE_TIMEOUT_S", 0.05):
            s = _FakeSession([{"type": "agent_start"}])
            await s.start("p")
            await asyncio.sleep(0.5)  # several silent periods, Pi never honours the abort
            self.assertEqual(len(s.of_type("abort")), 1)
            self.assertEqual(s._guards.stall_recoveries, 1)
            self.assertFalse(s.of_type("prompt"))
            await s.stop()

    async def test_auto_continue_limit_is_per_run(self):
        """Each recovery is a NEW run (counters reset on agent_start, as in Pix); a continued
        turn that goes silent again is recovered again, and the continue prompt itself is
        bounded by MAX_AUTO_CONTINUES per run."""
        with patch.object(run_guards, "STREAM_SILENCE_TIMEOUT_S", 0.05),              patch.object(server, "STREAM_SILENCE_TIMEOUT_S", 0.05):
            s = _FakeSession([])
            await s.start("p")
            await s.feed({"type": "agent_start"})
            # A run that settles empty three times in a row must be continued at most 3x.
            for _ in range(5):
                await s.feed({"type": "message_end", "message": {"role": "assistant", "stopReason": "stop", "content": [{"type": "thinking", "thinking": "let me think..."}]}})
                await s.feed({"type": "agent_settled"})
                await s.feed({"type": "agent_start"})  # Pi starts the continued turn
            await asyncio.sleep(0.05)
            self.assertEqual(len(s.of_type("prompt")), run_guards.MAX_AUTO_CONTINUES)
            self.assertTrue(any("思考流中断" in n for n in s.notices))
            await s.stop()

    async def test_user_abort_is_never_auto_continued(self):
        s = _FakeSession([])
        await s.start("p")
        await s.feed({"type": "agent_start"})
        await s.feed({"type": "message_end", "message": {"role": "assistant", "stopReason": "aborted", "content": []}})
        await s.feed({"type": "agent_settled"})
        await asyncio.sleep(0.05)
        self.assertFalse(s.of_type("prompt"))
        self.assertEqual(s.last_completion.status, "aborted")
        await s.stop()

    async def test_successful_turn_is_never_touched(self):
        s = _FakeSession([])
        await s.start("p")
        await s.feed({"type": "agent_start"})
        await s.feed({"type": "message_end", "message": {"role": "assistant", "stopReason": "stop", "content": [{"type": "text", "text": "done"}]}})
        await s.feed({"type": "agent_settled"})
        await asyncio.sleep(0.05)
        self.assertFalse(s.of_type("prompt"))
        self.assertFalse(s.of_type("abort"))
        self.assertEqual(s.last_completion.status, "success")
        await s.stop()


if __name__ == "__main__":
    unittest.main()
