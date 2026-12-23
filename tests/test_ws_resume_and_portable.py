"""Regression tests for post-sleep WebSocket recovery and NSIS portable extraction safety."""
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
from conversation_hub import ConversationHub  # noqa: E402


class WsResumeAndPortableTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.pix_dir = self.root / ".pi" / "pix"
        self.agent_dir = self.root / ".pi" / "agent"
        self.pix_dir.mkdir(parents=True, exist_ok=True)
        self.agent_dir.mkdir(parents=True, exist_ok=True)
        self._patches = [
            patch.object(config_store, "PIX_DIR", self.pix_dir),
            patch.object(config_store, "PI_AGENT_DIR", self.agent_dir),
            patch.object(config_store, "PIX_CONFIG_FILE", self.pix_dir / "config.json"),
            patch.object(config_store, "IS_TEST_MODE", True, create=True),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def test_ws_ping_pong_liveness_probe(self):
        async def _run():
            app = pix_web_server.create_web_app(plugins_root=self.root / "web_plugins")
            async with TestClient(TestServer(app)) as client:
                async with client.ws_connect("/ws") as ws:
                    hello = await ws.receive_json(timeout=5)
                    self.assertEqual(hello["type"], "hello")

                    await ws.send_json({"type": "ping", "ts": 123456})
                    pong = await ws.receive_json(timeout=5)
                    self.assertEqual(pong["type"], "pong")
                    self.assertEqual(pong["ts"], 123456)
                    self.assertIs(pong["online"], False)

        asyncio.run(_run())

    def test_ping_is_answered_while_a_connect_is_blocked(self):
        """A slow session switch must not swallow ping/pong and trigger a reconnect storm."""
        async def _run():
            app = pix_web_server.create_web_app(plugins_root=self.root / "web_plugins")
            async with TestClient(TestServer(app)) as client:
                async with client.ws_connect("/ws") as ws:
                    hello = await ws.receive_json(timeout=5)
                    self.assertEqual(hello["type"], "hello")

                    async def slow_select(_hub, *_args, **_kwargs):
                        await asyncio.sleep(1.5)
                        return None

                    with patch.object(ConversationHub, "select", slow_select):
                        await ws.send_json({"type": "connect", "project": "__projectless__",
                                            "sessionFile": "", "startEmpty": True, "view": 1})
                        await ws.send_json({"type": "ping", "ts": 11})
                        started = asyncio.get_running_loop().time()
                        pkt = await ws.receive_json(timeout=1.0)
                        elapsed = asyncio.get_running_loop().time() - started
                    self.assertEqual(pkt["type"], "pong")
                    self.assertEqual(pkt["ts"], 11)
                    self.assertLess(elapsed, 1.0, "ping must not wait for the connect worker")
        asyncio.run(_run())

    def test_portable_uses_unique_pluginsdir_to_avoid_vcruntime_lock(self):
        pkg = json.loads((ROOT / "desktop-electron" / "package.json").read_text(encoding="utf-8"))
        portable = pkg["build"]["portable"]
        # In electron-builder, unpackDirName: true disables the hardcoded fixed KSUID in %TEMP%
        # so NSIS extracts into a unique $PLUGINSDIR\app per launch instead of colliding on VCRUNTIME140.dll.
        self.assertIs(portable.get("unpackDirName"), True)

        main_cjs = (ROOT / "desktop-electron" / "main.cjs").read_text(encoding="utf-8")
        self.assertIn("powerMonitor", main_cjs)
        self.assertIn("system-resume", main_cjs)
        self.assertIn("execFileSync('taskkill'", main_cjs)
        self.assertIn("will-navigate", main_cjs)
        self.assertIn("will-frame-navigate", main_cjs)
        self.assertIn("will-redirect", main_cjs)
        self.assertIn("web-contents-created", main_cjs)
        self.assertIn("pix:open-external", main_cjs)

        preload_cjs = (ROOT / "desktop-electron" / "preload.cjs").read_text(encoding="utf-8")
        self.assertIn("openExternal", preload_cjs)

    def test_open_external_route_validates_scheme(self):
        async def _run():
            app = pix_web_server.create_web_app(plugins_root=self.root / "web_plugins")
            async with TestClient(TestServer(app)) as client:
                r_bad = await client.post("/api/open-external", json={"url": "file:///C:/Windows/win.ini"})
                self.assertEqual(r_bad.status, 400)
                r_bad2 = await client.post("/api/open-external", json={"url": "javascript:alert(1)"})
                self.assertEqual(r_bad2.status, 400)
                with patch("os.startfile", create=True) as mock_start, patch("webbrowser.open_new_tab", return_value=True):
                    r_ok = await client.post("/api/open-external", json={"url": "https://github.com/carla-simulator/carla"})
                    self.assertEqual(r_ok.status, 200)
                    self.assertTrue((await r_ok.json())["ok"])
                    if sys.platform == "win32":
                        mock_start.assert_called_once_with("https://github.com/carla-simulator/carla")

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
