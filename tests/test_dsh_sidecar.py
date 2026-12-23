"""Unit & integration tests for Scheme B DSH Node Sidecar runtime & transparent proxy."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import config_store  # noqa: E402
import dsh_plugin_command  # noqa: E402
import dsh_sidecar  # noqa: E402
import pix_web_server  # noqa: E402


def _write_fake_dsh_plugin(rt_dir: Path, pkg_name: str = "dsh-demo-fixture") -> dict:
    pkg_dir = rt_dir / "node_modules" / pkg_name
    (pkg_dir / "lib").mkdir(parents=True, exist_ok=True)
    (pkg_dir / "package.json").write_text(json.dumps({
        "name": pkg_name,
        "version": "1.2.3",
        "type": "module",
        "description": "Fixture DSH plugin",
        "main": "lib/index.js",
        "exports": {".": "./lib/index.js", "./client": "./lib/client.js"},
    }), encoding="utf-8")
    (pkg_dir / "lib" / "index.js").write_text(
        "import z from '@deepseek-ai/schemastery';\n"
        "import { resolveDshHome } from '@deepseek-ai/dsh-home-paths';\n"
        "import { credentialRef } from '@deepseek-ai/dsh-credentials';\n"
        "import { BlockAssembler } from '@deepseek-ai/dsh-llm';\n"
        "export const name = 'demo';\n"
        "export function apply(ctx) {\n"
        "  let lastEvent = null;\n"
        "  const schema = z.object({ opacity: z.number().default(1) });\n"
        "  ctx.on('session/event', (ev) => { lastEvent = ev; });\n"
        "  ctx.effect(() => ctx.commands.register({\n"
        "    name: 'demo-ping',\n"
        "    description: 'ping',\n"
        "    handler: ({ rawInput }) => ({ ok: true, echo: rawInput }),\n"
        "  }));\n"
        "  ctx.effect(() => ctx.webServer.register({\n"
        "    kind: 'prefix',\n"
        "    path: '/demo-plugin-api',\n"
        "    handler: async (req, res) => {\n"
        "      const asm = new BlockAssembler(); asm.push({ type: 'text', text: 'hi' });\n"
        "      res.writeHead(200, { 'Content-Type': 'application/json' });\n"
        "      res.end(JSON.stringify({\n"
        "        ok: true, method: req.method, home: resolveDshHome(),\n"
        "        cred: credentialRef('demo'), blocks: asm.blocks(),\n"
        "        hasSchema: Boolean(schema), lastEvent,\n"
        "      }));\n"
        "    },\n"
        "  }));\n"
        "}\n",
        encoding="utf-8",
    )
    (pkg_dir / "lib" / "client.js").write_text(
        "window.__ModuleLoader__.load({ id: 'dsh-demo-fixture', factory: () => ({ apply() {} }) });\n",
        encoding="utf-8",
    )
    info = dsh_sidecar.inspect_installed_pkg(pkg_name, rt_dir=rt_dir)
    info["enabled"] = True
    info["installed_at"] = 1.0
    dsh_sidecar._save_installed_packages([info])
    return info


class DshSidecarTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.pix_dir = self.root / ".pi" / "pix"
        self.agent_dir = self.root / ".pi" / "agent"
        self.rt_dir = self.pix_dir / "dsh-runtime"
        self.home_dir = self.pix_dir / "dsh-home"
        for d in (self.pix_dir, self.agent_dir, self.rt_dir, self.home_dir):
            d.mkdir(parents=True, exist_ok=True)
        self._patches = [
            patch.object(config_store, "PIX_DIR", self.pix_dir),
            patch.object(config_store, "PI_AGENT_DIR", self.agent_dir),
            patch.object(config_store, "PIX_CONFIG_FILE", self.pix_dir / "config.json"),
            patch.object(config_store, "IS_TEST_MODE", True, create=True),
            patch.dict("os.environ", {
                "PIX_DSH_RUNTIME_DIR": str(self.rt_dir),
                "PIX_DSH_HOME": str(self.home_dir),
            }),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def test_cli_plan_mode_supports_profile_web_add(self):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        manifest = {"name": "dsh-pet", "version": "0.4.9", "main": "lib/index.js",
                    "dsh": {"bundle": {"patch": "patch.yml"}}}
        with patch("dsh_market_discovery._fetch_json", return_value=manifest) as fetch, \
                patch.object(dsh_sidecar, "install_npm_package") as install, redirect_stdout(buf):
            rc = dsh_plugin_command.run_plugin_command(["plugin", "--profile", "web", "--plan", "--json", "add", "dsh-pet"])
        install.assert_not_called()
        self.assertEqual(fetch.call_args.args[0], "https://registry.npmjs.org/dsh-pet/latest")
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertEqual(out["status"], "ready")
        self.assertEqual(out["package_name"], "dsh-pet")
        self.assertEqual(out["profile"], "web")
        self.assertEqual(out["version"], "0.4.9")
        self.assertFalse(out["installed"])
        self.assertFalse(out["runtime_verified"])

    def test_sidecar_loads_plugin_proxies_routes_events_and_commands(self):
        if not shutil.which("node"):
            self.skipTest("node not available")
        _write_fake_dsh_plugin(self.rt_dir)

        async def _run():
            app = pix_web_server.create_web_app(plugins_root=self.root / "web_plugins")
            async with TestClient(TestServer(app)) as client:
                # Bootstrap starts sidecar on demand when enabled plugins exist
                r_boot = await client.get("/api/bootstrap")
                self.assertEqual(r_boot.status, 200)
                boot = await r_boot.json()
                rt = boot.get("dsh_runtime", {})
                self.assertTrue(rt.get("running"))
                self.assertEqual(rt["plugins"][0]["id"], "dsh-demo-fixture")
                self.assertEqual(rt["plugins"][0]["failures"], [])
                self.assertEqual(rt["plugins"][0]["runtime_status"], "running")
                self.assertEqual(rt["plugins"][0]["client_state"], "unknown")

                # Transparent reverse proxy GET & POST directly to plugin route
                r_get = await client.get("/demo-plugin-api/hello")
                self.assertEqual(r_get.status, 200)
                data = await r_get.json()
                self.assertTrue(data["ok"])
                self.assertEqual(data["method"], "GET")
                self.assertEqual(data["blocks"], [{"type": "text", "text": "hi"}])

                # Serve unmodified upstream client.js
                r_cli = await client.get("/dsh-runtime/client/dsh-demo-fixture")
                self.assertEqual(r_cli.status, 200)
                self.assertIn("__ModuleLoader__", await r_cli.text())

                # Execute plugin-registered slash command
                r_cmd = await client.post("/api/dsh-runtime/command", json={"name": "demo-ping", "rawInput": "world"})
                self.assertEqual(r_cmd.status, 200)
                self.assertEqual((await r_cmd.json())["result"], {"ok": True, "echo": "world"})

                # Disable plugin hot-unloads route
                r_tog = await client.post("/api/dsh-runtime/toggle", json={"id": "dsh-demo-fixture", "enabled": False})
                self.assertEqual(r_tog.status, 200)
                disabled = (await r_tog.json())["runtime"]
                self.assertEqual(disabled["routes"], [])
                self.assertEqual(disabled["commands"], [])
                self.assertEqual(disabled["plugins"][0]["runtime_status"], "stopped")

        asyncio.run(_run())


class DshRuntimeReliabilityTests(unittest.TestCase):
    """Cold-start regressions: route cache + instant client bundle + mount-state reporting."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.pix_dir = self.root / ".pi" / "pix"
        self.agent_dir = self.root / ".pi" / "agent"
        self.rt_dir = self.pix_dir / "dsh-runtime"
        self.home_dir = self.pix_dir / "dsh-home"
        for d in (self.pix_dir, self.agent_dir, self.rt_dir, self.home_dir):
            d.mkdir(parents=True, exist_ok=True)
        self._patches = [
            patch.object(config_store, "PIX_DIR", self.pix_dir),
            patch.object(config_store, "PI_AGENT_DIR", self.agent_dir),
            patch.object(config_store, "PIX_CONFIG_FILE", self.pix_dir / "config.json"),
            patch.object(config_store, "IS_TEST_MODE", True, create=True),
            patch.dict("os.environ", {
                "PIX_DSH_RUNTIME_DIR": str(self.rt_dir),
                "PIX_DSH_HOME": str(self.home_dir),
            }),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    @unittest.skipUnless(shutil.which("node"), "node not available")
    def test_real_host_reports_entry_and_apply_failures(self):
        pkg = _write_fake_dsh_plugin(self.rt_dir)
        lib = self.rt_dir / "node_modules" / pkg["id"] / "lib"
        (lib / "no-apply.js").write_text("export default function unrelated() {}", encoding="utf-8")
        (lib / "partial.js").write_text(
            "export const inject = {required: ['commands'], optional: ['optionalApi']};\n"
            "export async function apply(ctx) {\n"
            "  ctx.inject(['pendingTasks'], () => { throw Error('must not run until provided') });\n"
            "  ctx.commands.register({name:'pet'});\n"
            "  ctx.effect(async () => { throw Error('no icons') }, 'icons');\n"
            "  ctx.inject([], () => { throw Error('no actions') });\n"
            "}", encoding="utf-8",
        )
        packages = [
            dict(pkg, id="no-entry", host_entry="", client_entry="", has_host=False, has_client=False),
            dict(pkg, id="only-client", host_entry="", has_host=False),
            dict(pkg, id="no-apply", host_entry="lib/no-apply.js"),
            dict(pkg, id="partial", host_entry="lib/partial.js"),
            dict(pkg, id="error", host_entry="lib/missing.js"),
        ]
        dsh_sidecar._save_installed_packages(packages)

        async def _run():
            manager = dsh_sidecar.DshSidecarManager()
            try:
                self.assertTrue(await manager.ensure_started())
                plugins = {p["id"]: p for p in manager.snapshot()["plugins"]}
                self.assertEqual(plugins["no-entry"]["runtime_status"], "unsupported")
                self.assertEqual(plugins["only-client"]["runtime_status"], "client-only")
                self.assertEqual(plugins["no-apply"]["runtime_status"], "unsupported")
                self.assertIn("host:apply", plugins["no-apply"]["missing_capabilities"])
                self.assertEqual(plugins["partial"]["runtime_status"], "partial")
                self.assertEqual(len(plugins["partial"]["failures"]), 3)
                self.assertEqual(plugins["partial"]["missing_capabilities"], ["service:pendingTasks"])
                self.assertEqual(plugins["error"]["runtime_status"], "error")
                # Process is alive but has not loaded this newly installed plugin.
                dsh_sidecar._save_installed_packages([pkg])
                self.assertEqual(manager.snapshot()["plugins"][0]["runtime_status"], "unknown")
            finally:
                await manager.stop()
        asyncio.run(_run())

    def test_partial_report_is_bound_to_one_enabled_installation(self):
        pkg = _write_fake_dsh_plugin(self.rt_dir)

        async def _run():
            app = dsh_sidecar.web.Application()
            manager = dsh_sidecar.register_dsh_sidecar(app)
            endpoint = "/api/dsh-runtime/client-state"
            async with TestClient(TestServer(app)) as client:
                revision = manager.snapshot()["plugins"][0]["client_revision"]
                report = dict(id=pkg["id"], status="partial", error="unknown slot", client_revision=revision,
                              missing_capabilities=["slot:sidebar.footer.action", None, 1, "slot:sidebar.footer.action"])
                self.assertEqual((await client.post(endpoint, json=report)).status, 200)
                p = manager.snapshot()["plugins"][0]
                self.assertEqual(p["client_state"], "partial")
                self.assertEqual(p["client_error"], "unknown slot")
                self.assertEqual(p["missing_capabilities"], ["slot:sidebar.footer.action"])
                for change in ({"installed_at": 2.0}, {"version": "2.0"}):
                    pkg.update(change)
                    dsh_sidecar._save_installed_packages([pkg])
                    p = manager.snapshot()["plugins"][0]
                    self.assertEqual(p["client_state"], "unknown")
                    self.assertEqual(p["missing_capabilities"], [])
                    self.assertEqual((await client.post(endpoint, json=report)).status, 409)
                    report["client_revision"] = p["client_revision"]
                    self.assertEqual((await client.post(endpoint, json=report)).status, 200)
                dsh_sidecar.toggle_installed_package(pkg["id"], False)
                self.assertEqual(manager.snapshot()["plugins"][0]["client_state"], "unknown")
                self.assertEqual((await client.post(endpoint, json=report)).status, 400)
                with patch.object(dsh_sidecar, "_disable_conflicting_ai_drafts"):
                    dsh_sidecar.toggle_installed_package(pkg["id"], True)
                self.assertEqual((await client.post(endpoint, json=report)).status, 409)
        with patch.object(dsh_sidecar.DshSidecarManager, "ensure_started", new=AsyncMock(return_value=False)):
            asyncio.run(_run())

    @unittest.skipUnless(shutil.which("node") and (ROOT / "web-ui/node_modules/esbuild").is_dir(),
                         "requires node and web-ui dependencies")
    def test_pet_overlay_survives_partial_client_apply_and_reloads_by_revision(self):
        import subprocess

        # Exercise the actual loader and slot registry without a browser or network access.
        script = r"""
        const assert = require('node:assert/strict');
        const out = require('esbuild').buildSync({
          stdin: { contents: `export * from './src/kernel/dshModuleLoader';
                              export {globalSlots} from './src/kernel/slots'`, resolveDir: process.cwd() },
          bundle: true, write: false, platform: 'node', packages: 'external', format: 'cjs',
        });
        const loader = {};
        new Function('module', 'require', out.outputFiles[0].text)(loader, require);
        const { globalSlots, syncDshRuntimePlugins: sync } = loader.exports;
        const reports = [];
        const plugin = { id:'pet', enabled:true, has_client:true, client_url:'/pet', client_revision:'a' };
        let disposed = 0;
        let factory = () => ({ async apply(ctx) {
          await Promise.resolve();
          ctx.slots.inject('shell.overlay', function* () {
            yield ctx.slots.register({name:'shell.overlay', id:'pet'}, () => null);
            yield () => disposed++;
          });
          ctx.slots.inject('settings.section', () => () => disposed++);
        }});
        global.window = {setTimeout, clearTimeout, location:{origin:''}};
        global.document = {createElement: () => ({ remove() {} }), head:{
          appendChild() { window.__ModuleLoader__.load({id:'pet', factory}) }
        }};
        global.fetch = async (_, opts) => reports.push(JSON.parse(opts.body));
        (async () => {
          await sync([plugin], {});
          assert.equal(reports[0].status, 'mounted');
          assert.equal(globalSlots.entries('shell.overlay').length, 1);
          plugin.client_revision = 'b';
          factory = () => ({ inject: ['remote.commands','commandUi'], async apply(ctx) {
            ctx.slots.inject('shell.overlay', () => ctx.slots.register({ name:'shell.overlay' }, () => null));
            ctx.slots.inject('unknown.footer.action', () => {});
            ctx.effect(async () => { throw Error('bad icon') });
            ctx.slots.inject('settings.section', () => { throw Error('bad settings') });
            await Promise.resolve();
            throw Error('bad shortcut');
          }});
          await sync([plugin], {});
          assert.equal(disposed, 2);
          assert.equal(reports[1].status, 'partial');
          assert.equal(reports[1].client_revision, 'b');
          // A dotted name is a plugin-owned dynamic slot now, not a missing Pix surface.
          assert.deepEqual(reports[1].missing_capabilities, ['service:commandUi']);
          for (const message of ['bad icon','bad settings','bad shortcut']) assert.ok(reports[1].error.includes(message));
          assert.equal(globalSlots.entries('shell.overlay').length, 1);
          const removePix = globalSlots.register('pet', {name:'shell.overlay', id:'main'}, () => null);
          assert.equal(globalSlots.entries('shell.overlay').length, 2);
          await sync([], {});
          assert.deepEqual(globalSlots.entries('shell.overlay').map(s => s.pluginId), ['pet']);
          removePix();
          assert.equal(globalSlots.entries('shell.overlay').length, 0);
          factory = () => ({});
          await sync([plugin], {});
          assert.equal(reports[2].status, 'failed');
          assert.match(reports[2].error, /apply/);
        })().catch(err => { console.error(err); process.exitCode = 1 });
        """
        result = subprocess.run(["node", "-e", script], cwd=ROOT / "web-ui", capture_output=True,
                                encoding="utf-8", errors="replace", timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_pet_command_preserves_explicit_owner_and_session(self):
        from aiohttp import web
        from unittest.mock import AsyncMock, MagicMock

        async def run():
            app = web.Application()
            manager = dsh_sidecar.register_dsh_sidecar(app)
            transport = MagicMock()
            reply = transport.post.return_value.__aenter__.return_value
            reply.json = AsyncMock(return_value={'ok': True, 'result': {'text': 'fixture'}})
            with patch.object(manager, 'ensure_started', new=AsyncMock(return_value=True)), \
                 patch.object(manager, '_get_client', return_value=transport):
                async with TestClient(TestServer(app)) as client:
                    body = {'pluginId': 'dsh-pet', 'sessionId': 'opaque', 'name': 'pet', 'rawInput': 'blue fish'}
                    result = await (await client.post('/api/dsh-runtime/command', json=body)).json()
                    self.assertTrue(result['ok'])
                    self.assertEqual(transport.post.call_args.kwargs['json'], body)
        asyncio.run(run())

    def test_cached_routes_match_before_the_host_reports_health(self):
        cached = [{"kind": "prefix", "path": "/dsh-pet-7340", "pluginId": "dsh-pet"}]
        with patch.object(dsh_sidecar, "_load_cached_routes", return_value=cached):
            manager = dsh_sidecar.DshSidecarManager()
        self.assertFalse(manager.running)
        self.assertTrue(manager.match_route("/dsh-pet-7340/config"))
        self.assertTrue(manager.match_route("/dsh-pet-7340"))
        self.assertFalse(manager.match_route("/dsh-pet-7340x"))
        self.assertFalse(manager.match_route("/other"))

    def test_route_cache_round_trip_drops_invalid_entries(self):
        dsh_sidecar._save_cached_routes([
            {"kind": "prefix", "path": "/demo-plugin-api", "pluginId": "demo"},
        ])
        self.assertEqual(dsh_sidecar._load_cached_routes(), [
            {"kind": "prefix", "path": "/demo-plugin-api", "pluginId": "demo"},
        ])
        dsh_sidecar._save_cached_routes([{"kind": "prefix", "path": "javascript:bad", "pluginId": "x"}])
        self.assertEqual(dsh_sidecar._load_cached_routes(), [])

    def test_client_bundle_is_served_from_disk_without_waiting_for_the_host(self):
        _write_fake_dsh_plugin(self.rt_dir)

        async def _run():
            app = pix_web_server.create_web_app(plugins_root=self.root / "web_plugins")
            async with TestClient(TestServer(app)) as client:
                with patch.object(dsh_sidecar.DshSidecarManager, "ensure_started",
                                  new=AsyncMock(side_effect=AssertionError("must not wait for the host"))):
                    r = await client.get("/dsh-runtime/client/dsh-demo-fixture")
                self.assertEqual(r.status, 200)
                self.assertIn("__ModuleLoader__", await r.text())
        asyncio.run(_run())

    def test_client_state_report_is_reflected_in_status(self):
        _write_fake_dsh_plugin(self.rt_dir)

        async def _run():
            app = pix_web_server.create_web_app(plugins_root=self.root / "web_plugins")
            async with TestClient(TestServer(app)) as client:
                bad = await client.post("/api/dsh-runtime/client-state", json={"id": "nope", "status": "mounted"})
                self.assertEqual(bad.status, 400)
                ok = await client.post("/api/dsh-runtime/client-state", json={
                    "id": "dsh-demo-fixture", "status": "failed", "error": "boom",
                })
                self.assertEqual(ok.status, 200)
                status = await (await client.get("/api/dsh-runtime/status")).json()
                plugin = next(p for p in status["plugins"] if p["id"] == "dsh-demo-fixture")
                self.assertEqual(plugin["client_state"], "failed")
                self.assertEqual(plugin["client_error"], "boom")
        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
