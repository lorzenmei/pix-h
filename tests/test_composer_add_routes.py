"""Tests for composer `+` menu metadata, skill discovery, $goal/$plan directives, and screenshot handling."""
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
from unittest.mock import patch
import zlib

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import composer_add_routes as add_routes  # noqa: E402
import config_store  # noqa: E402
import model_capabilities  # noqa: E402
import pix_web_server as server  # noqa: E402


def _make_png(width: int = 2, height: int = 2) -> bytes:
    def chunk(kind: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(payload, zlib.crc32(kind)) & 0xFFFFFFFF
        return struct.pack("!I4s", len(payload), kind) + payload + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress((b"\x00" + b"\x10\xa3\x7f\xff" * width) * height)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


class ComposerAddRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.base / "home"
        self.pix_dir = self.base / "pix"
        self.agent_dir = self.base / "agent"
        self.pix_dir.mkdir(parents=True, exist_ok=True)
        self.agent_dir.mkdir(parents=True, exist_ok=True)
        (self.home / ".codex" / "skills" / ".system").mkdir(parents=True, exist_ok=True)
        (self.home / ".agents" / "skills").mkdir(parents=True, exist_ok=True)

        self.enterContext(
            patch.multiple(
                config_store,
                PIX_DIR=self.pix_dir,
                PIX_CONFIG_FILE=self.pix_dir / "config.json",
                PI_AGENT_DIR=self.agent_dir,
                SETTINGS_FILE=self.agent_dir / "settings.json",
                AUTH_FILE=self.agent_dir / "auth.json",
                MODELS_FILE=self.agent_dir / "models.json",
            )
        )
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        add_routes._DISCOVERED_SKILLS_CACHE = None

    async def test_add_menu_endpoint_capabilities_and_skills(self):
        # Create a custom skill, a featured duplicate, and a disabled skill.
        custom_dir = self.agent_dir / "skills" / "custom-audit"
        custom_dir.mkdir(parents=True)
        (custom_dir / "SKILL.md").write_text(
            "---\nname: custom-audit\ndescription: Audit repository invariants carefully\n---\n# Body\n",
            encoding="utf-8",
        )
        dup_pdf = self.agent_dir / "skills" / "pdf"
        dup_pdf.mkdir(parents=True)
        (dup_pdf / "SKILL.md").write_text(
            "---\nname: pdf\ndescription: Duplicate featured skill\n---\n# PDF body\n",
            encoding="utf-8",
        )
        disabled_dir = self.agent_dir / "skills" / "disabled-one"
        disabled_dir.mkdir(parents=True)
        (disabled_dir / "SKILL.md").write_text(
            "---\nname: disabled-one\ndescription: Should not show\n---\n# Disabled\n",
            encoding="utf-8",
        )
        (self.agent_dir / "settings.json").write_text(
            json.dumps({"skills": [f"-{disabled_dir}"]}),
            encoding="utf-8",
        )

        app = web.Application()
        add_routes.register_composer_add_routes(app)
        async with TestClient(TestServer(app)) as client:
            r_vis = await client.get("/api/composer/add-menu?provider=openai&model=gpt-4o")
            self.assertEqual(r_vis.status, 200)
            self.assertEqual(r_vis.headers.get("Cache-Control"), "no-store")
            d_vis = await r_vis.json()
            self.assertTrue(d_vis["supports_image"])
            self.assertIn("Vision ✓", d_vis["cap_summary"])
            featured_names = [s["name"] for s in d_vis["featured_skills"]]
            self.assertEqual(
                featured_names,
                ["computer-use", "documents", "pdf", "spreadsheets", "presentations", "visualize", "imagegen"],
            )
            local_names = [s["name"] for s in d_vis["local_skills"]]
            self.assertIn("custom-audit", local_names)
            self.assertNotIn("pdf", local_names)
            self.assertNotIn("disabled-one", local_names)

            r_txt = await client.get("/api/composer/add-menu?provider=deepseek&model=deepseek-chat")
            self.assertEqual(r_txt.status, 200)
            d_txt = await r_txt.json()
            self.assertFalse(d_txt["supports_image"])
            self.assertEqual(d_txt["badges"], ["Text"])

    def test_prompt_directives_and_screenshot_subagent_fallback(self):
        sk_dir = self.agent_dir / "skills" / "pdf"
        sk_dir.mkdir(parents=True)
        (sk_dir / "SKILL.md").write_text(
            "---\nname: pdf\ndescription: Read PDFs\n---\n# PDF Instructions\nUse pypdf cleanly.\n",
            encoding="utf-8",
        )

        self.assertEqual(add_routes.prepare_prompt_directives(""), "")
        self.assertEqual(add_routes.prepare_prompt_directives("/pdf check report"), "/skill:pdf check report")
        self.assertEqual(add_routes.prepare_prompt_directives("/cua click button"), "/skill:computer-use click button")

        goal_msg = add_routes.prepare_prompt_directives("$goal /pdf inspect table")
        self.assertIn('<skill name="pdf"', goal_msg)
        self.assertIn("Use pypdf cleanly.", goal_msg)
        self.assertIn("[Active Goal: /pdf inspect table]", goal_msg)
        self.assertIn("/skill:pdf inspect table", goal_msg)

        plan_msg = add_routes.prepare_prompt_directives("$plan refactor parser")
        self.assertTrue(plan_msg.startswith("[Plan Mode Enabled:"))
        self.assertIn("refactor parser", plan_msg)

        # Screenshot handling: vision models keep image blocks; text-only models use Vision Subagent.
        png_b64 = base64.b64encode(_make_png()).decode("ascii")
        imgs = [{"type": "image", "mimeType": "image/png", "data": png_b64}]
        out_imgs, out_secs, _ = add_routes.prepare_prompt_screenshots(imgs, model={"provider": "openai", "id": "gpt-4o"})
        self.assertEqual(out_imgs, imgs)
        self.assertEqual(out_secs, [])

        with patch.object(
            model_capabilities,
            "analyze_media_with_subagent",
            return_value={"ok": True, "analyzer_model": "mock-vision", "analysis": "Window title: Pix"},
        ) as mock_sub:
            out_imgs2, out_secs2, out_notices2 = add_routes.prepare_prompt_screenshots(
                imgs,
                model={"provider": "deepseek", "id": "deepseek-chat"},
                user_query="Read the title",
            )
        mock_sub.assert_called_once()
        self.assertEqual(out_imgs2, [])
        self.assertEqual(out_notices2, [])
        self.assertTrue(any("Window title: Pix" in s for s in out_secs2))

    async def test_ws_prompt_applies_goal_and_skill_shorthand(self):
        fake_pi = self.base / "fake_pi.py"
        fake_pi.write_text(
            "import json, sys\n"
            "for line in sys.stdin:\n"
            "    cmd = json.loads(line)\n"
            "    data = cmd if cmd['type'] == 'prompt' else {}\n"
            "    print(json.dumps({'type': 'response', 'success': True, 'command': cmd['type'], 'id': cmd['id'], 'data': data}), flush=True)\n"
            "    if cmd['type'] == 'prompt':\n"
            "        print(json.dumps({'type': 'agent_start'}), flush=True)\n"
            "        break\n",
            encoding="utf-8",
        )
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, PIX_TEST_MODE="1", PIX_ALLOW_REAL_ENV="0"))
            stack.enter_context(patch.object(server.pi_backend, "resolve_pi_argv", return_value=[sys.executable, "-u", str(fake_pi)]))
            stack.enter_context(patch.object(server.memory_store, "memory_context_block", return_value=""))
            import request_coordinator
            stack.enter_context(patch.object(
                request_coordinator,
                "ensure_request_coordinator",
                return_value={"url": "http://127.0.0.1:9", "token": "fixture-only", "settings_file": "fixture-policy.json"},
            ))
            app = server.create_web_app(plugins_root=self.base / "plugins")
            async with TestClient(TestServer(app)) as client, client.ws_connect("/ws") as ws, asyncio.timeout(6):
                await ws.send_json({"type": "connect", "project": str(self.base), "startEmpty": True})
                while True:
                    pkt = await ws.receive_json()
                    if pkt["type"] == "connected":
                        self.assertTrue(pkt["ok"])
                        break
                await ws.send_json({"type": "prompt", "text": "$goal /pdf summarize spec"})
                while True:
                    pkt = await ws.receive_json()
                    ev = pkt.get("event", {})
                    if ev.get("command") == "prompt":
                        msg = ev["data"]["message"]
                        self.assertIn("[Active Goal: /pdf summarize spec]", msg)
                        self.assertIn("/skill:pdf summarize spec", msg)
                        break

    async def test_bootstrap_and_settings_persist_task_list_view_and_pins(self):
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, PIX_TEST_MODE="1", PIX_ALLOW_REAL_ENV="0"))
            pinned_file = str(self.base / "pinned.jsonl")
            config_store.toggle_session_pinned(pinned_file)
            fake_sessions = [{"file": pinned_file, "name": "Pinned Chat", "mtime": 1700000000}]
            stack.enter_context(patch.object(server.sessions_store, "list_sessions", return_value=fake_sessions))
            app = server.create_web_app(plugins_root=self.base / "plugins")
            async with TestClient(TestServer(app)) as client:
                boot = await (await client.get("/api/bootstrap")).json()
                self.assertEqual(boot["task_list_view"], "project")
                pl = next(p for p in boot["projects"] if p["kind"] == "projectless")
                self.assertTrue(pl["sessions"][0]["pinned"])
                self.assertEqual(pl["sessions"][0]["pin_order"], 0)

                saved = await (await client.post("/api/settings", json={"task_list_view": "time"})).json()
                self.assertEqual(saved["task_list_view"], "time")
                boot2 = await (await client.get("/api/bootstrap")).json()
                self.assertEqual(boot2["task_list_view"], "time")


if __name__ == "__main__":
    unittest.main()
