"""Session history pagination (A9): stable entry_ids, `before` paging, has_more."""
from __future__ import annotations

import asyncio
import json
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
import sessions_store  # noqa: E402
import pix_web_server as server  # noqa: E402


def _jsonl(n: int) -> str:
    """Realistic Pi session: entries linked by parentId; every 3rd entry lacks an id (synthetic)."""
    lines = [json.dumps({"type": "session", "version": 3, "id": "s", "cwd": "C:/x"})]
    parent = None
    for i in range(n):
        entry = {"type": "message", "message": {"role": "user" if i % 2 == 0 else "assistant",
                                                 "content": f"m{i}", "timestamp": 1000 + i}}
        entry["id"] = f"e{i}"
        entry["parentId"] = parent
        parent = f"e{i}"
        lines.append(json.dumps(entry))
    return "\n".join(lines) + "\n"


class StableEntryIdTests(unittest.TestCase):
    def test_every_message_gets_a_stable_unique_entry_id(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "s.jsonl"
            f.write_text(_jsonl(12), encoding="utf-8")
            msgs = sessions_store.load_full_session_messages(str(f))
            ids = [m.get("entry_id") for m in msgs]
            self.assertEqual(len(ids), 12)
            self.assertTrue(all(isinstance(i, str) and i for i in ids), ids)
            self.assertEqual(len(set(ids)), 12, "ids must be unique so prepending never collides")
            self.assertEqual(ids[0], "e0")
            self.assertEqual(ids[4], "e4")
            again = sessions_store.load_full_session_messages(str(f))
            self.assertEqual([m["entry_id"] for m in again], ids)

    def test_synthetic_compaction_message_gets_deterministic_id(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "s.jsonl"
            # e0 ← compaction (synthesized into an assistant message, no entry id of its own) ← e1
            lines = [json.dumps({"type": "session", "version": 3, "id": "s", "cwd": "C:/x"}),
                     json.dumps({"type": "message", "id": "e0", "parentId": None, "message": {"role": "user", "content": "hi"}}),
                     json.dumps({"type": "compaction", "id": "c0", "parentId": "e0", "summary": "summary", "tokensBefore": 10, "tokensAfter": 5}),
                     json.dumps({"type": "message", "id": "e1", "parentId": "c0", "message": {"role": "assistant", "content": "ok"}})]
            f.write_text("\n".join(lines) + "\n", encoding="utf-8")
            msgs = sessions_store.load_full_session_messages(str(f))
            ids = [m["entry_id"] for m in msgs]
            self.assertEqual(ids[0], "e0")
            self.assertEqual(ids[1], "synthetic:e0#1")
            self.assertEqual(ids[2], "e1")
            self.assertEqual(ids, [m["entry_id"] for m in sessions_store.load_full_session_messages(str(f))])


class HistoryPagingRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sf = self.tmp / "s.jsonl"
        self.sf.write_text(_jsonl(150), encoding="utf-8")
        self.enterContext(patch.object(server.config_store, "get_lite_system_prompt", return_value=True))
        self.app = server.create_web_app(plugins_root=self.tmp / "plugins")
        self.client = await self.enterAsyncContext(TestClient(TestServer(self.app)))

    async def _get(self, q: str = ""):
        r = await self.client.get(f"/api/session/messages?file={self.sf.as_posix()}{q}")
        self.assertEqual(r.status, 200)
        return await r.json()

    async def test_newest_page_then_walk_backwards_until_exhausted(self):
        first = await self._get()
        self.assertEqual(len(first["messages"]), 120)
        self.assertTrue(first["has_more"])
        self.assertEqual(first["total"], 150)
        self.assertEqual(first["offset"], 30)
        self.assertEqual(first["messages"][-1]["content"], "m149")

        oldest = first["messages"][0]["entry_id"]
        second = await self._get(f"&before={oldest}")
        self.assertEqual(len(second["messages"]), 30)
        self.assertFalse(second["has_more"])
        self.assertEqual(second["messages"][0]["content"], "m0")
        self.assertEqual(second["messages"][-1]["content"], "m29")
        # No overlap between pages.
        self.assertTrue(set(m["entry_id"] for m in first["messages"]).isdisjoint(m["entry_id"] for m in second["messages"]))

    async def test_limit_and_unknown_anchor(self):
        page = await self._get("&limit=10")
        self.assertEqual((len(page["messages"]), page["has_more"]), (10, True))
        page = await self._get("&limit=9999")  # clamped
        self.assertEqual(len(page["messages"]), 150)
        self.assertFalse(page["has_more"])
        unknown = await self._get("&before=nope")
        self.assertEqual((unknown["messages"], unknown["has_more"]), ([], False))


class HistoryImageDataTests(unittest.TestCase):
    """User screenshots must survive session parsing even when the text mentions media mime types."""

    def test_every_image_survives_pi_key_order_data_then_mime(self):
        # Real pi order: {"type":"image","data":"...","mimeType":"image/png"}.
        # The first block has no preceding mimeType, so the check must also look after the payload.
        image_b64 = "A" * 20000
        blocks = ",".join(
            '{"type":"image","data":"' + image_b64 + '","mimeType":"image/png"}' for _ in range(3)
        )
        line = ('{"message":{"role":"user","content":[{"type":"text","text":"3 张截图"},'
                + blocks + "]}}")
        self.assertGreater(len(line), 32768)
        kept = sessions_store._strip_large_data_fast(line, only_non_image=True)
        self.assertEqual(kept.count(image_b64), 3, "all three screenshots must be kept")

    def test_mime_first_images_kept_and_audio_stripped(self):
        image_b64 = "A" * 20000
        audio_b64 = "B" * 20000
        line = (
            '{"message":{"role":"user","content":['
            '{"type":"text","text":"look at this \\\"video/mp4\\\" and the screenshots"},'
            '{"type":"image","mimeType":"image/png","data":"' + image_b64 + '"},'
            '{"type":"image","mimeType":"image/jpeg","data":"' + image_b64 + '"},'
            '{"type":"audio","data":"' + audio_b64 + '","mimeType":"audio/wav"}'
            ']}}'
        )
        kept = sessions_store._strip_large_data_fast(line, only_non_image=True)
        self.assertEqual(kept.count(image_b64), 2, "image blocks must not be dropped")
        self.assertNotIn(audio_b64, kept, "non-image media is still stripped")

    def test_full_strip_removes_every_large_payload(self):
        blob = "C" * 20000
        line = '{"a":{"data":"' + blob + '"},"b":{"data":"' + blob + '"}}'
        kept = sessions_store._strip_large_data_fast(line, only_non_image=False)
        self.assertNotIn(blob, kept)
        self.assertEqual(kept.count('"data":"'), 2)


if __name__ == "__main__":
    unittest.main()
