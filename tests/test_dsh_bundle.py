"""Isolated installed-package fixtures; never install or execute user packages."""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import dsh_bundle
import dsh_sidecar as sidecar
from plugin_inventory import sidecar_item


class BundleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.mods = self.root / 'node_modules'
        self.enterContext(patch.object(sidecar, 'runtime_dir', return_value=self.root))
        self.enterContext(patch.object(sidecar, 'dsh_home_dir', return_value=self.root / 'home'))
        self.enterContext(patch.object(sidecar, '_disable_conflicting_ai_drafts', return_value=[]))
        self.enterContext(patch.multiple(sidecar.config_store, PIX_DIR=self.root, PI_AGENT_DIR=self.root / 'agent'))

    def pkg(self, name, *, yaml='', deps=None, host='', client='', config=None, version='1.0.0', folder=None):
        base = (folder or self.mods) / name
        base.mkdir(parents=True, exist_ok=True)
        data = dict(name=name, version=version, type='module', dependencies=deps or {}, dsh=config or {})
        if yaml:
            data['dsh']['bundle'] = {'patch': './cordis.patch.yml'}
            (base / 'cordis.patch.yml').write_text(yaml, encoding='utf8')
        if host:
            data['main'] = 'index.js'
            (base / 'index.js').write_text(host, encoding='utf8')
        if client:
            data['exports'] = {'./client': './client.js'}
            (base / 'client.js').write_text(client, encoding='utf8')
        (base / 'package.json').write_text(json.dumps(data), encoding='utf8')
        return base

    def root_record(self, name='suite'):
        return dict(sidecar.inspect_installed_pkg(name, rt_dir=self.root), installed_at=1, enabled=True)

    def plan(self):
        return dsh_bundle.expand_record(self.root_record(), self.root)

    def test_unsafe_patch_cannot_activate_root(self):
        for row in ['{id: a, name: suite, disabled: !!js "1"}',
                    '{id: a, name: suite, config: {foo: &a x, bar: *a}}',
                    '{id: a, name: suite, config: {prototype: 1}}',
                    '{id: a, name: suite, disabled: "false"}',
                    '{id: a, name: suite, name: other}',
                    '{id: a, name: suite}, {id: a, name: suite}',
                    '{id: a, name: ../anything}', '{id: a, name: undeclared}']:
            with self.subTest(row=row):
                self.pkg('suite', yaml='- insert: [' + row + ']', host='throw Error("must not run")')
                plan = self.plan()
                self.assertFalse(plan['has_host'])
                self.assertTrue(plan['bundle_entries'][0]['error'])

    def test_self_insert_is_not_loaded_twice(self):
        self.pkg('suite', yaml='- insert:\n    - id: pet\n      name: suite # self\n      config: {size: 2}',
                 host='export function apply() {}', client='// client')
        plan = self.plan()
        self.assertNotIn('bundle_entries', plan)
        self.assertTrue(plan['has_host'] and plan['has_client'])
        self.assertEqual(plan['config'], {'size': 2})

    def test_removing_an_independent_registration_keeps_hoisted_bundle_dependency(self):
        self.pkg('suite', deps={'leaf': '^1'}, yaml='- insert: [{id: view, name: leaf}]')
        leaf = self.pkg('leaf', host='export function apply() {}')
        sidecar._save_installed_packages([self.root_record(), self.root_record('leaf')])
        self.assertTrue(sidecar.uninstall_installed_package('leaf'))
        self.assertTrue(leaf.exists())
        self.assertEqual([p['id'] for p in sidecar.list_installed_packages()], ['suite'])
        self.assertEqual(self.plan()['bundle_entries'][0]['package_path'], 'leaf')

    def test_nested_hoisted_cycle_and_version_mismatch(self):
        base = self.pkg('suite', yaml='- insert: [{id: nest, name: middle}]', deps={'middle': '^1'})
        self.pkg('middle', folder=base / 'node_modules', deps={'suite': '1', 'leaf': '^2', 'missing': '1'},
                 yaml='- insert: [{id: a, name: suite}, {id: b, name: leaf}, {id: c, name: missing}]')
        self.pkg('leaf', host='// incompatible')
        errors = [item['error'] for item in self.plan()['bundle_entries']]
        self.assertIn('循环', errors[0])
        self.assertIn('需要 ^2', errors[1])
        self.assertIn('缺少本地依赖', errors[2])
        self.pkg('leaf', version='2.1.0', host='// valid')
        leaf = self.plan()['bundle_entries'][1]
        self.assertEqual((leaf['entry_id'], leaf['package_path']), ('nest:b', 'leaf'))

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    async def test_installed_bundle_end_to_end(self):
        base = self.pkg('suite', deps={'@org/provider': '^1', 'consumer': '1.0.0'}, yaml='''
- insert:
    - {id: view, name: consumer}
    - {id: service, name: '@org/provider', config: {number: 42, other: not-public}}
    - {id: not-loaded, name: skipped, disabled: true}
''')
        provider = self.pkg('@org/provider', folder=base / 'node_modules', client='// service-ui', host='''
            export function apply(ctx, cfg) { ctx.provide('answer', { n: cfg.number }) }
        ''')
        self.pkg('consumer', config={'client': {'inject': ['@org/provider']}}, client='// consumer-ui', host='''
            export const inject = ['answer']
            export function apply(ctx) {
                ctx.commands.register({name:'answer', handler: () => ctx.answer.n})
                ctx.webServer.register({kind:'exact', path:'/demo-number', handler: (_,res) => res.end(String(ctx.answer.n))})
            }
        ''')
        sidecar._save_installed_packages([self.root_record()])
        app = web.Application()
        mgr = sidecar.register_dsh_sidecar(app)
        async with TestClient(TestServer(app)) as client:
            async def status():
                data = await (await client.get('/api/dsh-runtime/status')).json()
                self.assertNotIn('not-public', json.dumps(data))
                self.assertEqual(len(data['plugins']), 1)
                return data['plugins'][0]

            parent = await status()
            self.assertEqual(parent['runtime_status'], 'running', parent)
            self.assertTrue(parent['has_host'] and parent['has_client'])
            self.assertIsNone(parent['client_url'])
            view, service, skipped = parent['bundle_entries']
            self.assertEqual(view['requires'], ['answer'])
            self.assertEqual(service['provides'], ['answer'])
            self.assertEqual(skipped['runtime_status'], 'disabled')
            self.assertEqual(view['client_inject'], ['@org/provider'])
            self.assertEqual(await (await client.get('/demo-number')).text(), '42')
            self.assertEqual((await mgr.run_command('answer'))['result'], 42)
            self.assertEqual(await (await client.get(service['client_url'])).text(), '// service-ui')
            self.assertEqual((await client.get('/dsh-runtime/client/suite')).status, 404)
            async def report(entry):
                return await client.post('/api/dsh-runtime/client-state', json={
                    'id': entry['id'], 'client_revision': entry['client_revision'], 'status': 'mounted'})
            self.assertEqual((await report(view)).status, 200)
            self.assertEqual((await status())['client_state'], 'unknown')
            self.assertEqual((await report(service)).status, 200)
            self.assertEqual(sidecar_item(await status())['state'], 'mounted')
            await sidecar.toggle_and_reload(mgr, 'suite', False)
            self.assertFalse(mgr.match_route('/demo-number'))
            self.assertFalse(mgr.snapshot()['commands'])
            self.assertEqual((await client.get(view['client_url'])).status, 404)
            await sidecar.toggle_and_reload(mgr, 'suite', True)
            self.assertEqual((await report(view)).status, 409)
            self.assertEqual((await status())['client_state'], 'unknown')
            shutil.rmtree(provider)
            await mgr.reload()
            parent = await status()
            self.assertEqual(parent['bundle_entries'][0]['runtime_status'], 'blocked')
            self.assertIn('service:answer', parent['missing_capabilities'])
            self.assertFalse(mgr.match_route('/demo-number'))
            self.assertNotIn('bundle_entries', sidecar.list_installed_packages()[0])
        self.assertFalse(mgr._plan_file.exists())
