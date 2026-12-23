"""Local inventory, scoped management and discovery faults; no real plugin installs."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import dsh_market_discovery as discovery
import dsh_web_market
import dsh_sidecar
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from bridge_services import PHONE, FEISHU
from plugin_inventory import PluginInventory, sidecar_item


class InventoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_source_scoped_ids_and_no_payloads(self):
        market, registry, sidecar = Mock(), Mock(), Mock()
        market.list_market_plugins.return_value = [
            dict(id='dsh-market', source_type='dsh-market', installed=True, enabled=True,
                 npm_name=discovery.LEGACY_MARKET, payload={'skill_md': 'not public'}),
            dict(id='other', source_type='pix-lan', installed=False),
        ]
        registry.list_plugins.return_value = [dict(id='dsh-market', enabled=False, rev='a',
            adapted_from={'npm': discovery.COMMUNITY_MARKET, 'raw': 'not public'})]
        sidecar.inspect_runtime = AsyncMock()
        sidecar.inspect_runtime.return_value = dict(running=True, port=5, plugins=[
            dict(id='dsh-market', npm_name=discovery.COMMUNITY_MARKET, enabled=True, has_host=True,
                 runtime_status='running', has_client=True, client_state='mounted', config={'x': 'not public'})])
        result = await PluginInventory(market, registry, sidecar).snapshot()
        self.assertEqual(result['total'], 3)
        replacement, adapted, original = result['items']
        self.assertEqual(len({i['key'] for i in result['items']}), 3)
        self.assertNotIn('not public', str(result))
        self.assertEqual(replacement['source'], 'pix-replacement')
        self.assertEqual(replacement['npm_name'], '')
        self.assertEqual(adapted['source'], 'pix-adapted')
        self.assertEqual(adapted['state'], 'disabled')
        self.assertEqual(original['state'], 'partial')
        self.assertIn('DSH Profile 管理', original['missing_capabilities'])
        market.list_market_plugins.assert_called_once_with(source_filter='installed')
        sidecar.ensure_started.assert_not_called()

    def test_process_is_not_plugin_or_client_health(self):
        def state(**changes):
            return sidecar_item({'id': 'fixture', 'enabled': True, 'has_host': True,
                                 'has_client': True, 'runtime_status': 'running', **changes})
        self.assertEqual(state()['state'], 'unknown')
        self.assertEqual(state(client_state='failed')['state'], 'failed')
        self.assertEqual(state(client_state='partial')['state'], 'partial')
        self.assertEqual(state(client_state='mounted', runtime_status='error')['state'], 'failed')
        self.assertEqual(state(client_state='mounted', runtime_status='unknown')['state'], 'unknown')
        self.assertEqual(state(client_state='mounted')['compatibility'], 'unverified')
        self.assertEqual(state(has_client=False)['state'], 'running')
        self.assertEqual(state(has_host=False, has_client=False)['state'], 'unsupported')
        self.assertEqual(state(enabled=False, runtime_status='error')['state'], 'disabled')

    async def test_obsolete_alias_offers_two_distinct_unverified_sources(self):
        with patch.object(discovery, 'fetch_npm_manifest') as npm, \
             patch.object(discovery, 'fetch_dsh_community_index', side_effect=TimeoutError):
            result = await dsh_web_market.search_online(discovery.LEGACY_MARKET)
        npm.assert_not_called()
        self.assertEqual(result['warnings'], ['legacy_market', 'catalog_failed'])
        self.assertEqual([r['npm_name'] for r in result['items']],
                         [discovery.COMMUNITY_MARKET, discovery.OFFICIAL_MARKET])
        self.assertEqual([r['compatibility'] for r in result['items']], ['limited_adapter', 'needs_adaptation'])
        for row in result['items']:
            self.assertEqual(row['origin'], 'curated')
            self.assertTrue(row['missing_capabilities'])

    async def test_failed_sources_not_silent_empty_success(self):
        with patch.object(discovery, 'fetch_npm_manifest', side_effect=HTTPError('', 404, '', {}, None)), \
             patch.object(discovery, 'fetch_dsh_community_index', side_effect=ValueError):
            result = await dsh_web_market.search_online('@example/missing')
        self.assertEqual(result, {'ok': False, 'items': [], 'warnings': ['npm_not_found', 'catalog_failed']})


class ManageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(dsh_sidecar, 'runtime_dir', return_value=Path(tmp)))
        self.install = self.enterContext(patch.object(dsh_sidecar, 'install_npm_package',
                                                      return_value={'ok': True, 'installed': True}))
        self.market, self.registry, self.bridges = Mock(), Mock(), Mock()
        self.market.list_market_plugins.return_value = []
        self.registry.list_plugins.return_value = []
        self.bridges.control = AsyncMock()
        app = web.Application()
        self.sidecar = dsh_sidecar.register_dsh_sidecar(app)
        self.sidecar.ensure_started = AsyncMock()
        self.sidecar.reload = AsyncMock(return_value={'running': True})
        inventory = PluginInventory(self.market, self.registry, self.sidecar, self.bridges)
        app.router.add_post('/api/plugins/manage', inventory.manage)
        self.client = TestClient(TestServer(app))
        self.addAsyncCleanup(self.client.close)
        await self.client.start_server()

    async def manage(self, status=200, **body):
        response = await self.client.post('/api/plugins/manage', json=body)
        result = await response.json()
        self.assertEqual(response.status, status, result)
        if status == 200:
            self.assertEqual(result, {'ok': True})
        else:
            self.assertTrue(result.get('error'))

    async def test_web_scoped_toggle_builtin_and_stale_version(self):
        self.registry.list_plugins.return_value = [dict(id='same', builtin=True), dict(id='mine', version='1')]
        await self.manage(403, op='uninstall', key='web:same')
        await self.manage(409, op='uninstall', key='web:mine', version='2')
        await self.manage(404, op='uninstall', key='dsh-sidecar:same')
        await self.manage(404, op='uninstall', key='market:same')
        self.registry.uninstall.assert_not_called()
        await self.manage(op='toggle', key='web:same', enabled=False)
        self.registry.set_enabled.assert_called_once_with('same', False)
        self.registry.uninstall.return_value = True, 'removed'
        await self.manage(op='uninstall', key='web:mine', version='1')
        self.registry.uninstall.assert_called_once_with('mine')
        self.sidecar.reload.assert_not_awaited()

    async def test_market_sources_and_bridge_cleanup(self):
        self.market.list_market_plugins.return_value = [
            dict(id='old', source_type='dsh-market', installed=True),
            dict(id='missing', source_type='pix-lan', installed=False),
            dict(id='lan', source_type='pix-lan', installed=True),
            *(dict(id=pid, source_type='pix-native', installed=True) for pid in (PHONE, FEISHU)),
        ]
        await self.manage(403, op='uninstall', key='market:old')
        await self.manage(404, op='uninstall', key='market:missing')
        await self.manage(403, op='toggle', key='market:lan', enabled=True)
        self.market.uninstall_plugin.assert_not_called()
        self.market.uninstall_plugin.return_value = False, 'failed'
        await self.manage(400, op='uninstall', key='market:' + PHONE)
        self.market.uninstall_plugin.return_value = True, 'removed'
        await self.manage(op='uninstall', key='market:lan')
        self.bridges.control.assert_not_awaited()
        for pid in (PHONE, FEISHU):
            await self.manage(op='uninstall', key='market:' + pid)
            self.bridges.control.assert_awaited_with({'plugin': pid, 'start': False})

    async def test_sidecar_uses_only_installed_id_and_serializes_through_reload(self):
        dsh_sidecar._save_installed_packages([dict(id='@scope/demo', npm_name='alias', enabled=True)])
        await self.manage(404, op='uninstall', key='dsh-sidecar:alias')
        await self.manage(op='toggle', key='dsh-sidecar:@scope/demo', enabled=False)
        self.assertFalse(dsh_sidecar.list_installed_packages()[0]['enabled'])
        entered, release = asyncio.Event(), asyncio.Event()

        async def reload():
            entered.set()
            await release.wait()
            return {}

        self.sidecar.reload.side_effect = reload
        first = asyncio.create_task(self.manage(op='uninstall', key='dsh-sidecar:@scope/demo'))
        await asyncio.wait_for(entered.wait(), 5)
        second = asyncio.create_task(self.manage(404, op='toggle', key='dsh-sidecar:@scope/demo', enabled=True))
        try:
            await asyncio.sleep(0.05)
            self.assertFalse(second.done())
        finally:
            release.set()
            await asyncio.gather(first, second)
        self.assertEqual(self.sidecar.reload.await_count, 2)
        self.assertEqual(dsh_sidecar.list_installed_packages(), [])

    async def test_install_routes_share_installer_and_reload(self):
        body = dict(package='@dsh-market/plugin', version='1.2.3', profile='web')
        await self.manage(op='install', **body)
        legacy = await self.client.post('/api/dsh-runtime/install', json=body)
        self.assertEqual(await legacy.json(), {'ok': True, 'installed': True, 'runtime': {'running': True}})
        self.assertEqual(self.install.call_count, 2)
        for args, kwargs in self.install.call_args_list:
            self.assertEqual(args, ('@dsh-market/plugin',))
            self.assertEqual(kwargs, dict(version='1.2.3', profile='web'))
        self.install.side_effect = RuntimeError('npm failed')
        await self.manage(400, op='install', **body)
        self.assertEqual(self.sidecar.reload.await_count, 2)

    async def test_legacy_sidecar_toggle_and_uninstall_keep_responses(self):
        dsh_sidecar._save_installed_packages([dict(id='demo', npm_name='demo', enabled=True)])
        response = await self.client.post('/api/dsh-runtime/toggle', json={'id': 'demo', 'enabled': False})
        self.assertEqual(await response.json(), {
            'ok': True, 'plugin': dict(id='demo', npm_name='demo', enabled=False), 'runtime': {'running': True},
        })
        response = await self.client.delete('/api/dsh-runtime/demo')
        self.assertEqual(await response.json(), {'ok': True, 'runtime': {'running': True}})
        response = await self.client.delete('/api/dsh-runtime/demo')
        self.assertEqual(response.status, 404)
        self.assertEqual(await response.json(), {'ok': False, 'error': '插件未安装'})
        self.assertEqual(self.sidecar.reload.await_count, 2)

    async def test_invalid_actions_never_mutate(self):
        for body in (dict(op='toggle', key='web:x'), dict(op='toggle', key='web:x', enabled='false'),
                     dict(op='uninstall', key='x'), dict(op='delete', key='web:x'),
                     dict(op='install', package='x', profile='cli'),
                     dict(op='install', package='x', profile='web', key='market:x')):
            await self.manage(400, **body)
        self.install.assert_not_called()
        self.registry.set_enabled.assert_not_called()
        self.sidecar.reload.assert_not_awaited()
