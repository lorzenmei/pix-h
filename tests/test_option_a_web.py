"""Option A end-to-end tests: esbuild TSX plugin compiler, AI DSH->TSX adapter, aiohttp host & WebSocket."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

import config_store  # noqa: E402
import dsh_web_plugins  # noqa: E402
import pix_web_server  # noqa: E402


class TsxCompilerAndRegistryTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._orig_agent = config_store.PI_AGENT_DIR
        self._orig_pix = config_store.PIX_DIR
        config_store.PI_AGENT_DIR = Path(self._tmp.name) / "agent"
        config_store.PIX_DIR = Path(self._tmp.name) / "pix"
        self.addCleanup(setattr, config_store, "PI_AGENT_DIR", self._orig_agent)
        self.addCleanup(setattr, config_store, "PIX_DIR", self._orig_pix)
        self.reg = dsh_web_plugins.WebPluginRegistry(root=Path(self._tmp.name) / "web_plugins")

    def test_esbuild_compiles_valid_tsx_and_rejects_broken_tsx(self):
        ok, js, err = dsh_web_plugins.compile_tsx_plugin(
            "export function apply(ctx: any) { const C = () => <div>Hi</div>; ctx.slots.register({name:'sidebar.right.tab',id:'t'}, C); }",
            "sample",
        )
        self.assertTrue(ok, err)
        self.assertIn("__PIX_H__", js)
        self.assertIn("apply", js)

        ok2, _js2, err2 = dsh_web_plugins.compile_tsx_plugin(
            "export function apply(ctx: any) { return <div>unclosed; }",
            "broken",
        )
        self.assertFalse(ok2)
        self.assertTrue(err2)

    def test_security_audit_blocks_dangerous_code_and_bad_slots(self):
        audit = dsh_web_plugins.audit_tsx_plugin(
            {"id": "evil-p", "name": "Evil", "description": "x", "slots": ["bad.slot"]},
            "export function apply(ctx: any) { eval('1'); return document.cookie; }",
        )
        self.assertFalse(audit["ok"])
        self.assertGreaterEqual(len(audit["errors"]), 3)

    def test_builtins_compile_and_install_cleanly(self):
        added = self.reg.ensure_builtins()
        self.assertEqual(set(added), {"dsh-token-meter", "dsh-action-cards"})
        for pid in added:
            js = self.reg.get_compiled_bundle(pid)
            self.assertIsNotNone(js)
            self.assertIn("export", js or "")
        # Stale builtin TSX refreshes automatically while preserving user's enabled toggle
        self.reg.set_enabled("dsh-action-cards", False)
        (self.reg.root / "dsh-action-cards" / "client.tsx").write_text("stale", encoding="utf-8")
        refreshed = self.reg.ensure_builtins()
        self.assertEqual(refreshed, ["dsh-action-cards"])
        self.assertIn("Layers", (self.reg.root / "dsh-action-cards" / "compiled.mjs").read_text(encoding="utf-8"))
        manifest = next(p for p in self.reg.list_plugins() if p["id"] == "dsh-action-cards")
        self.assertFalse(manifest["enabled"])

    def test_level3_extension_gate_and_uninstall_cleanup(self):
        manifest = {"id": "dsh-ext-one", "name": "Ext", "description": "d", "slots": []}
        res_deny = self.reg.install(manifest, "", pi_extension="export default function(pi){}", approve_executable=False)
        self.assertFalse(res_deny["ok"])

        res_ok = self.reg.install(
            manifest,
            "",
            skill_md="---\nname: dsh-ext-one\ndescription: x\n---\n# Body",
            pi_extension="export default function(pi){}",
            approve_executable=True,
        )
        self.assertTrue(res_ok["ok"], res_ok)
        self.assertTrue((config_store.PI_AGENT_DIR / "extensions" / "pix_web_dsh-ext-one.ts").is_file())
        self.assertTrue((config_store.PI_AGENT_DIR / "skills" / "dsh-ext-one" / "SKILL.md").is_file())

        ok, _ = self.reg.uninstall("dsh-ext-one")
        self.assertTrue(ok)
        self.assertFalse((config_store.PI_AGENT_DIR / "extensions" / "pix_web_dsh-ext-one.ts").exists())

    def test_ai_adapter_auto_repairs_esbuild_compile_error(self):
        broken = json.dumps({
            "manifest": {"id": "dsh-pomo", "name": "番茄钟", "description": "专注计时", "slots": ["sidebar.right.tab"]},
            "client_tsx": "export function apply(ctx: any) { const A = () => <div>broken; }",
        })
        fixed = json.dumps({
            "manifest": {"id": "dsh-pomo", "name": "番茄钟", "description": "专注计时", "slots": ["sidebar.right.tab"]},
            "client_tsx": "export function apply(ctx: any) { const A = () => <div className='dsw-surface-card'>25:00</div>; ctx.slots.register({name:'sidebar.right.tab',id:'p',title:'番茄钟'}, A); }",
        })
        replies = iter([broken, fixed])
        fake_model = {"provider": "deepseek", "id": "deepseek-chat", "baseUrl": "http://x", "apiKey": "k"}
        with patch("dsh_web_plugins._pick_model", return_value=fake_model), \
             patch("model_capabilities._call_analyzer_endpoint", side_effect=lambda *a, **k: next(replies)):
            res = dsh_web_plugins.adapt_dsh_to_tsx_plugin("做一个右侧栏番茄钟插件")
        self.assertTrue(res["repaired"])
        self.assertTrue(res["audit"]["ok"], res["audit"])
        self.assertEqual(res["manifest"]["id"], "dsh-pomo")


class PixWebServerHttpTest(unittest.TestCase):
    def test_server_serves_spa_bootstrap_plugins_storage_and_ws(self):
        async def _run():
            with tempfile.TemporaryDirectory() as td:
                orig_agent = config_store.PI_AGENT_DIR
                orig_cfg = config_store.PIX_CONFIG_FILE
                orig_pix = config_store.PIX_DIR
                config_store.PI_AGENT_DIR = Path(td) / "agent"
                config_store.PIX_CONFIG_FILE = Path(td) / "cfg.json"
                config_store.PIX_DIR = Path(td) / "pix"
                try:
                    app = pix_web_server.create_web_app(plugins_root=Path(td) / "web_plugins")
                    async with TestClient(TestServer(app)) as client:
                        # 1. Built SPA index.html
                        r_idx = await client.get("/")
                        self.assertEqual(r_idx.status, 200)
                        html = await r_idx.text()
                        self.assertIn("<div id=\"root\"></div>", html)

                        # 2. Bootstrap API
                        r_boot = await client.get("/api/bootstrap")
                        self.assertEqual(r_boot.status, 200)
                        boot = await r_boot.json()
                        self.assertIn("plugins", boot)
                        self.assertGreaterEqual(len(boot["plugins"]), 2)

                        # 3. Compiled builtin ESM bundle served
                        r_js = await client.get("/plugins/dsh-token-meter.mjs")
                        self.assertEqual(r_js.status, 200)
                        js = await r_js.text()
                        self.assertIn("__PIX_H__", js)

                        # 4. Install custom TSX plugin over HTTP + serve compiled bundle
                        r_inst = await client.post("/api/plugins/install", json={
                            "manifest": {
                                "id": "dsh-hello-web",
                                "name": "Hello Web",
                                "description": "Demo",
                                "slots": ["sidebar.right.tab"],
                            },
                            "client_tsx": (
                                "export function apply(ctx: any) {"
                                "  const P = () => <div className='dsw-surface-card'>Hello</div>;"
                                "  ctx.slots.register({name:'sidebar.right.tab', id:'main', title:'Hello'}, P);"
                                "}"
                            ),
                        })
                        self.assertEqual(r_inst.status, 200)
                        inst = await r_inst.json()
                        self.assertTrue(inst["ok"])

                        r_custom = await client.get("/plugins/dsh-hello-web.mjs")
                        self.assertEqual(r_custom.status, 200)
                        self.assertIn("Hello", await r_custom.text())

                        # 5. Isolated plugin KV storage
                        r_set = await client.post("/api/plugin-storage/dsh-hello-web", json={"key": "k", "value": [1, 2]})
                        self.assertEqual(r_set.status, 200)
                        r_get = await client.get("/api/plugin-storage/dsh-hello-web")
                        self.assertEqual((await r_get.json())["data"]["k"], [1, 2])

                        # 6. Toggle & uninstall
                        r_tog = await client.post("/api/plugins/dsh-hello-web/toggle", json={"enabled": False})
                        self.assertFalse((await r_tog.json())["manifest"]["enabled"])
                        r_del = await client.delete("/api/plugins/dsh-hello-web")
                        self.assertTrue((await r_del.json())["ok"])

                        # 7. WebSocket handshake
                        async with client.ws_connect("/ws") as ws:
                            hello = await ws.receive_json()
                            self.assertEqual(hello["type"], "hello")

                        # 8. Ported features: Auth / Memory / Experts / Skills / Git
                        r_auth = await client.get("/api/auth")
                        self.assertEqual(r_auth.status, 200)
                        self.assertIn("providers", await r_auth.json())

                        r_mem = await client.post("/api/memory", json={"content": "必须用 pytest", "category": "rule", "global": True})
                        self.assertTrue((await r_mem.json())["ok"])
                        r_mlist = await client.get("/api/memory?q=pytest")
                        self.assertGreaterEqual(len((await r_mlist.json())["items"]), 1)

                        r_exp = await client.get("/api/experts")
                        exp_names = {e["name"] for e in (await r_exp.json())["experts"]}
                        self.assertLessEqual({"code-reviewer", "data-analyst", "doc-writer", "curve-optimizer"}, exp_names)

                        r_sk = await client.post("/api/skills", json={"name": "web-demo", "description": "demo", "content": "# Demo"})
                        self.assertTrue((await r_sk.json())["ok"])
                        r_sk_del = await client.delete("/api/skills/web-demo")
                        self.assertTrue((await r_sk_del.json())["ok"])

                        r_git = await client.get(f"/api/project/git?path={ROOT}")
                        self.assertEqual(r_git.status, 200)
                finally:
                    config_store.PI_AGENT_DIR = orig_agent
                    config_store.PIX_CONFIG_FILE = orig_cfg
                    config_store.PIX_DIR = orig_pix

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
