"""Execution controls exercised against the real HTTP routes, never a real Pi or model."""
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import config_store
import worker_routes
from superagent_runtime import SuperAgentRuntime


class BlueprintExecutionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = root / 'pix'
        self.project = str(root / 'demo')
        Path(self.project).mkdir()
        self.enterContext(patch.dict(os.environ, PIX_SUPERAGENT_DIR=str(root / 'workers')))
        self.enterContext(patch.multiple(config_store, PIX_DIR=self.store, PIX_CONFIG_FILE=self.store/'config.json',
                                         _PIX_CFG_CACHE=None, PI_AGENT_DIR=root/'agent', SESSIONS_DIR=root/'sessions'))
        config_store.add_project(self.project)
        self.enterContext(patch('superagent_runtime.resolve_pi_argv', return_value=['fixture-pi']))
        self.enterContext(patch.object(worker_routes, '_select_models', return_value=[dict(provider='fake', id='fixture')]))
        self.enterContext(patch.object(SuperAgentRuntime, '_schedule_dispatch'))
        self.start = self.enterContext(patch.object(SuperAgentRuntime, '_start_worker'))
        self.rt = SuperAgentRuntime()
        self.enterContext(patch.object(worker_routes, 'SuperAgentRuntime', return_value=self.rt))
        self.tasks = [dict(name='api', task='make api', taskKey='api', writePaths=['src']),
                      dict(name='ui', task='make ui', taskKey='ui', writePaths=['src/app.ts'])]
        self.router = self.enterContext(patch.object(worker_routes, '_router_request', return_value=json.dumps(self.tasks)))
        app = web.Application()
        worker_routes.register_workers(app)
        self.client = await self.enterAsyncContext(TestClient(TestServer(app)))
        self.body = dict(project=self.project, workspace=self.project, tasks=self.tasks, goal='Demo', requestId=str(uuid4()))

    async def post(self, path, status=200, **body):
        response = await self.client.post('/api/' + path, json=body)
        data = await response.json()
        self.assertEqual(response.status, status, data)
        return data

    async def test_gate_before_launch_bound_to_exact_plan(self):
        warned = await self.post('blueprint/launch', 409, **self.body)
        self.assertEqual(warned['errorCode'], 'write_conflict')
        self.assertEqual(warned['conflicts'][0]['rightPath'], 'src/app.ts')
        await self.post('blueprint/launch', 409, **self.body, maxParallel=2, conflictId=warned['conflictId'])
        self.assertFalse(self.rt.board_batch_rows())
        self.start.assert_not_called()
        self.router.assert_not_called()
        accepted = await self.post('blueprint/launch', **self.body, conflictId=warned['conflictId'])
        self.assertTrue(accepted['ok'])
        self.assertEqual(self.start.call_count, 1)

    async def test_direct_review_and_limit_validation(self):
        body = dict(project=self.project, goal='direct', reviewConflicts=True)
        for invalid in [0, -1, 17, True, '3', 1.5]:
            await self.post('blueprint/launch', 400, **self.body, maxParallel=invalid)
            await self.post('superagent/dispatch', 400, **body, maxParallel=invalid)
        self.router.assert_not_called()
        data = await self.post('superagent/dispatch', **body)
        self.assertEqual(data['review']['tasks'], self.tasks)
        self.assertFalse(self.rt.board_batch_rows())
        self.start.assert_not_called()
        direct = await self.post('superagent/dispatch', **body, maxParallel=1)
        self.assertTrue(direct['batchId'])
        self.assertEqual(self.rt.board_batch_rows()[0]['maxParallel'], 1)
        self.assertEqual(self.start.call_count, 1)

    async def test_upgrade_library_and_serial_admission(self):
        self.store.mkdir(exist_ok=True)
        db = sqlite3.connect(self.store/'blueprint_drafts.sqlite3')
        with db:
            db.execute('''CREATE TABLE drafts (project TEXT,id TEXT,revision INTEGER,goal TEXT,workspace TEXT,
                sessionFile TEXT,tasks TEXT,taskCount INTEGER,updatedAt REAL,PRIMARY KEY(project,id))''')
            db.execute('INSERT INTO drafts VALUES(?,?,?,?,?,?,?,?,?)', (self.project,self.body['requestId'],1,'Demo',
                       self.project,'original',json.dumps(self.tasks),2,1))
        db.close()
        draft = (await self.post('blueprint/drafts/get', project=self.project, id=self.body['requestId']))['draft']
        self.assertNotIn('maxParallel', draft)
        await self.post('blueprint/drafts/save', 400, project=self.project, **draft, maxParallel=True)
        await self.post('blueprint/drafts/save', project=self.project, **draft, maxParallel=1)
        await self.post('blueprint/launch', 409, **self.body, draftRevision=2, maxParallel=3)
        receipt = await self.post('blueprint/launch', **self.body, draftRevision=2, maxParallel=1)
        self.rt._dispatch_queued()
        rows = self.rt.board_worker_rows()
        self.assertEqual(rows[1]['waitReason'], '已达本批次并发上限')
        copied = await self.post('blueprint/history', project=self.project, batchId=receipt['batchId'])
        self.assertEqual(copied['maxParallel'], 1)

    async def test_wait_reasons_and_worker_evidence(self):
        tasks = [dict(self.tasks[0], acceptance=['npm test']),
                 dict(self.tasks[1], dependsOn=['api'], writePaths=[]),
                 dict(name='check', task='review', taskKey='check', stage=2, writePaths=[])]
        receipt = await self.post('blueprint/launch', **dict(self.body, tasks=tasks))
        runs = self.rt._batch_workers[receipt['batchId']]
        rows = self.rt.board_worker_rows()
        self.assertIn('前置节点：api', rows[1]['waitReason'])
        self.assertIn('第 1 阶段', rows[2]['waitReason'])
        first = runs[0]
        first.status = 'done'
        first.usage = {'totalTokens': 105, 'cacheRead': 0}
        first.verification = [dict(command='npm test', startedAt=10, exitCode=0)]
        async def evidence():
            response = await self.client.get('/api/superagent/workers/' + first.worker_id)
            return await response.json()
        data = await evidence()
        self.assertEqual(data['checks'][0]['state'], 'verified')
        self.assertEqual(data['writePaths'], ['src'])
        self.assertEqual(data['usage']['cacheRead'], 0)
        batch = self.rt.board_batch_rows()[0]
        self.assertEqual((batch['reportedTokens'], batch['reportingWorkers']), (105, 1))
        runs[1].finished_at = 20
        runs[1].changed_files = ['api.ts']
        self.assertEqual((await evidence())['checks'][0]['state'], 'stale')
        self.assertEqual(self.rt.board_worker_rows()[0]['verifiedCount'], 0)
        first.workspace_merge = 'merged'
        self.assertEqual((await evidence())['checks'][0]['state'], 'isolated')
        first.verification = []
        self.assertEqual((await evidence())['checks'][0]['state'], 'missing')

    async def test_failed_node_retry_keeps_history_and_link(self):
        tasks = [self.tasks[0], dict(self.tasks[1], stage=2, dependsOn=['api'], acceptance=['npm test'])]
        draft = dict(self.body, tasks=tasks)
        await self.post('blueprint/drafts/save', **draft, id=draft['requestId'], revision=0, sessionFile='one')
        receipt = await self.post('blueprint/launch', **draft, draftRevision=1)
        source = receipt['batchId']
        done, failed = self.rt._batch_workers[source]
        done.status, failed.status = 'done', 'failed'
        self.rt._batches[source].summarized = True
        self.start.reset_mock()
        await self.post(f'superagent/{done.worker_id}/retry', 400)
        retry = await self.post(f'superagent/{failed.worker_id}/retry')
        self.assertNotEqual(retry['batchId'], source)
        self.assertNotEqual(retry['workerId'], failed.worker_id)
        only, = self.rt._batch_workers[retry['batchId']]
        self.assertEqual(only.plan['acceptance'], ['npm test'])
        self.assertEqual(only.plan['writePaths'], ['src/app.ts'])
        self.assertEqual(only.plan['retryOf'], failed.worker_id)
        self.assertEqual(self.rt._workers[failed.worker_id].status, 'failed')
        self.assertEqual(failed.plan['retryBatchId'], retry['batchId'])
        await self.post(f'superagent/{failed.worker_id}/retry', 400)
        self.start.assert_called_once_with(only)
        self.assertEqual(done.status, 'done')
        linked = await self.post('blueprint/drafts/list', project=self.project)
        self.assertEqual(linked['links'], {source: 'one', retry['batchId']: 'one'})
