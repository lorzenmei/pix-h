"""pi CLI auto-update reminder (ported from Pix `_auto_check_pi_update` + `ui/pi_update.py`).

Covers the endpoints behind the status-bar badge and the update panel, plus the "dismiss" gate
that keeps a skipped version quiet across restarts.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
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
import pi_backend  # noqa: E402
import pix_web_server  # noqa: E402


class PiUpdateRoutesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        pix = self.base / ".pi" / "pix"
        agent = self.base / ".pi" / "agent"
        pix.mkdir(parents=True, exist_ok=True)
        agent.mkdir(parents=True, exist_ok=True)
        self._patches = [
            patch.object(config_store, "PIX_DIR", pix),
            patch.object(config_store, "PI_AGENT_DIR", agent),
            patch.object(config_store, "PIX_CONFIG_FILE", pix / "config.json"),
            patch.object(config_store, "IS_TEST_MODE", True, create=True),
            patch.object(pi_backend, 'resolve_pi_argv', return_value=None),
        ]
        for p in self._patches:
            p.start()
        self.pix, self.agent = pix, agent
        app = pix_web_server.create_web_app(plugins_root=self.base / "web_plugins")
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        for p in reversed(self._patches):
            p.stop()
        self.tmp.cleanup()

    def _cfg(self) -> dict:
        return config_store.load_pix_config()

    async def test_auto_check_reports_available_update(self):
        with patch.object(pi_backend, "pi_cli_version", return_value="1.6.0"), \
             patch.object(pi_backend, "npm_view_latest", return_value="1.7.0"):
            r = await self.client.get("/api/pi/update/check")
            self.assertEqual(r.status, 200)
            data = await r.json()
        self.assertEqual((data["local"], data["latest"]), ("1.6.0", "1.7.0"))
        self.assertTrue(data["needs_update"])
        self.assertFalse(data["dismissed"])
        self.assertEqual(r.headers.get("Cache-Control"), "no-store")

    async def test_up_to_date_and_disabled_switch(self):
        with patch.object(pi_backend, "pi_cli_version", return_value="1.7.0"), \
             patch.object(pi_backend, "npm_view_latest", return_value="1.7.0"):
            data = await (await self.client.get("/api/pi/update/check")).json()
        self.assertFalse(data["needs_update"])

        cfg = self._cfg()
        cfg["pi_update_check"] = False
        config_store.save_pix_config(cfg)
        r = await self.client.get("/api/pi/update/check")
        data = await r.json()
        self.assertTrue(data.get("skipped"))
        self.assertEqual(data.get("reason"), "disabled")
        # Manual checks ignore the auto-check switch (the Help menu must always answer).
        with patch.object(pi_backend, "pi_cli_version", return_value="1.6.0"), \
             patch.object(pi_backend, "npm_view_latest", return_value="1.7.0"):
            data = await (await self.client.get("/api/pi/update/check?manual=1")).json()
        self.assertTrue(data["needs_update"])

    async def test_custom_pi_path_skips_auto_update(self):
        cfg = self._cfg()
        cfg["pi_command"] = "D:/tools/pi.exe"
        config_store.save_pix_config(cfg)
        with patch.object(pi_backend, "pi_cli_version", return_value="1.6.0"):
            data = await (await self.client.get("/api/pi/update/check")).json()
        self.assertTrue(data.get("skipped"))
        self.assertEqual(data.get("reason"), "custom_path")
        r = await self.client.post("/api/pi/update/run", json={})
        self.assertEqual(r.status, 400)

    async def test_dismiss_silences_only_that_version(self):
        r = await self.client.post("/api/pi/update/dismiss", json={"version": "1.7.0"})
        self.assertEqual(r.status, 200)
        self.assertEqual(self._cfg().get("pi_cli_dismissed_version"), "1.7.0")
        with patch.object(pi_backend, "pi_cli_version", return_value="1.6.0"), \
             patch.object(pi_backend, "npm_view_latest", return_value="1.7.0"):
            data = await (await self.client.get("/api/pi/update/check")).json()
        self.assertTrue(data["dismissed"], "the status-bar badge must stay hidden for a skipped version")
        # A newer release re-surfaces.
        with patch.object(pi_backend, "pi_cli_version", return_value="1.6.0"), \
             patch.object(pi_backend, "npm_view_latest", return_value="1.8.0"):
            data = await (await self.client.get("/api/pi/update/check")).json()
        self.assertFalse(data["dismissed"])
        # Invalid versions are rejected instead of being persisted.
        r = await self.client.post("/api/pi/update/dismiss", json={"version": "../../etc"})
        self.assertEqual(r.status, 400)

    async def test_registry_selection_is_validated_and_persisted(self):
        r = await self.client.post("/api/pi/update/registry", json={"registry": "https://registry.npmmirror.com"})
        self.assertEqual(r.status, 200)
        self.assertEqual(self._cfg().get("npm_registry"), "https://registry.npmmirror.com")
        r = await self.client.post("/api/pi/update/registry", json={"registry": "file:///etc/passwd"})
        self.assertEqual(r.status, 400)
        # The chosen registry is what the check uses.
        seen: list[object] = []
        def fake_latest(timeout=6.0, registry=None):
            seen.append(registry)
            return "1.7.0"
        with patch.object(pi_backend, "pi_cli_version", return_value="1.6.0"), \
             patch.object(pi_backend, "npm_view_latest", side_effect=fake_latest):
            data = await (await self.client.get("/api/pi/update/check?registry=https://registry.npmmirror.com")).json()
        self.assertEqual(seen, ["https://registry.npmmirror.com"])
        self.assertEqual(data.get("registry"), "https://registry.npmmirror.com")

    async def test_version_picker_only_lists_stable_releases_in_numeric_order(self):
        with patch.object(pi_backend, 'npm_cli_argv', side_effect=lambda args: ['npm', *args]), \
             patch.object(pi_backend.subprocess, 'run') as run:
            run.return_value.stdout = json.dumps(['1.9.0', '1.10.0', '1.10.0', 'latest', '1.11.0-rc.1', None])
            res = await self.client.get('/api/pi/update/versions?registry=https://registry.npmjs.org/')
            self.assertEqual((await res.json())['versions'], ['1.10.0', '1.9.0'])
            self.assertIn('--json', run.call_args.args[0])
            run.reset_mock()
            res = await self.client.get('/api/pi/update/versions?registry=bad')
            self.assertEqual(res.status, 400)
            run.assert_not_called()

    async def test_rollback_requires_explicit_confirm_and_lower_exact_version(self):
        valid = dict(from_version='1.11.0', rollback_to='1.10.0', confirm=True)
        with patch.object(pi_backend, 'pi_cli_version', return_value='1.11.0'), \
             patch.object(asyncio, 'create_subprocess_exec') as launch:
            for change in [dict(rollback_to=x) for x in ['', None, 'latest', '1.10', '-g', '1.11.0',
                            '1.12.0', '1.1.0 & echo', '1.1.1-rc', '01.2.3']] + [dict(confirm=False),
                            dict(registry='https://example.test/ & echo')]:
                res = await self.client.post('/api/pi/update/run', json={**valid, **change})
                self.assertEqual(res.status, 400, change)
            res = await self.client.post('/api/pi/update/run', json={**valid, 'from_version': '1.12.0'})
            self.assertEqual(res.status, 409)
            launch.assert_not_called()

    async def test_parallel_install_refused_and_failed_rollback_does_not_dismiss(self):
        endpoint = '/api/pi/update/run'
        body = dict(from_version='1.11.0', rollback_to='1.10.0', confirm=True)
        started, release = asyncio.Event(), asyncio.Event()

        async def read(_size):
            started.set()
            await release.wait()
            return b''

        with patch.object(pi_backend, 'pi_cli_version', return_value='1.11.0'), \
             patch.object(pi_backend, 'npm_cli_argv', return_value=['npm']), \
             patch.object(asyncio, 'create_subprocess_exec', new_callable=AsyncMock) as launch:
            launch.return_value.stdout.read.side_effect = read
            launch.return_value.wait.return_value = 1
            request = asyncio.ensure_future(self.client.post(endpoint, json=body))
            try:
                await asyncio.wait_for(started.wait(), 4)
                other = await asyncio.wait_for(self.client.post(endpoint, json={}), 4)
                self.assertEqual(other.status, 409)
            finally:
                release.set()
            self.assertFalse((await (await request).json())['ok'])
            self.assertNotIn('pi_cli_dismissed_version', self._cfg())
            launch.assert_awaited_once()

    async def test_upgrade_pins_shown_version_and_cannot_bypass_rollback(self):
        body = dict(from_version='1.10.0', update_to='1.11.0')
        with patch.object(pi_backend, 'pi_cli_version', return_value='1.10.0'), \
             patch.object(pi_backend, 'npm_cli_argv', side_effect=lambda args: ['npm', *args]), \
             patch.object(asyncio, 'create_subprocess_exec', new_callable=AsyncMock) as launch:
            for version in ('1.10.0', '1.9.0', 'foo'):
                rejected = await self.client.post('/api/pi/update/run', json={**body, 'update_to': version})
                self.assertEqual(rejected.status, 409)
            launch.assert_not_called()
            launch.return_value.stdout.read.return_value = b''
            launch.return_value.wait.return_value = 0
            result = await (await self.client.post('/api/pi/update/run', json=body)).json()
            self.assertIn(pi_backend.PI_PACKAGE + '@1.11.0', launch.call_args.args)
            self.assertFalse(result['ok'])
            self.assertEqual(result['version'], '1.10.0')

    async def test_upgrade_then_rollback_and_verify_installed_version(self):
        import plugin_runtime
        endpoint = '/api/pi/update/run'
        body = dict(from_version='1.11.0', rollback_to='1.10.0', confirm=True,
                    registry='https://registry.npmjs.org/')
        with patch.object(pi_backend, 'pi_cli_version', side_effect=['1.10.0', '1.11.0', '1.11.0',
                         '1.11.0', '1.11.0', '1.11.0', '1.10.0']), \
             patch.object(pi_backend, 'npm_view_latest', return_value='1.11.0'), \
             patch.object(pi_backend, 'npm_cli_argv', side_effect=lambda args: ['npm', *args]), \
             patch.object(asyncio, 'create_subprocess_exec', new_callable=AsyncMock) as launch, \
             patch.object(plugin_runtime, '_INSTALLED_RESULT_CACHE', None), \
             patch.object(plugin_runtime, 'ensure_portable_plugins_installed') as reload_plugins:
            launch.return_value.stdout.read.return_value = b''
            launch.return_value.wait.return_value = 0
            self.assertTrue((await (await self.client.post(endpoint, json={})).json())['ok'])
            self.assertIn(pi_backend.PI_PACKAGE + '@latest', launch.call_args.args)
            snapshot = await (await self.client.get('/api/pi/update/check?manual=1')).json()
            self.assertEqual(snapshot['previous'], '1.10.0')
            self.assertFalse(snapshot['needs_update'])
            failed = await (await self.client.post(endpoint, json=body)).json()
            self.assertFalse(failed['ok'], 'npm exit 0 is insufficient if PATH still resolves to 1.11')
            self.assertNotIn('pi_cli_dismissed_version', self._cfg())
            result = await (await self.client.post(endpoint, json=body)).json()
            self.assertTrue(result['ok'])
            self.assertEqual(result['version'], '1.10.0')
            self.assertEqual(launch.call_args.args, ('npm', 'install', '-g', pi_backend.PI_PACKAGE + '@1.10.0',
                                                    '--registry', body['registry']))
            self.assertEqual(self._cfg()['pi_cli_dismissed_version'], '1.11.0')
            self.assertEqual(reload_plugins.call_count, 2)

    async def test_replaced_bundle_and_missing_lazy_provider_even_if_npm_succeeds(self):
        entry = self.base / 'dist/bundle/cli.js'
        chunks = entry.parent / 'chunks'
        chunks.mkdir(parents=True)
        entry.touch()
        manifest = self.base / 'package.json'
        manifest.write_text('{"version":"1.10.0"}')
        old = pi_backend.pi_bundle_stamp(entry)
        provider = chunks / 'openai-responses-B2B72AXS.js'
        (chunks / 'chunk-NNJPE6BD.js').write_text('import("./openai-responses-B2B72AXS.js")')
        provider.touch()
        with patch.object(pi_backend, 'resolve_pi_argv', return_value=['node', str(entry)]), \
             patch.object(pi_backend, 'pi_cli_version', return_value='1.11.0'), \
             patch.object(pi_backend, 'npm_view_latest', return_value='1.11.0'), \
             patch.object(pi_backend, 'npm_cli_argv', return_value=['npm']), \
             patch.object(asyncio, 'create_subprocess_exec', new_callable=AsyncMock) as launch:
            self.assertEqual(pi_backend.missing_pi_chunks(), [])
            manifest.write_text('{"version":"1.11.0"}')
            self.assertNotEqual(old, pi_backend.pi_bundle_stamp(entry))
            provider.unlink()
            launch.return_value.stdout.read.return_value = b''
            launch.return_value.wait.return_value = 0
            result = await (await self.client.post('/api/pi/update/run', json={})).json()
            self.assertFalse(result['ok'])
            self.assertIn(provider.name, result['error'])
            status = await (await self.client.get('/api/pi/update/check?manual=1')).json()
            self.assertEqual(status['missing_chunks'], [provider.name])

    async def test_needs_update_semantics(self):
        self.assertTrue(pi_backend.needs_update("1.6.0", "1.7.0"))
        self.assertTrue(pi_backend.needs_update("1.6.0", "1.10.0"), "numeric, not lexicographic")
        self.assertFalse(pi_backend.needs_update("1.7.0", "1.7.0"))
        self.assertFalse(pi_backend.needs_update(None, "1.7.0"))
        self.assertFalse(pi_backend.needs_update("1.6.0", None))


if __name__ == "__main__":
    unittest.main()
