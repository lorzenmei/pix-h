"""Regression tests for V0.9.46 -> V0.9.47 features ported from `main_devmerge` into `pix-h`."""
from __future__ import annotations

import asyncio
import gzip
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import builtin_plugins  # noqa: E402
import config_store  # noqa: E402
import ide_opener  # noqa: E402
import pix_web_server  # noqa: E402
import plugin_market  # noqa: E402
import thinking_catalog  # noqa: E402
from turn_lifecycle import TurnLifecycle  # noqa: E402
import uml_parser  # noqa: E402


class V0947PortsTests(unittest.TestCase):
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

    def test_codex_ultra_separation_and_catalog(self):
        self.assertTrue(config_store.is_chatgpt_codex_model("openai-codex", "gpt-5.4"))
        self.assertFalse(config_store.is_chatgpt_codex_model("openai", "gpt-5.4"))
        self.assertFalse(config_store.is_chatgpt_codex_model("openai-codex", "o3"))

        # Legacy ultra mapping on ChatGPT Codex is cleaned instead of mapped to 'max'
        model = {"id": "gpt-5.4", "reasoning": True, "thinkingLevelMap": {"high": "high", "max": "ultra", "ultra": "ultra"}}
        self.assertTrue(config_store.ensure_ultra_thinking(model, "openai-codex"))
        self.assertNotIn("ultra", model["thinkingLevelMap"])
        self.assertIsNone(model["thinkingLevelMap"]["max"])

        cat_file = self.root / "models_cache.json"
        cat_file.write_text(json.dumps({
            "models": [
                {
                    "slug": "gpt-5.4",
                    "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}, {"effort": "xhigh"}, {"effort": "ultra"}],
                    "multi_agent_reasoning_effort": "xhigh",
                },
                {
                    "slug": "gpt-5-mini",
                    "supported_reasoning_levels": [{"effort": "low"}, {"effort": "medium"}],
                },
            ]
        }), encoding="utf-8")
        efforts = thinking_catalog.load_codex_ultra_efforts(cat_file)
        self.assertEqual(efforts, {"gpt-5.4": "xhigh"})

    def test_plugin_offer_default_off_and_tight_intent(self):
        self.assertFalse(config_store.get_plugin_offer_enabled())
        config_store.set_plugin_offer_enabled(True)
        self.assertTrue(config_store.get_plugin_offer_enabled())

        # Ordinary feature coding must NOT match _INTENT
        self.assertIsNone(plugin_market._INTENT.search("新增一个保存按钮并修复列表排序"))
        self.assertIsNone(plugin_market._INTENT.search("implement login form validation"))
        # Explicit plugin / skill creation DOES match
        self.assertIsNotNone(plugin_market._INTENT.search("帮我开发一个 pix 插件"))
        self.assertIsNotNone(plugin_market._INTENT.search("create a new pix plugin for logs"))

    def test_turn_lifecycle_respects_agent_end_will_retry(self):
        tl = TurnLifecycle()
        tl.observe({"type": "agent_start"})
        tl.observe({"type": "agent_end", "willRetry": True})
        self.assertTrue(tl.retrying)
        self.assertFalse(tl.end_seen)
        self.assertIsNone(tl.probe_key)

    def test_mermaid_v11_detection_and_offline_asset(self):
        for sample in (
            "gantt\n  title Roadmap",
            "pie title Pets\n  \"Dogs\" : 386",
            "mindmap\n  root((Pix))",
            "gitGraph\n  commit",
            "timeline\n  title History",
            "C4Context\n  System(a, \"Pix\")",
            "%%{init: {'theme': 'base'}}%%\nflowchart TD\n  A-->B",
        ):
            self.assertTrue(uml_parser.is_mermaid_diagram(sample), f"failed on {sample}")
        self.assertFalse(uml_parser.is_mermaid_diagram("@startuml\nA -> B\n@enduml"))

        gz = ROOT / "assets" / "uml" / "mermaid.min.js.gz"
        self.assertTrue(gz.is_file())
        raw = gzip.decompress(gz.read_bytes())
        self.assertGreater(len(raw), 500_000)

    def test_transient_memory_abort_regex(self):
        self.assertIsNotNone(builtin_plugins._MEM_TRANSIENT_ABORT_RE.search("后台提取已取消"))
        self.assertIsNotNone(builtin_plugins._MEM_TRANSIENT_ABORT_RE.search("会话来源已变化"))
        self.assertIsNone(builtin_plugins._MEM_TRANSIENT_ABORT_RE.search("Analyzer: HTTP 500"))

    def test_ide_opener_parses_relative_line_and_col(self):
        p, ln, col = ide_opener.parse_file_location("src/core/config_store.py:42:7", project_root=str(ROOT))
        self.assertEqual(p, (ROOT / "src" / "core" / "config_store.py").resolve())
        self.assertEqual((ln, col), (42, 7))

        p2, ln2, col2 = ide_opener.parse_file_location("src/core/config_store.py#L99-L105", project_root=str(ROOT))
        self.assertEqual(p2, (ROOT / "src" / "core" / "config_store.py").resolve())
        self.assertEqual((ln2, col2), (99, None))

    def test_subagents_mjs_nested_policy_and_codex_ultra_scope(self):
        if not shutil.which("node"):
            self.skipTest("node not available")
        proj = self.root / "proj"
        proj.mkdir()
        (proj / "AGENTS.md").write_text("# Intro\nHello\n\n## Subagent Model Policy\nAlways use fast models for explorer.\n\n## Other\nIgnore me\n", encoding="utf-8")
        script = (
            f"import {{ loadUserSubagentPolicy }} from {(ROOT / 'assets/extensions/subagents.mjs').as_uri()!r};\n"
            f"const p = loadUserSubagentPolicy({str(proj)!r});\n"
            "console.log(JSON.stringify(p));\n"
        )
        proc = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        policy = json.loads(proc.stdout.strip())
        self.assertIn("Subagent Model Policy", policy)
        self.assertIn("Always use fast models", policy)
        self.assertNotIn("Ignore me", policy)

    def test_web_routes_mermaid_js_and_plugin_offer_setting(self):
        async def _run():
            app = pix_web_server.create_web_app(plugins_root=self.root / "web_plugins")
            async with TestClient(TestServer(app)) as client:
                r_mmd = await client.get("/api/uml/mermaid.min.js")
                self.assertEqual(r_mmd.status, 200)
                body = await r_mmd.read()
                self.assertGreater(len(body), 500_000)

                r_boot = await client.get("/api/bootstrap")
                boot = await r_boot.json()
                self.assertIs(boot.get("plugin_offer_enabled"), False)

                r_set = await client.post("/api/settings", json={"plugin_offer_enabled": True})
                self.assertIs((await r_set.json()).get("plugin_offer_enabled"), True)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
