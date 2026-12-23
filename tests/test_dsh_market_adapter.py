"""Opt-in upstream Electron acceptance: PIX_TEST_DSH_MARKET_UPSTREAM=1."""
import asyncio
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import dsh_market_adapter as adapter
import dsh_market_discovery as discovery
import dsh_sidecar
from plugin_inventory import PluginInventory


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(dsh_sidecar, 'runtime_dir', return_value=self.root))
        self.enterContext(patch.object(discovery, 'fetch_dsh_community_index', return_value=[{
            'npm_name': 'pix-fixture', 'title': 'Fixture Demo', 'version': '1.2.3',
            'description': '测试检索内容', 'catalog_labels': ['测试'],
        }]))
        self.market, self.registry = Mock(), Mock()
        self.market.list_market_plugins.return_value = []
        self.registry.list_plugins.return_value = [{'id': 'pix-port', 'name': 'Pix Port', 'enabled': True}]
        self.app = web.Application()
        self.host = dsh_sidecar.register_dsh_sidecar(self.app)
        self.inventory = PluginInventory(self.market, self.registry, self.host)
        self.bridge = adapter.MarketBridge(self.inventory)
        self.app.router.add_get('/api/plugins/inventory', self.inventory.handle)
        self.app.router.add_post('/api/plugins/manage', self.inventory.manage)
        self.app.router.add_post('/api/plugins/preflight', self.inventory.preflight)
        self.app.router.add_post('/api/plugins/market-data', self.bridge.handle)
        self.client = TestClient(TestServer(self.app))
        self.addAsyncCleanup(self.client.close)

    async def test_reject_unknown_version_corruption_and_legacy_install(self):
        with patch.object(adapter.source, '_download_with_deadline', return_value=b'bad') as fetch:
            with self.assertRaisesRegex(ValueError, '仅适配'):
                dsh_sidecar.install_npm_package(adapter.PACKAGE, version='9.9.9')
            fetch.assert_not_called()
            with self.assertRaisesRegex(ValueError, '摘要'):
                dsh_sidecar.install_npm_package(adapter.PACKAGE)
            self.assertFalse(adapter.client_path().exists())
            self.assertFalse(dsh_sidecar.list_installed_packages())
            dsh_sidecar._save_installed_packages([{'id': adapter.PACKAGE, 'enabled': False}])
            with self.assertRaisesRegex(ValueError, '旧包'):
                dsh_sidecar.install_npm_package(adapter.PACKAGE)
            self.assertEqual(fetch.call_count, 1)

    async def test_catalog_search_and_inventory_use_separate_identities(self):
        cards = await self.bridge.dispatch('plugins', {})
        self.assertIn('pix-fixture', [p['id'] for p in cards])
        for term in ('检索', 'fixture', 'PIX-FIXTURE'):
            hits = await self.bridge.dispatch('search', {'query': term, 'options': {'tags': ['测试']}})
            self.assertEqual([r['plugin']['id'] for r in hits], ['pix-fixture'])
        self.assertEqual(discovery.fetch_dsh_community_index.call_count, 1)
        installed = await self.bridge.dispatch('installed', {})
        self.assertEqual(installed[0]['key'], 'web:pix-port')
        self.assertEqual(installed[0]['pluginId'], 'web:pix-port')

    async def test_offline_catalog_and_preflight_are_read_only(self):
        discovery.fetch_dsh_community_index.side_effect = TimeoutError()
        cards = await self.bridge.catalog()
        self.assertIn('社区目录暂不可用', cards[0]['catalogLabel'])
        self.assertIn(adapter.PACKAGE, {row['id'] for row in cards})
        await self.client.start_server()
        for spec in ('@dsh-market/plugin@9.9.9', 'dsh plugin add x;bad'):
            result = await self.client.post('/api/plugins/preflight', json={'reference': spec})
            self.assertEqual(result.status, 400)
        with patch.object(discovery, 'fetch_npm_manifest', return_value={
                'name': 'demo', 'version': '1.0.0', 'main': 'lib/main.js',
                'dsh': {'bundle': {'patch': 'cordis.patch.yml'}}}):
            result = await self.client.post('/api/plugins/preflight', json={'reference': 'dsh plugin add demo'})
        self.assertEqual(result.status, 200)
        self.assertEqual((await result.json())['version'], '1.0.0')
        self.assertFalse(dsh_sidecar.list_installed_packages())

    async def test_inactive_and_mutations_rejected(self):
        await self.client.start_server()
        async def request(method):
            r = await self.client.post('/api/plugins/market-data', json={'method': method})
            self.assertEqual(r.status, 400)
        await request('plugins')
        dsh_sidecar._save_installed_packages([{'id': adapter.PACKAGE, 'adapter': adapter.ADAPTER, 'enabled': True}])
        for method in ['install', 'ai:install', 'uninstall', 'profile:update', 'builds:approve', 'gh:token']:
            await request(method)
        discovery.fetch_dsh_community_index.assert_not_called()
        adapter.client_path().write_bytes(b'not the original')
        r = await self.client.get('/dsh-runtime/client/' + adapter.PACKAGE)
        self.assertEqual(r.status, 409)

    @unittest.skipUnless(os.getenv('PIX_TEST_DSH_MARKET_UPSTREAM') == '1', 'requires npm download and Electron')
    async def test_real_market_client(self):
        ui = ROOT / 'web-ui'
        electron = ROOT / 'desktop-electron/node_modules/electron/dist/electron.exe'
        bundle = self.root / 'ui.js'
        await asyncio.to_thread(subprocess.run, [str(ui / 'node_modules/@esbuild/win32-x64/esbuild.exe'),
            'tests/dsh-market-fixture.tsx', '--bundle', '--jsx=automatic', f'--outfile={bundle}'],
            cwd=ui, check=True, timeout=30)

        async def index(req):
            if req.path == '/ui.js':
                return web.FileResponse(bundle)
            return web.Response(text='<meta charset="utf-8"><div id="root"></div><script src="/ui.js"></script>',
                                content_type='text/html')
        self.app.router.add_get('/', index)
        self.app.router.add_get('/ui.js', index)
        await self.client.start_server()
        base = '/api/plugins/'
        ref = adapter.PACKAGE + '@' + adapter.VERSION
        plan = await (await self.client.post(base + 'preflight', json={'reference': ref})).json()
        self.assertEqual(plan['adapter'], adapter.ADAPTER)
        self.assertFalse(adapter.client_path().exists())
        result = await self.client.post(base + 'manage', json={'op': 'install', 'package': adapter.PACKAGE,
            'profile': 'web', 'version': adapter.VERSION})
        self.assertEqual(result.status, 200, await result.text())
        self.assertFalse(self.host.running)
        self.assertFalse((self.root / 'node_modules').exists())
        env = dict(os.environ, PIX_MARKET_ORIGIN=str(self.client.make_url('/')), PIX_MARKET_PROFILE=str(self.root))
        env.pop('ELECTRON_RUN_AS_NODE', None)
        proc = await asyncio.to_thread(subprocess.run, [str(electron), str(ui / 'tests/dsh-market-electron.cjs')],
            env=env, capture_output=True, text=True, encoding='utf8', errors='replace', timeout=35)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn('DSH Market passed', proc.stdout)
        self.assertEqual(len(dsh_sidecar.list_installed_packages()), 1)
        item = (await self.inventory.snapshot())['items'][-1]
        self.assertEqual(item['client_state'], 'mounted')
        self.assertEqual(item['source'], 'dsh-adapter')
        for op, data in [('toggle', {'enabled': False}), ('toggle', {'enabled': True}), ('uninstall', {})]:
            result = await self.client.post(base + 'manage', json={'op': op, 'key': item['key'], **data})
            self.assertEqual(result.status, 200, await result.text())
        self.assertFalse(adapter.client_path().exists())
        self.assertFalse(dsh_sidecar.list_installed_packages())
