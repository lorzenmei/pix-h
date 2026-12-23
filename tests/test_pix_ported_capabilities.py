"""Tests for newly ported Pix desktop capabilities and server startup optimizations."""
from __future__ import annotations

import asyncio
import base64
import json
import os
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

import algorithm_feedback  # noqa: E402
import changelog  # noqa: E402
import codex_migrator  # noqa: E402
import config_store  # noqa: E402
import pix_web_server as server  # noqa: E402
import sessions_store  # noqa: E402
import slash_routes  # noqa: E402
import uml_parser  # noqa: E402
import uml_svg  # noqa: E402
import update_station  # noqa: E402


class PortedCapabilitiesTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._root = Path(self._tmp.name).resolve()
        self.enterContext(patch('pricing.refresh_remote_prices_async', return_value=None))
        self._orig_pix = config_store.PIX_DIR
        self._orig_agent = config_store.PI_AGENT_DIR
        self._orig_cfg = config_store.PIX_CONFIG_FILE
        self._orig_fb_db = algorithm_feedback.FEEDBACK_DB_PATH
        config_store.PIX_DIR = self._root / "pix"
        config_store.PI_AGENT_DIR = self._root / "agent"
        config_store.PIX_CONFIG_FILE = config_store.PIX_DIR / "config.json"
        algorithm_feedback.FEEDBACK_DB_PATH = config_store.PIX_DIR / "algorithm_feedback.db"
        self.addCleanup(self._restore_paths)

    def _restore_paths(self):
        config_store.PIX_DIR = self._orig_pix
        config_store.PI_AGENT_DIR = self._orig_agent
        config_store.PIX_CONFIG_FILE = self._orig_cfg
        algorithm_feedback.FEEDBACK_DB_PATH = self._orig_fb_db

    def test_uml_svg_renders_sequence_class_state_and_dot(self):
        cases = [
            ("mermaid", "sequenceDiagram\n  Alice->>+Bob: Hello\n  Bob-->>-Alice: Ack"),
            ("plantuml", "@startuml\ninterface IBus <<interface>> {\n  +send(): int\n}\nclass ZbusImpl {\n  -pool: int\n  +send(): int\n}\nIBus <|.. ZbusImpl : implements\n@enduml"),
            ("mermaid", "stateDiagram-v2\n  [*] --> Idle\n  Idle --> Active : trigger\n  Active --> [*]"),
            ("dot", 'digraph G {\n  rankdir=LR;\n  A [shape=cylinder];\n  A -> B [label="frames"];\n}'),
        ]
        for lang, code in cases:
            with self.subTest(lang=lang):
                res = uml_svg.render_uml_payload(code, lang)
                self.assertIsNotNone(res)
                self.assertTrue(res["ok"])
                self.assertTrue(res["svg"].startswith("<svg"))
                self.assertTrue(res["data_uri"].startswith("data:image/svg+xml;base64,"))
                self.assertNotIn("<script", res["svg"].lower())

        self.assertIsNone(uml_svg.render_uml_payload("print('hello')", "python"))

    def test_changelog_clean_subject_and_load(self):
        self.assertEqual(changelog._clean_subject("abc", "V0.9.54h 移植pix功能"), "移植pix功能")
        entries = changelog.load(force=True)
        self.assertIsInstance(entries, list)
        if entries:
            self.assertIn("hash", entries[0])
            self.assertIn("message", entries[0])

    def test_algorithm_feedback_and_memory_integration(self):
        proj = str(self._root / "demo_proj")
        Path(proj).mkdir(parents=True, exist_ok=True)
        rec = algorithm_feedback.save_algorithm_feedback(
            proj,
            {
                "node_id": "src/main.py",
                "task_id": "round_1",
                "diagram_fingerprints": {"before": "b1", "after": "a1"},
            },
            5,
            "Clean refactor",
        )
        self.assertTrue(rec["passed"])
        listed = algorithm_feedback.list_algorithm_feedback(proj)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["score"], 5)

    def test_update_station_qt_free_lifecycle(self):
        st = update_station.UpdateStation()
        self.assertFalse(st.running)
        ok, _ = st.start(0)
        self.assertTrue(ok)
        self.assertTrue(st.running)
        self.assertGreater(st.port, 0)
        st.stop()
        self.assertFalse(st.running)

    def test_slash_and_session_and_feature_routes(self):
        async def _run():
            # Create a dummy project and session file under sessions root
            proj = str(self._root / "proj")
            Path(proj).mkdir(parents=True, exist_ok=True)
            sroot = sessions_store._sessions_root()
            sdir = sroot / codex_migrator.encode_pi_session_dir_name(proj)
            sdir.mkdir(parents=True, exist_ok=True)
            sf = sdir / "2026-11-24T12-00-00-000Z_abc.jsonl"
            sf.write_text(
                "\n".join([
                    json.dumps({"type": "session", "version": 3, "id": "abc", "cwd": proj, "timestamp": "2026-11-24T12:00:00.000Z"}),
                    json.dumps({"type": "message", "message": {"role": "user", "content": [{"type": "text", "text": "hello"}]}}),
                    json.dumps({"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": "world"}]}}),
                ]) + "\n",
                encoding="utf-8",
            )

            app = server.create_web_app(plugins_root=self._root / "plugins")
            async with TestClient(TestServer(app)) as cli:
                # 1. Bootstrap works with concurrent gather
                r = await cli.get("/api/bootstrap")
                self.assertEqual(r.status, 200)
                boot = await r.json()
                self.assertIn("version", boot)

                # 2. Slash catalog & skill shorthand expansion
                r = await cli.get("/api/slash/catalog")
                self.assertEqual(r.status, 200)
                items = (await r.json())["items"]
                names = {it["name"] for it in items}
                self.assertIn("new", names)
                self.assertIn("archived", names)
                self.assertIn("sync-codex", names)

                # 3. The browser renderer returns PNG. Always exercise the SVG fallback
                # separately, even on Windows hosts with Edge installed.
                diagram = {"lang": "mermaid", "code": "flowchart LR\n  A --> B"}
                with patch("mermaid_engine.render_mermaid_to_png", return_value=False) as renderer:
                    r = await cli.post("/api/uml/render", json=diagram)
                renderer.assert_called_once()
                self.assertEqual(r.status, 200)
                uml_res = await r.json()
                self.assertTrue(uml_res["ok"])
                self.assertIn("<svg", uml_res["svg"])
                self.assertEqual(uml_res["data_uri"], "data:image/svg+xml;base64," +
                                 base64.b64encode(uml_res["svg"].encode()).decode())

                r = await cli.post("/api/uml/render", json=diagram)
                self.assertEqual(r.status, 200)
                native = await r.json()
                if native.get("kind") == "mermaid":
                    self.assertTrue(native["ok"])
                    self.assertEqual(native["svg"], "")
                    prefix, encoded = native["data_uri"].split(",", 1)
                    self.assertEqual(prefix, "data:image/png;base64")
                    png = base64.b64decode(encoded, validate=True)
                    self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
                    self.assertGreater(len(png), 64)
                else:
                    self.assertEqual(native, uml_res)

                # 4. Session archive, list archived, unarchive, fork, export
                r = await cli.post("/api/session/archive", json={"file": str(sf), "archived": True})
                self.assertEqual(r.status, 200)
                r = await cli.get("/api/sessions/archived")
                arch = (await r.json())["sessions"]
                self.assertEqual(len(arch), 1)
                r = await cli.post("/api/session/archive", json={"file": str(sf), "archived": False})
                self.assertEqual(r.status, 200)
                r = await cli.post("/api/session/fork", json={"file": str(sf)})
                self.assertEqual(r.status, 200)
                fork_res = await r.json()
                self.assertTrue(Path(fork_res["file"]).is_file())
                r = await cli.post("/api/session/export", json={"file": str(sf)})
                exp = await r.json()
                self.assertIn("## User", exp["markdown"])
                self.assertIn("world", exp["markdown"])

                # 5. Setup status & Codex detect & Changelog & Update station status
                for ep in ("/api/setup/status", "/api/codex/detect", "/api/changelog", "/api/update-station/status"):
                    res = await cli.get(ep)
                    self.assertEqual(res.status, 200, ep)

                # 6. Neural flow feedback save & list
                fb_post = await cli.post("/api/neural-flow/feedback", json={
                    "project": proj,
                    "score": 4,
                    "comment": "Good pipeline",
                    "evolution": {
                        "node_id": "step_1",
                        "task_id": "t_1",
                        "diagram_fingerprints": {"before": "b", "after": "a"},
                    },
                })
                self.assertEqual(fb_post.status, 200)
                fb_list = await (await cli.get(f"/api/neural-flow/feedback?project={proj}")).json()
                self.assertEqual(len(fb_list["items"]), 1)

                # 7. Side chat WS handshake
                async with cli.ws_connect("/ws/side") as ws:
                    hello = await ws.receive_json()
                    self.assertEqual(hello["type"], "hello")

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
