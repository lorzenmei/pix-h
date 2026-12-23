"""P0/P1 SuperAgent board extras: attention queue, health, pause, outbox, role/prompt settings."""
from __future__ import annotations

import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import config_store  # noqa: E402
import worker_routes  # noqa: E402
from superagent_core import WorkerSpec  # noqa: E402
from superagent_runtime import SuperAgentRuntime  # noqa: E402


class _Client:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.calls: list[str] = []

    def is_running(self) -> bool:
        return True

    def prompt(self, text, on_done=None, streaming_behavior=None, timeout_ms=0):
        self.calls.append(text)
        if on_done is not None:
            on_done(self.ok, None, None if self.ok else "fixture delivery failed")
        return "rid" if self.ok else None


class _Rt(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.ctrl = self.root / "superagent"
        self.ctrl.mkdir()
        self.stack.enter_context(patch.dict(os.environ, {"PIX_SUPERAGENT_DIR": str(self.ctrl)}))
        self.stack.enter_context(patch.multiple(
            config_store, PIX_DIR=self.root / "pix", PIX_CONFIG_FILE=self.root / "pix" / "config.json",
            PI_AGENT_DIR=self.root / "agent", SESSIONS_DIR=self.root / "agent" / "sessions",
            SETTINGS_FILE=self.root / "agent" / "settings.json", _PIX_CFG_CACHE=None,
        ))
        self.rt = SuperAgentRuntime()


class BoardExtrasTests(_Rt):
    def test_attention_queue_and_summary_use_one_reason(self):
        answer = WorkerSpec(worker_id="a", name="answer", task="q", status="awaiting_answer",
                            attention_question="Which API?")
        review = WorkerSpec(worker_id="r", name="review", task="r", status="done", needs_review=True,
                            report={"state": "ready", "summary": "done"})
        failed = WorkerSpec(worker_id="f", name="failed", task="f", status="failed", error="boom")
        self.rt._workers = {"a": answer, "r": review, "f": failed}
        snapshot = self.rt.board_snapshot()
        self.assertEqual([row["humanReason"] for row in snapshot["attention"]], ["answer", "review", "failed"])
        self.assertEqual(snapshot["summary"]["needsHuman"], 3)
        for row in snapshot["workers"]:
            self.assertTrue(row["needsHuman"])
            self.assertTrue(row["reportState"])

    def test_health_only_reports_three_consecutive_failures(self):
        for _ in range(2):
            self.rt.record_health("delivery", False, "offline")
        self.assertEqual(self.rt.health_problems(), [])
        self.rt.record_health("delivery", False, "offline")
        problems = self.rt.health_problems()
        self.assertEqual(len(problems), 1)
        self.assertEqual(problems[0]["kind"], "delivery")
        self.assertEqual(problems[0]["failures"], 3)
        self.rt.record_health("delivery", True)
        self.assertEqual(self.rt.health_problems(), [])

    async def test_pause_holds_outbox_until_resume(self):
        run = WorkerSpec(worker_id="w", name="worker", task="task", status="running")
        self.rt._workers = {"w": run}
        client = _Client()
        self.rt._clients = {"w": client}
        self.rt.set_paused(True)
        self.assertTrue(self.rt.paused)
        self.assertTrue(self.rt.deliver_to_worker(run, "hello"))
        self.assertEqual(client.calls, [])
        self.assertEqual(list(self.rt._outbox.values())[0]["status"], "pending")
        self.rt.set_paused(False)
        self.assertEqual(client.calls, ["hello"])
        self.assertEqual(run.last_delivery_status, "accepted")
        self.assertEqual(list(self.rt._outbox.values())[0]["status"], "sent")

    async def test_outbox_retries_a_failed_input(self):
        run = WorkerSpec(worker_id="w", name="worker", task="task", status="running")
        self.rt._workers = {"w": run}
        client = _Client(ok=False)
        self.rt._clients = {"w": client}
        self.assertTrue(self.rt.deliver_to_worker(run, "retry me"))
        item = list(self.rt._outbox.values())[0]
        self.assertEqual(item["status"], "pending")
        client.ok = True
        item["nextAt"] = 0
        self.rt._flush_outbox()
        self.assertEqual(client.calls, ["retry me", "retry me"])
        self.assertEqual(item["status"], "sent")

    def test_human_priority_sorts_first(self):
        normal = WorkerSpec(worker_id="n", name="normal", task="n", status="queued", plan={"taskKey": "n", "stage": 1})
        human = WorkerSpec(worker_id="h", name="human", task="h", status="queued",
                           plan={"taskKey": "h", "stage": 1, "humanPriority": True})
        self.rt._workers = {"n": normal, "h": human}
        self.assertEqual([w.worker_id for w in self.rt._runnable_order()][0], "h")

    async def test_human_work_can_use_one_extra_slot(self):
        running = WorkerSpec(worker_id="run", name="run", task="run", status="running",
                             plan={"writePaths": ["b.py"]})
        human = WorkerSpec(worker_id="h", name="human", task="h", status="queued",
                           plan={"taskKey": "h", "stage": 1, "humanPriority": True, "writePaths": ["a.py"]})
        normal = WorkerSpec(worker_id="n", name="normal", task="n", status="queued",
                            plan={"taskKey": "n", "stage": 1, "writePaths": ["c.py"]})
        self.rt._workers = {"run": running, "h": human, "n": normal}
        self.rt._worker_limit = 1
        started = []

        def start(run):
            started.append(run.worker_id)
            run.status = "running"

        with patch.object(self.rt, "_start_reserved_worker", side_effect=start):
            self.rt._dispatch_queued()
        self.assertEqual(started, ["h"])
        self.assertEqual(normal.status, "queued")

    def test_structured_report_on_settle(self):
        run = WorkerSpec(worker_id="w", name="worker", task="task", status="done", result_text="done")
        self.rt._workers = {"w": run}
        self.rt._finalize_worker_terminal(run)
        self.assertEqual(run.report.get("state"), "ready")
        self.assertTrue(run.needs_review)
        self.assertTrue(self.rt.board_worker_rows()[0]["needsHuman"])


class SettingsAndRoutesTests(_Rt):
    def test_role_models_and_prompt_history_round_trip(self):
        config_store.set_superagent_paused(True)
        self.assertTrue(config_store.get_superagent_paused())
        config_store.set_superagent_paused(False)
        models = config_store.set_superagent_role_models({
            "router": {"provider": "p", "id": "r", "fallback": [{"provider": "p", "id": "r2"}]},
            "worker": {"provider": "p", "id": "w"},
            "unknown": {"provider": "p", "id": "x"},
        })
        self.assertEqual(models["router"]["fallback"][0]["id"], "r2")
        self.assertNotIn("unknown", models)
        config_store.set_superagent_prompt("router", "first")
        config_store.set_superagent_prompt("router", "second")
        store = config_store.get_superagent_prompts()
        self.assertEqual(store["router"]["text"], "second")
        self.assertEqual(store["router"]["history"][-1]["text"], "first")
        config_store.reset_superagent_prompt("router")
        self.assertEqual(config_store.get_superagent_prompt("router"), "")

    def test_router_role_models_include_fallback(self):
        options = [{"provider": "p", "id": "r", "apiKey": "k"},
                   {"provider": "p", "id": "r2", "apiKey": "k"},
                   {"provider": "p", "id": "m", "apiKey": "k"}]
        with patch.object(worker_routes, "list_dsh_adaptation_models", return_value=options), \
                patch.object(config_store, "get_default_model", return_value=None):
            config_store.set_superagent_role_models({
                "router": {"provider": "p", "id": "r", "fallback": [{"provider": "p", "id": "r2"}]},
            })
            models = worker_routes._select_models()
        self.assertEqual([m["id"] for m in models], ["r", "r2"])

    def test_router_sends_constitution_and_override_outside_user_message(self):
        config_store.set_superagent_prompt("router", "CUSTOM-ROUTER-RULE")
        goal = "Review README headings"
        cases = {
            "openai-responses": {"output_text": "[]"},
            "openai-completions": {"choices": [{"message": {"content": "[]"}}]},
            "anthropic-messages": {"content": [{"type": "text", "text": "[]"}]},
        }
        for api, response in cases.items():
            with self.subTest(api=api), patch.object(
                worker_routes.model_capabilities, "_request_bytes", return_value=json.dumps(response).encode()
            ) as send:
                result = worker_routes._router_request({
                    "provider": "p", "id": "m", "baseUrl": "https://example.invalid/v1", "apiKey": "k", "api": api,
                }, goal, "C:/p")
                self.assertEqual(result, "[]")
                body = json.loads(send.call_args.args[0].data)
                if api == "openai-responses":
                    system, messages = body["instructions"], body["input"]
                elif api == "anthropic-messages":
                    system, messages = body["system"], body["messages"]
                else:
                    first, *messages = body["messages"]
                    self.assertEqual(first["role"], "system")
                    system = first["content"]
                self.assertIn("sjhp-peace", system)
                self.assertIn("CUSTOM-ROUTER-RULE", system)
                self.assertIn("只做计划的 Router", system)
                self.assertEqual([m["role"] for m in messages], ["user"])
                self.assertEqual([part["text"] for part in messages[0]["content"]], [goal])

    async def test_settings_never_expose_credentials(self):
        app = web.Application()
        worker_routes.register_workers(app)
        with patch.object(worker_routes, "list_dsh_adaptation_models", return_value=[
            {"provider": "p", "id": "m", "apiKey": "SECRET", "baseUrl": "https://example.invalid"},
        ]):
            async with TestClient(TestServer(app)) as client:
                data = await (await client.get("/api/superagent/settings")).json()
        self.assertEqual(data["availableModels"], [{"provider": "p", "id": "m", "name": "m"}])
        self.assertNotIn("SECRET", str(data))

    async def test_pause_and_settings_routes(self):
        app = web.Application()
        worker_routes.register_workers(app)
        async with TestClient(TestServer(app)) as client:
            response = await client.get("/api/superagent/settings")
            self.assertEqual(response.status, 200)
            settings = await response.json()
            self.assertFalse(settings["paused"])
            response = await client.post("/api/superagent/pause", json={"paused": True})
            self.assertEqual(response.status, 200)
            self.assertTrue((await response.json())["paused"])
            board = await (await client.get("/api/superagent")).json()
            self.assertTrue(board["paused"])
            response = await client.post("/api/superagent/settings", json={
                "paused": False,
                "roleModels": {"worker": {"provider": "p", "id": "w"}},
                "prompts": {"worker": "PROMPT"},
            })
            self.assertEqual(response.status, 200)
            saved = await response.json()
            self.assertFalse(saved["paused"])
            self.assertEqual(saved["roleModels"]["worker"]["id"], "w")
            self.assertEqual(saved["prompts"]["worker"]["text"], "PROMPT")


if __name__ == "__main__":
    unittest.main()
