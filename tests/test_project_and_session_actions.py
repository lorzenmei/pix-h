"""Sidebar actions: delete a chat via query string; remove a project without touching files."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import config_store  # noqa: E402
import pix_web_server  # noqa: E402


class ProjectAndSessionActionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.pix_dir = self.root / ".pi" / "pix"
        self.agent_dir = self.root / ".pi" / "agent"
        self.project = self.root / "DemoProject"
        for d in (self.pix_dir, self.agent_dir, self.project):
            d.mkdir(parents=True, exist_ok=True)
        (self.project / "keep.txt").write_text("do not delete", encoding="utf-8")
        self._patches = [
            patch.object(config_store, "PIX_DIR", self.pix_dir),
            patch.object(config_store, "PI_AGENT_DIR", self.agent_dir),
            patch.object(config_store, "PIX_CONFIG_FILE", self.pix_dir / "config.json"),
            patch.object(config_store, "IS_TEST_MODE", True, create=True),
        ]
        for p in self._patches:
            p.start()
        config_store.add_project(str(self.project), "DemoProject")

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def test_remove_project_keeps_files_and_delete_session_accepts_query(self):
        session = self.agent_dir / "sessions" / "demo" / "s1.jsonl"
        session.parent.mkdir(parents=True, exist_ok=True)
        session.write_text(
            json.dumps({"type": "session", "id": "s1", "cwd": str(self.project)}) + "\n"
            + json.dumps({"type": "message", "id": "m1", "message": {"role": "user", "content": "hi"}}) + "\n",
            encoding="utf-8",
        )

        async def _run():
            app = pix_web_server.create_web_app(plugins_root=self.root / "web_plugins")
            async with TestClient(TestServer(app)) as client:
                # Archived list must carry the owning project so the sidebar can group it.
                config_store.set_session_archived(str(session), True)
                r = await client.get("/api/sessions/archived")
                archived = await r.json()
                item = next((x for x in archived["sessions"] if x["file"] == str(session)), None)
                self.assertIsNotNone(item)
                self.assertEqual(item["project"], str(self.project))

                r = await client.post("/api/projects/remove", json={"path": str(self.project)})
                body = await r.json()
                self.assertEqual(r.status, 200, body)
                self.assertTrue(body["ok"])
                self.assertTrue((self.project / "keep.txt").is_file(), "files must never be deleted")
                self.assertFalse(any(p.get("path") == str(self.project) for p in config_store.list_projects()))

                r = await client.delete("/api/session", params={"file": str(session)})
                body = await r.json()
                self.assertEqual(r.status, 200, body)
                self.assertTrue(body["ok"])
                self.assertFalse(session.exists())

                r = await client.delete("/api/session", params={"file": str(session)})
                self.assertEqual(r.status, 404)
                self.assertIn("不存在", (await r.json())["error"])
        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
