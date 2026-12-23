"""Offline tests for per-conversation persistent drafts (~/.pi/pix/drafts.json)."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import config_store
import draft_routes


class DraftRoutesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.drafts_file = self.root / "drafts.json"
        for key, value in {
            "PIX_DIR": self.root,
            "PIX_CONFIG_FILE": self.root / "config.json",
            "DRAFTS_FILE": self.drafts_file,
        }.items():
            p = patch.object(config_store, key, value)
            p.start()
            self.addCleanup(p.stop)

    async def _client(self):
        app = web.Application()
        draft_routes.register_draft_routes(app)
        return await self.enterAsyncContext(TestClient(TestServer(app)))

    async def test_drafts_are_isolated_per_conversation_and_survive_restart(self):
        sample = self.root / "note.txt"
        sample.write_text("hello", encoding="utf-8")
        conv_a = str(self.root / "sessions" / "a.jsonl")
        conv_b = str(self.root / "sessions" / "b.jsonl")

        client1 = await self._client()
        r = await client1.post("/api/drafts", json={
            "key": conv_b,
            "text": "Draft only for conversation B",
            "attachments": [{"path": str(sample), "name": "note.txt", "is_image": False, "mime": "text/plain"}],
        })
        self.assertEqual(r.status, 200)
        self.assertTrue((await r.json())["saved"])

        # Simulate restart with a fresh app instance reading from DRAFTS_FILE
        client2 = await self._client()
        res = await client2.get("/api/drafts")
        self.assertEqual(res.status, 200)
        drafts = (await res.json())["drafts"]
        key_a = draft_routes.normalize_draft_key(conv_a)
        key_b = draft_routes.normalize_draft_key(conv_b)
        self.assertNotIn(key_a, drafts)
        self.assertIn(key_b, drafts)
        self.assertEqual(drafts[key_b]["text"], "Draft only for conversation B")
        self.assertEqual(len(drafts[key_b]["attachments"]), 1)

        # Clearing conversation B removes it from drafts.json
        r_clear = await client2.post("/api/drafts", json={"key": conv_b, "text": "", "attachments": []})
        self.assertEqual(r_clear.status, 200)
        self.assertFalse((await r_clear.json())["saved"])
        after = (await (await client2.get("/api/drafts")).json())["drafts"]
        self.assertEqual(after, {})

    async def test_new_project_draft_key_and_missing_attachments_pruned(self):
        missing = str(self.root / "gone.pdf")
        client = await self._client()
        await client.post("/api/drafts", json={
            "key": "__new_proj__:__projectless__",
            "text": "Unsent general draft",
            "attachments": [{"path": missing}],
        })
        drafts = (await (await client.get("/api/drafts")).json())["drafts"]
        entry = drafts["__new_proj__:__projectless__"]
        self.assertEqual(entry["text"], "Unsent general draft")
        self.assertEqual(entry["attachments"], [])


if __name__ == "__main__":
    unittest.main()
