"""Read Blueprints from real batch snapshots without Pi, models, or user state."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import config_store
from blueprint_routes import register_blueprint_routes
from superagent_runtime import SuperAgentRuntime


class BlueprintHistoryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.store = root / 'workers'
        self.enterContext(patch.dict(os.environ, {'PIX_SUPERAGENT_DIR': str(self.store)}))
        self.enterContext(patch.multiple(config_store, PIX_DIR=root / 'pix', PIX_CONFIG_FILE=root / 'config.json',
                                         _PIX_CFG_CACHE=None))
        self.enabled = self.enterContext(patch.object(config_store, 'get_market_native_enabled', return_value=True))
        self.project, self.workspace, self.other = [str(root / name) for name in ('project', 'tree', 'tree-other')]
        for folder in (self.project, self.workspace, self.other):
            Path(folder).mkdir()
        for project in (self.project, self.other):
            config_store.add_project(project)
        config_store.set_project_folders(self.project, [self.project, self.workspace], self.workspace)
        self.rt = SuperAgentRuntime()
        self.goal = '完整目标' * 800
        self.tasks = [
            dict(taskKey='api', name='backend-worker', task='实现接口' * 3500 + '末尾', stage=1,
                 dependsOn=[], writePaths=['src/api.py'], acceptance=['pytest tests/test_api.py'], retryGuidance='重试'),
            dict(taskKey='ui', name='ui-worker', task='检查接口', stage=2, dependsOn=['api'], writePaths=[]),
        ]
        self.batch = self.rt.begin_batch(self.goal, self.workspace, planning=True)
        self.bid = self.batch.batch_id
        with patch('superagent_runtime.resolve_pi_argv', return_value=['fixture']), \
                patch.object(config_store, 'get_superagent_role_models', return_value={}), \
                patch.object(self.rt, '_schedule_dispatch'):
            result = self.rt.submit_plan(self.bid, self.tasks)
            self.assertTrue(result['ok'], result)
        self.runs = self.rt._batch_workers[self.bid]
        for run in self.runs:
            run.status = 'done'
            run.result_text = 'private result'
            run.plan.update(humanPriority=True, repairChecks=['private'], followupContext={'message': 'private'})
        self.batch.summarized = self.batch.dispatch_closed = True
        self.rt.flush_all_snapshots()
        self.no_effects = Mock(side_effect=AssertionError('history must not plan, halt, dispatch or save'))
        for method in ('begin_batch', 'submit_plan', '_schedule_dispatch', '_write_board_state_now', '_write_snapshot_now'):
            self.enterContext(patch.object(SuperAgentRuntime, method, self.no_effects))
        self.enterContext(patch('worker_routes._select_models', self.no_effects))
        app = web.Application()
        register_blueprint_routes(app, runtime=lambda: self.rt, epoch=self.no_effects,
                                  halt=self.no_effects, router=self.no_effects)
        self.client = await self.enterAsyncContext(TestClient(TestServer(app)))

    async def read(self, status=200, code=None, **options):
        body = {'project': self.project, 'batchId': self.bid, **options}
        response = await self.client.post('/api/blueprint/history', json=body)
        self.assertEqual(response.status, status, await response.text())
        data = await response.json()
        if code:
            self.assertFalse(data['ok'])
            self.assertEqual(data['errorCode'], code)
            self.assertTrue(data['error'])
            self.assertNotIn('tasks', data)
            self.assertNotIn('goal', data)
        self.no_effects.assert_not_called()
        return data

    async def test_complete_ordered_metadata_only_even_after_restore(self):
        expected = dict(ok=True, goal=self.goal, workspace=self.workspace, tasks=self.tasks)
        self.runs.reverse()
        self.assertEqual(await self.read(goal='sjhp-peace'), expected)
        self.assertTrue(self.runs[0].plan['humanPriority'])
        with patch('superagent_runtime.MAX_RESTORED_WORKERS', 1):
            self.rt = SuperAgentRuntime()
        self.assertEqual(len(self.rt.board_worker_rows()), 1)
        self.assertEqual(await self.read(), expected)

    async def test_plugin_and_project_boundary(self):
        self.enabled.return_value = False
        await self.read(403, 'blueprint_disabled')
        self.enabled.return_value = True
        await self.read(400, 'invalid_project', project=self.workspace)
        await self.read(400, 'invalid_batch', batchId=[])
        await self.read(404, 'batch_not_found', batchId='unknown')
        await self.read(404, 'batch_not_found', project=self.other, workspace=self.workspace)
        self.runs[0].cwd = self.other
        await self.read(409, 'history_unavailable')
        self.runs[0].cwd = self.workspace
        config_store.set_project_folders(self.project, [self.project, self.workspace], self.project)
        self.assertEqual((await self.read())['workspace'], self.workspace)
        config_store.set_project_folders(self.project, [self.project], self.project)
        await self.read(404, 'batch_not_found')

    async def test_partial_cleanup_and_invalid_graph_never_return_partial_plans(self):
        last = self.batch.worker_ids.pop()
        await self.read(409, 'history_unavailable')
        self.batch.worker_ids.append(last)
        self.runs[1].plan['dependsOn'] = ['missing']
        await self.read(409, 'history_unavailable')
        self.runs[1].plan['dependsOn'] = ['api']
        with patch.object(self.rt, '_write_board_state_now'):
            self.assertTrue(self.rt.remove_worker(self.runs[1].worker_id))
        await self.read(409, 'history_unavailable')
        self.rt = SuperAgentRuntime()
        await self.read(409, 'history_unavailable')

    async def test_no_plan_and_legacy_unkeyed_worker(self):
        self.runs[0].plan.pop('taskKey')
        await self.read(409, 'history_unavailable')
        self.batch.worker_ids.clear()
        await self.read(409, 'history_unavailable')
