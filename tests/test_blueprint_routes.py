"""Native Blueprint market and host integration, without Pi or a model provider."""
import asyncio
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

from aiohttp.test_utils import TestClient, TestServer
import config_store
from pix_web_server import create_web_app


class BlueprintRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def test_market_bootstrap_and_retirement_keep_legacy_data(self):
        base = Path(self.enterContext(TemporaryDirectory()))
        pix, agent, project, worktree = (base / name for name in ('pix', 'agent', 'project', 'worktree'))
        for folder in (pix, agent, project, worktree):
            folder.mkdir()
        self.enterContext(patch.dict(os.environ, {
            'PIX_SUPERAGENT_DIR': str(base / 'workers'), 'PIX_DSH_RUNTIME_DIR': str(base / 'dsh-runtime'),
        }))
        self.enterContext(patch.multiple(
            config_store, PIX_DIR=pix, PIX_CONFIG_FILE=pix / 'config.json',
            PI_AGENT_DIR=agent, SESSIONS_DIR=agent / 'sessions', SETTINGS_FILE=agent / 'settings.json',
            _PIX_CFG_CACHE=None,
        ))
        # A cold price cache would start a network thread that outlives the test server
        # and can trip the next suite's strict no-network guard.
        self.enterContext(patch('pricing.refresh_remote_prices_async', return_value=None))
        self.enterContext(patch('dsh_compat.list_dsh_adaptation_models', return_value=[]))
        self.enterContext(patch('dsh_compat.list_dsh_plugins', return_value=[]))
        self.enterContext(patch('dsh_web_plugins.WebPluginRegistry.ensure_builtins', return_value=[]))
        config_store.add_project(str(project))
        config_store.set_project_folders(str(project), [str(project), str(worktree)], str(worktree))
        legacy_db = pix / 'knowledge' / 'library.db'
        legacy_db.parent.mkdir()
        legacy_db.write_bytes(b'legacy library bytes')

        app = create_web_app(plugins_root=base / 'plugins', dist_dir=base / 'dist')
        self.assertFalse(any(route.resource.canonical.startswith('/api/knowledge') for route in app.router.routes()))
        async with TestClient(TestServer(app)) as client:
            boot = await (await client.get('/api/bootstrap')).json()
            self.assertTrue(boot['blueprint_enabled'])
            self.assertNotIn('knowledge_enabled', boot)
            entry = next(row for row in boot['projects'] if row['kind'] == 'project')
            self.assertEqual(entry['folders'], [str(project), str(worktree)])
            catalog = await (await client.get('/api/native-market')).json()
            rows = {row['id']: row for row in catalog['items']}
            self.assertTrue(rows['pix-blueprint']['installed'])
            self.assertNotIn('pix-personal-knowledge', rows)
            for op, enabled in [('uninstall', False), ('install', True)]:
                response = await client.post('/api/native-market/action', json={'op': op, 'id': 'pix-blueprint'})
                self.assertEqual(response.status, 200, await response.text())
                boot = await (await client.get('/api/bootstrap')).json()
                self.assertIs(boot['blueprint_enabled'], enabled)
                if not enabled:
                    response = await client.post('/api/blueprint/plan', json={})
                    self.assertEqual(response.status, 403)
                async with client.get('/api/superagent') as board:
                    self.assertEqual((await board.json())['workers'], [])
        self.assertEqual(legacy_db.read_bytes(), b'legacy library bytes')

    async def test_draft_does_not_dispatch_and_existing_superagent_route_stays_independent(self):
        from aiohttp import web
        import worker_routes
        from superagent_runtime import SuperAgentRuntime

        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'PIX_SUPERAGENT_DIR': str(root / 'workers')}))
        self.enterContext(patch.multiple(config_store, PIX_DIR=root / 'pix', PIX_CONFIG_FILE=root / 'config.json',
                                         _PIX_CFG_CACHE=None))
        config_store.add_project(str(root))
        self.enterContext(patch.object(worker_routes, '_select_models', return_value=[{'provider': 'fixture', 'id': 'model'}]))
        self.enterContext(patch('superagent_runtime.resolve_pi_argv', return_value=['fixture-pi']))
        schedule = self.enterContext(patch.object(SuperAgentRuntime, '_schedule_dispatch', autospec=True))
        entered, release = threading.Event(), threading.Event()
        tasks = [{'taskKey': 'docs', 'name': 'review-worker', 'task': 'Read README', 'writePaths': []}]

        def router(_model, goal, _cwd):
            if goal == 'Draft docs':
                entered.set()
                if not release.wait(5):
                    raise TimeoutError('fixture timed out')
            return json.dumps(tasks)

        self.enterContext(patch.object(worker_routes, '_router_request', side_effect=router))
        app = web.Application()
        worker_routes.register_workers(app)
        async with TestClient(TestServer(app)) as client:
            plan = asyncio.create_task(client.post('/api/blueprint/plan', json={'goal': 'Draft docs', 'project': str(root)}))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                board = await (await client.get('/api/superagent')).json()
                self.assertEqual(board['batches'], [])
                self.assertFalse(board['planning'])
                schedule.assert_not_called()
                direct = await client.post('/api/superagent/dispatch', json={'goal': 'Direct task', 'project': str(root)})
                self.assertEqual(direct.status, 200, await direct.text())
            finally:
                release.set()
            response = await plan
            self.assertEqual(response.status, 200, await response.text())
            draft = await response.json()
            self.assertEqual(draft['tasks'], tasks)
            board = await (await client.get('/api/superagent')).json()
            self.assertEqual([batch['userGoal'] for batch in board['batches']], ['Direct task'])

            launch = {'goal': 'Draft docs', 'project': str(root), 'workspace': draft['workspace'], 'requestId': str(uuid4())}
            calls = schedule.call_count
            unsafe_graph = [dict(tasks[0], dependsOn=['missing'])]
            response = await client.post('/api/blueprint/launch', json={**launch, 'tasks': unsafe_graph})
            self.assertEqual(response.status, 400)
            self.assertEqual((await response.json())['errorCode'], 'invalid_plan')
            self.assertEqual(schedule.call_count, calls)
            edited = [dict(tasks[0], task='Read README and summarize headings')]
            request = {**launch, 'tasks': edited}
            response = await client.post('/api/blueprint/launch', json=request)
            self.assertEqual(response.status, 200, await response.text())
            receipt = await response.json()
            same = await client.post('/api/blueprint/launch', json=request)
            self.assertEqual(await same.json(), receipt)
            different = await client.post('/api/blueprint/launch', json={**request, 'tasks': tasks})
            self.assertEqual(different.status, 409)
            board = await (await client.get('/api/superagent')).json()
            self.assertEqual(len(board['batches']), 2)
            self.assertEqual([row['task'] for row in board['workers'] if row['batchId'] == receipt['batchId']], [edited[0]['task']])
