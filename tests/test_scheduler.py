"""Scheduled-task trigger loop (A7) and API (A8)."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import config_store  # noqa: E402
import scheduled_tasks_store as store  # noqa: E402
import scheduler_runtime  # noqa: E402
from scheduler_runtime import SchedulerRuntime  # noqa: E402
from scheduler_routes import register_scheduler_routes  # noqa: E402


class _Hub:
    """Stands in for the headless ConversationHub; records select()/dispatch calls."""
    instances: list = []

    def __init__(self, send, factory, *, compaction_busy=None):
        self.send, self.factory = send, factory
        self.compaction_busy = compaction_busy
        self.sessions, self.current, self.queues, self.visible = [], None, {}, False
        self.closed = False
        _Hub.instances.append(self)

    async def select(self, project, file, empty, *, view=None, allow_adopt=True):
        self.allow_adopt = allow_adopt
        s = self.factory(None)
        s.project, s.session_file, s.running, s.online = project, file or "/tmp/sched.jsonl", False, True
        s._model = {"provider": "p", "id": "m"}
        s._rpc_reply = AsyncMock(return_value={})
        s.send_cmd = AsyncMock(return_value="rid")
        self.sessions.append(s); self.current = s
        return s

    async def _send_entry(self, s, entry, **kw):
        self.dispatched = entry
        return True

    async def close(self):
        self.closed = True


class SchedulerRuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.base = Path(self.tmp)
        self.enterContext(patch.multiple(config_store, PIX_DIR=self.base / "pix", PIX_CONFIG_FILE=self.base / "pix" / "config.json",
                                         PI_AGENT_DIR=self.base / "agent"))
        (self.base / "pix").mkdir()
        store.SCHEDULED_TASKS_FILE = self.base / "pix" / "scheduled_tasks.json"
        self.enterContext(patch.object(store, "SCHEDULED_TASKS_FILE", store.SCHEDULED_TASKS_FILE))
        _Hub.instances.clear()
        self.notices = []

        class Host:
            active_hubs = set()
            scheduler = None
            def notify(h, msg, color="#c9a227", sf=""):
                self.notices.append(msg)
        self.host = Host()
        import conversation_hub
        self.enterContext(patch.object(conversation_hub, "ConversationHub", _Hub))
        self.rt = SchedulerRuntime(self.host)

    async def test_due_task_fires_on_a_headless_hub_without_touching_the_view(self):
        def compaction_busy(_):
            return False
        self.rt.compaction_busy = compaction_busy
        # A fresh checkout has no user settings or provider catalog to snapshot.
        settings = {"defaultProvider": "fixture", "defaultModel": "writer", "defaultThinkingLevel": "high"}
        with patch.object(config_store, "read_settings", return_value=settings), \
             patch.object(store, "get_model_supported_reasoning_levels", return_value=(["high"], "high")):
            t = store.create_task("Daily report", "Summarize yesterday", repeat_mode="daily", time_str="23:59")
        store.update_task(t["id"], next_run_at=time.time() - 1)
        fired = await self.rt.tick()
        self.assertEqual(fired, t["id"])
        hub = _Hub.instances[-1]
        self.assertFalse(hub.visible, "scheduler hub is invisible")
        self.assertEqual(hub.dispatched["text"], "Summarize yesterday")
        # The scheduler must never adopt/resteal a live session owned by a user's UI hub.
        self.assertIs(hub.allow_adopt, False)
        s = hub.sessions[-1]
        self.assertIs(hub.compaction_busy, compaction_busy)
        self.assertIs(s._compaction_busy, compaction_busy)
        self.assertEqual(self.host.active_hubs, {hub})
        # create_task snapshots the current model at creation time (Pix behaviour) → applied per run.
        s._rpc_reply.assert_awaited_with({"type": "set_model", "provider": "fixture", "modelId": "writer"})
        # The task captures the current reasoning level at creation (Pix behaviour) and reapplies it.
        self.assertEqual(s.send_cmd.await_args.args[0]["type"], "set_thinking_level")
        self.assertEqual(s.send_cmd.await_args.args[0]["level"], store.get_task(t["id"])["reasoning_effort"])
        after = store.get_task(t["id"])
        self.assertTrue(after["last_run_at"])
        self.assertGreater(after["next_run_at"], time.time(), "next occurrence re-armed")
        # completion hook records the run and clears the active slot
        s.last_completion = type("R", (), {"status": "success", "reply": "Report done"})()
        await self.rt.on_session_settled(s)
        self.assertEqual(self.rt.active, {})
        self.assertEqual(store.get_task(t["id"])["runs"][0]["status"], "completed")
        self.assertTrue(store.get_task(t["id"])["has_unread_run"])
        self.assertTrue(any("正在运行定时任务" in n for n in self.notices))

    async def test_not_yet_due_paused_and_run_now_priority(self):
        future = store.create_task("Later", "p", repeat_mode="daily", time_str="23:59")
        self.assertEqual(await self.rt.tick(), None)
        store.update_task(future["id"], status="PAUSED", next_run_at=time.time() - 1)
        self.assertEqual(await self.rt.tick(), None, "PAUSED never fires")
        runnow = store.create_task("Now", "p2", repeat_mode="daily", time_str="23:59")
        store.request_run_now(runnow["id"])
        self.assertEqual(await self.rt.tick(), runnow["id"], "pending_run_now wins")

    async def test_dedicated_chat_reuses_session_and_titles_it(self):
        t = store.create_task("Standup", "Notes?", runs_in="dedicated_chat", repeat_mode="interval", interval_minutes=30)
        store.update_task(t["id"], next_run_at=time.time() - 1)
        await self.rt.tick()
        hub = _Hub.instances[-1]
        s = hub.sessions[-1]
        self.assertEqual(hub.select_args if hasattr(hub, "select_args") else None, None)
        self.assertEqual(store.get_task(t["id"])["target_session_file"], s.session_file)
        # The next run resumes the same file but uses the model edited after the first run.
        s.last_completion = type("R", (), {"status": "success", "reply": "ok"})()
        await self.rt.on_session_settled(s)
        store.update_task(t["id"], model="new-provider/org/new-model", next_run_at=time.time() - 1)
        await self.rt.tick()
        self.assertEqual(len(hub.sessions), 2)
        self.assertEqual(hub.sessions[-1].session_file, s.session_file)
        hub.sessions[-1]._rpc_reply.assert_awaited_with({
            "type": "set_model", "provider": "new-provider", "modelId": "org/new-model",
        })

    async def test_loop_restarts_and_stop_is_idempotent(self):
        self.rt.start()
        await asyncio.sleep(0)
        self.assertIsNotNone(self.rt.task)
        await self.rt.stop()
        self.assertTrue(self.rt.task.done() or self.rt.task.cancelled())
        await self.rt.stop()  # no-op


class SchedulerRoutesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.base = Path(self.tmp)
        self.enterContext(patch.multiple(config_store, PIX_DIR=self.base / "pix", PIX_CONFIG_FILE=self.base / "pix" / "config.json",
                                         PI_AGENT_DIR=self.base / "agent"))
        (self.base / "pix").mkdir()
        self.enterContext(patch.object(store, "SCHEDULED_TASKS_FILE", self.base / "pix" / "scheduled_tasks.json"))
        self.run_now_calls = []

        class Rt:
            async def run_now(s, tid):
                self.run_now_calls.append(tid); return True
        self.app = web.Application()
        register_scheduler_routes(self.app, Rt())
        self.client = await self.enterAsyncContext(TestClient(TestServer(self.app)))

    async def test_full_crud_run_toggle_history(self):
        r = await self.client.post("/api/scheduled", json={"name": "T1", "prompt": "do it", "repeat_mode": "weekdays",
                                                           "time_str": "09:00", "notification_policy": "all_runs"})
        self.assertEqual(r.status, 200, await r.text())
        t = (await r.json())["task"]
        self.assertEqual((t["repeat_mode"], t["status"], t["notification_policy"]), ("weekdays", "ACTIVE", "all_runs"))
        self.assertTrue(t["schedule_summary"])
        tid = t["id"]
        r = await self.client.put(f"/api/scheduled/{tid}", json={"prompt": "do it again", "status": "PAUSED"})
        self.assertEqual((await r.json())["task"]["prompt"], "do it again")
        r = await self.client.post(f"/api/scheduled/{tid}/run")
        self.assertEqual(self.run_now_calls, [tid])
        r = await self.client.post(f"/api/scheduled/{tid}/toggle")
        self.assertEqual((await r.json())["task"]["status"], "ACTIVE")
        r = await self.client.get(f"/api/scheduled/{tid}/history")
        self.assertEqual((await r.json())["runs"], [])
        r = await self.client.get("/api/scheduled")
        self.assertEqual([x["id"] for x in (await r.json())["tasks"]], [tid])
        r = await self.client.delete(f"/api/scheduled/{tid}")
        self.assertEqual(r.status, 200)
        self.assertEqual(store.get_task(tid), None)
        r = await self.client.delete(f"/api/scheduled/{tid}")
        self.assertEqual(r.status, 404)

    async def test_edit_model_preserves_custom_recurrence_and_next_run(self):
        t = store.create_task("Report", "Collect notes", model="old/shared",
                              rrule="FREQ=DAILY;INTERVAL=2;BYHOUR=9;BYMINUTE=0")
        due = time.time() - 60
        store.update_task(t["id"], next_run_at=due)
        r = await self.client.put(f"/api/scheduled/{t['id']}", json={"model": "new/shared"})
        self.assertEqual(r.status, 200, await r.text())
        updated = (await r.json())["task"]
        self.assertEqual(updated["model"], "new/shared")
        self.assertEqual(updated["rrule"], t["rrule"])
        self.assertEqual(updated["next_run_at"], due)
        tasks = (await (await self.client.get("/api/scheduled")).json())["tasks"]
        self.assertEqual(tasks[0]["model"], "new/shared")

    async def test_validation_rejects_bad_input(self):
        for body in ({"name": "", "prompt": ""}, {"name": "x", "prompt": "p", "repeat_mode": "sometimes"},
                     {"name": "x", "prompt": "p", "runs_in": "nowhere"}, "notdict"):
            r = await self.client.post("/api/scheduled", json=body)
            self.assertEqual(r.status, 400, body)
        r = await self.client.put("/api/scheduled/nope", json={"prompt": "p"})
        self.assertEqual(r.status, 404)


class _RecordingUiHub:
    """A real UI hub stand-in: records every packet the scheduler pushes at it."""

    def __init__(self, view=7):
        self.view = view
        self.packets: list[dict] = []

    async def send_scoped(self, packet):
        self.packets.append({**packet, "view": self.view})


class SchedulerBroadcastIsolationTests(unittest.IsolatedAsyncioTestCase):
    """Regression: the scheduled chat's stream must never be injected into the user's open chat.

    Two symptoms were reported when a scheduled task finished while another chat was running:
      * the scheduled summary text appeared inside the user's chat, and
      * the composer draft jumped into the scheduled chat.
    Root cause: `_broadcast` forwarded *every* headless-hub packet with the UI hub's own `view`
    tag, so the frontend view filter could not drop it: `pi_event` rendered the scheduled answer
    inline and `connected` switched the active sessionFile (which re-keys the drafts).
    """

    async def asyncSetUp(self):
        self.host = type("Host", (), {"active_hubs": set(), "notify": lambda *a, **k: None})()
        self.rt = SchedulerRuntime(self.host)
        self.rt.hub = object()          # marks "the scheduler's own headless hub"
        self.ui = _RecordingUiHub()
        self.host.active_hubs = {self.rt.hub, self.ui}

    async def test_session_scoped_packets_never_reach_the_ui_hub(self):
        for packet in (
            {"type": "pi_event", "event": {"type": "message_end", "message": {"role": "assistant"}}},
            {"type": "connected", "ok": True, "sessionFile": "C:/sessions/scheduled.jsonl"},
            {"type": "queue", "items": [{"text": "scheduled queue"}]},
            {"type": "boost_state", "supported": True, "enabled": True},
            {"type": "rpc_offline", "text": "scheduled chat offline"},
            {"type": "prompt_sent", "client_id": "x"},
            {"type": "hello"},
        ):
            await self.rt._broadcast(packet)
        self.assertEqual(self.ui.packets, [], "session-scoped packets leaked into the user's chat")

    async def test_only_global_notifications_are_forwarded(self):
        await self.rt._broadcast({"type": "catalog_changed", "runningFiles": ["/tmp/scheduled.jsonl"]})
        await self.rt._broadcast({"type": "task_finished", "id": "r1", "background": True})
        kinds = [p["type"] for p in self.ui.packets]
        self.assertEqual(kinds, ["catalog_changed", "task_finished"])
        # A refresh ping must not carry the scheduler's own runningFiles: the frontend would then
        # clear the run rings of the conversations the user is actually watching.
        self.assertNotIn("runningFiles", self.ui.packets[0])


if __name__ == "__main__":
    unittest.main()
