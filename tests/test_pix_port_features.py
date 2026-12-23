"""Tests for ported Pix features: queue actions, thinking-level fallback, constitution gate, subagent sync, and /api/media."""
from __future__ import annotations

import asyncio
import base64
from contextlib import ExitStack
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
import zlib

from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import config_store  # noqa: E402
from conversation_hub import ConversationHub  # noqa: E402
import pi_backend  # noqa: E402
import pix_web_server as server  # noqa: E402
import sessions_store  # noqa: E402
import thinking_catalog  # noqa: E402


def _make_png() -> bytes:
    def chunk(kind: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(payload, zlib.crc32(kind)) & 0xFFFFFFFF
        return struct.pack("!I4s", len(payload), kind) + payload + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
    idat = zlib.compress(b"\x00\x10\xa3\x7f\xff")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


class PixPortFeaturesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.pix_dir = self.base / "pix"
        self.agent_dir = self.base / "agent"
        self.pix_dir.mkdir(parents=True, exist_ok=True)
        self.agent_dir.mkdir(parents=True, exist_ok=True)
        self.enterContext(
            patch.multiple(
                config_store,
                PIX_DIR=self.pix_dir,
                PIX_CONFIG_FILE=self.pix_dir / "config.json",
                PI_AGENT_DIR=self.agent_dir,
                SETTINGS_FILE=self.agent_dir / "settings.json",
                AUTH_FILE=self.agent_dir / "auth.json",
                MODELS_FILE=self.agent_dir / "models.json",
                SESSIONS_DIR=self.agent_dir / "sessions",
            )
        )

    async def test_rich_queue_edit_recall_steer_and_reselect_thinking_levels(self):
        packets = []

        async def send(pkt):
            packets.append(pkt)

        class FakeSession:
            def __init__(self, _fn):
                self.send_cmd = AsyncMock(return_value="rid")
                self.stop = AsyncMock()
                self.running = False
                self._model = {"provider": "openai", "id": "gpt-5.2", "reasoning": True}
                self.project = "p"
                self.session_file = "chat-a"

            async def start(self, proj, file, start_empty):
                self.project, self.session_file = proj, file
                return True, ""

        hub = ConversationHub(send, FakeSession)
        s = await hub.select("p", "chat-a", False)
        s.running = True

        await hub.queue("first task", attachments=[{"path": "a.txt", "name": "a.txt"}])
        await hub.queue("second task")
        self.assertEqual(len(hub.queues[s]), 2)

        # Edit while agent_settled arrives -> deferred until editing ends
        await hub.set_queue_editing(True)
        await hub.edit_queue(0, "first edited")
        s.running = False
        await hub.event(s, {"type": "pi_event", "event": {"type": "agent_settled"}})
        self.assertEqual(len(hub.queues[s]), 2)

        await hub.set_queue_editing(False)
        # Queued dispatch runs as a background task (never blocks the edit dialog close); let it run.
        for _ in range(20):
            if [p for p in packets if p.get("type") == "queue" and p.get("started")]: break
            await asyncio.sleep(0.01)
        self.assertEqual(len(hub.queues[s]), 1)
        started_pkt = [p for p in packets if p.get("type") == "queue" and p.get("started")][-1]
        self.assertEqual(started_pkt["started"], "first edited")

        # Recall remaining item
        await hub.recall_queue(0)
        recalled_pkt = [p for p in packets if p.get("type") == "queue" and "recalled" in p][-1]
        self.assertEqual(recalled_pkt["recalled"]["text"], "second task")
        self.assertEqual(len(hub.queues[s]), 0)

        # Switching away & back to existing live session requests get_available_thinking_levels
        s.running = True
        await hub.select("p", "chat-b", False)
        s.send_cmd.reset_mock()
        await hub.select("p", "chat-a", False)
        sent_types = [call.args[0]["type"] for call in s.send_cmd.await_args_list]
        self.assertIn("get_available_thinking_levels", sent_types)
        await hub.close()

    def test_thinking_fallback_constitution_toggle_and_thread_reference_cleanup(self):
        # Thinking level fallback for reasoning and non-reasoning models
        self.assertIn("medium", server._fallback_thinking_levels({"provider": "openai", "id": "gpt-5.2", "reasoning": True}))
        self.assertEqual(server._fallback_thinking_levels({"provider": "openai", "id": "gpt-4o", "reasoning": False}), ["off"])

        # Family inference in thinking_catalog
        tmap = thinking_catalog.infer_family_thinking_map("claude-sonnet-4-6")
        self.assertIn("high", tmap)

        # Constitution toggle gates get_constitution
        self.assertIn("Pix 宪法", pi_backend.get_constitution())
        config_store.set_constitution_enabled(False)
        self.assertEqual(pi_backend.get_constitution(), "")

        # Nested Referenced Thread & attachments stripped in build_thread_reference_context
        sess = self.agent_dir / "sessions" / "--p--" / "demo.jsonl"
        sess.parent.mkdir(parents=True, exist_ok=True)
        nested = "Main question\n\n附件文件:\n- `x.txt`\n\n---\n### Referenced Thread (`pix://thread/old`)\n- old"
        sess.write_text(
            json.dumps({"type": "session", "id": "demo", "cwd": str(self.base)}) + "\n"
            + json.dumps({"type": "message", "message": {"role": "user", "content": nested}}) + "\n",
            encoding="utf-8",
        )
        ctx = sessions_store.build_thread_reference_context("demo")
        self.assertIn("Main question", ctx)
        self.assertNotIn("pix://thread/old", ctx)

    async def test_api_media_and_constitution_setting_routes(self):
        img = self.base / "shot.png"
        img.write_bytes(_make_png())
        secret = self.base / "secret.py"
        secret.write_text("KEY='x'", encoding="utf-8")

        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, PIX_TEST_MODE="1", PIX_ALLOW_REAL_ENV="0"))
            app = server.create_web_app(plugins_root=self.base / "plugins")
            async with TestClient(TestServer(app)) as client:
                r_img = await client.get(f"/api/media?path={img}")
                self.assertEqual(r_img.status, 200)
                r_py = await client.get(f"/api/media?path={secret}")
                self.assertEqual(r_py.status, 403)

                r_set = await client.post("/api/settings", json={"constitution_enabled": False})
                self.assertFalse((await r_set.json())["constitution_enabled"])
                r_boot = await client.get("/api/bootstrap")
                self.assertFalse((await r_boot.json())["constitution_enabled"])


if __name__ == "__main__":
    unittest.main()
