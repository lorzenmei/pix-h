"""Isolated HTTP tests: no worker runtime, planner, models or session store."""
import asyncio
from io import BytesIO
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import blueprint_drafts
import config_store


class BlueprintDraftTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # add_project stores a resolved path; Windows TEMP may use an 8.3 alias.
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.pix = root / 'pix'
        self.enterContext(patch.multiple(config_store, PIX_DIR=self.pix, PIX_CONFIG_FILE=self.pix / 'config.json',
                                         _PIX_CFG_CACHE=None))
        self.project, self.other = str(root / 'first'), str(root / 'second')
        for project in (self.project, self.other):
            Path(project).mkdir()
            config_store.add_project(project)
        self.key = str(uuid4())
        self.draft = dict(id=self.key, revision=0, goal='', workspace='', sessionFile='', tasks=[])
        self.task = dict(taskKey='todo', name='', task='', stage=2, dependsOn=['missing'],
                         writePaths=['unfinished/', ''], acceptance=['not a test', ''], retryGuidance='草稿')
        await self.start()

    async def start(self):
        app = web.Application()
        blueprint_drafts.register_blueprint_drafts(app)
        self.client = await self.enterAsyncContext(TestClient(TestServer(app)))

    async def post(self, op, status=200, **body):
        body.setdefault('project', self.project)
        response = await self.client.post('/api/blueprint/drafts/' + op, json=body)
        data = await response.json()
        self.assertEqual(response.status, status, data)
        if status == 200:
            self.assertIs(data['ok'], True)
        else:
            self.assertIsInstance(data['error'], str)
        return data

    async def link(self, batchId, sessionFile, status=200, **fields):
        # Internal operation only: no public draft endpoint can write a batch association.
        data = dict(batchId=batchId, sessionFile=sessionFile, **fields)
        data.setdefault('project', self.project)
        if status == 200:
            return await asyncio.to_thread(blueprint_drafts._handle, 'link', data)
        with self.assertRaises(blueprint_drafts._Error) as exc:
            await asyncio.to_thread(blueprint_drafts._handle, 'link', data)
        self.assertEqual(exc.exception.status, status)

    async def test_incomplete_roundtrip_and_order_after_restart(self):
        draft = dict(self.draft, sessionFile='does/not/exist', tasks=[self.task])
        before = time.time()
        self.assertEqual(await self.post('save', **draft), {'ok': True, 'revision': 1})
        second = str(uuid4())
        await self.post('save', **dict(self.draft, id=second))
        await self.link('old', '')
        await self.client.close()
        await self.start()
        listing = await self.post('list')
        self.assertEqual(listing['links'], {'old': ''})
        self.assertEqual([row['id'] for row in listing['drafts']], [second, self.key])
        result = (await self.post('get', id=self.key))['draft']
        updated = result['updatedAt']
        self.assertLessEqual(before, updated)
        self.assertLessEqual(updated, time.time())
        self.assertEqual(result, dict(draft, revision=1, updatedAt=updated))
        summary = dict(result, taskCount=1)
        del summary['tasks']
        self.assertEqual(summary, listing['drafts'][1])
        self.assertEqual((await self.post('save', **dict(draft, revision=1)))['revision'], 2)
        self.assertEqual((await self.post('list'))['drafts'][0]['id'], self.key)

    async def test_chat_feed_is_exact_read_only_and_survives_restart(self):
        await self.post('conversation', 400, sessionFile='')
        empty = await self.post('conversation', sessionFile='first.jsonl')
        self.assertEqual(empty['drafts'], [])
        self.assertFalse((self.pix / 'blueprint_drafts.sqlite3').exists())
        first = dict(self.draft, sessionFile='first.jsonl', tasks=[dict(self.task, task='x' * 500)])
        await self.post('save', **first)
        await self.post('save', **dict(self.draft, id=str(uuid4()), sessionFile='second.jsonl', goal='unrelated'))
        await self.client.close()
        await self.start()
        result = await self.post('conversation', sessionFile='first.jsonl')
        self.assertEqual([d['id'] for d in result['drafts']], [self.key])
        self.assertNotIn('unrelated', str(result))
        self.assertNotIn('retryGuidance', result['drafts'][0]['tasks'][0])
        self.assertEqual(len(result['drafts'][0]['tasks'][0]['task']), 160)
        self.assertEqual((await self.post('conversation', project=self.other, sessionFile='first.jsonl'))['drafts'], [])
        self.assertEqual((await self.post('get', id=self.key))['draft']['tasks'], first['tasks'])
        config_store.set_market_native_enabled('pix-blueprint', False)
        await self.post('conversation', 403, sessionFile='first.jsonl')

    async def test_registration_plugin_and_project_isolation(self):
        await self.post('save', **self.draft)
        await self.link('batch', 'one')
        self.assertEqual((await self.client.post('/api/blueprint/drafts/link', json={})).status, 404)
        for op in ('list', 'get', 'save', 'delete'):
            await self.post(op, 400, project='unregistered', batchId='batch', **self.draft)
        config_store.set_market_native_enabled('pix-blueprint', False)
        for op in ('list', 'get', 'save', 'delete'):
            await self.post(op, 403, batchId='batch', **dict(self.draft, revision=1))
        config_store.set_market_native_enabled('pix-blueprint', True)
        await self.post('get', 404, project=self.other, id=self.key)
        await self.post('save', project=self.other, **dict(self.draft, goal='other'))
        await self.link('batch', '', project=self.other, id=self.key, revision=1)
        self.assertEqual(await self.post('list', project=self.other), {'ok': True, 'drafts': [], 'links': {'batch': ''}})
        self.assertEqual((await self.post('list'))['links'], {'batch': 'one'})
        self.assertEqual((await self.post('get', id=self.key))['draft']['goal'], '')

    async def test_concurrent_version_check_and_delete(self):
        await self.post('save', **self.draft)
        await self.post('save', 409, **self.draft)
        responses = await asyncio.gather(*[
            self.client.post('/api/blueprint/drafts/save',
                             json=dict(self.draft, revision=1, project=self.project, goal=goal))
            for goal in ('first', 'second')])
        self.assertEqual(sorted(r.status for r in responses), [200, 409])
        winner = 'first' if responses[0].status == 200 else 'second'
        self.assertEqual((await self.post('get', id=self.key))['draft']['goal'], winner)
        await self.post('delete', 409, id=self.key, revision=1)
        await self.link('batch', 'file', 409, id=self.key, revision=1)
        self.assertEqual((await self.post('list'))['links'], {})
        await self.post('delete', id=self.key, revision=2)
        await self.post('save', 409, **dict(self.draft, revision=2))
        await self.post('get', 404, id=self.key)

    async def test_link_failure_rolls_back_deletion(self):
        await self.post('save', **self.draft)
        with sqlite3.connect(self.pix / 'blueprint_drafts.sqlite3') as db:
            db.execute("CREATE TRIGGER fail BEFORE INSERT ON links BEGIN SELECT RAISE(ABORT,'failed'); END")
        db.close()
        with self.assertLogs('blueprint_drafts', level='ERROR'):
            receipt = dict(ok=True, batchId='batch')
            await blueprint_drafts.record_batch(self.project, receipt, '', dict(self.draft, revision=1))
            self.assertTrue(receipt['linkWarning'])
        await self.post('get', id=self.key)
        self.assertEqual((await self.post('list'))['links'], {})

    async def test_link_limit_and_replacement(self):
        with patch.object(blueprint_drafts, '_MAX_LINKS', 2):
            for key, value in [('a', 'one'), ('b', 'two'), ('a', 'new'), ('c', '')]:
                await self.link(key, value)
        self.assertEqual((await self.post('list'))['links'], {'a': 'new', 'c': ''})

    async def test_dispatch_links_and_stale_launch_guard(self):
        import os
        import worker_routes
        from superagent_runtime import SuperAgentRuntime

        self.enterContext(patch.dict(os.environ, PIX_SUPERAGENT_DIR=str(self.pix / 'workers')))
        self.enterContext(patch.object(worker_routes, '_select_models', return_value=[{'provider': 'fixture', 'id': 'demo'}]))
        self.enterContext(patch('superagent_runtime.resolve_pi_argv', return_value=['fixture']))
        self.enterContext(patch.object(SuperAgentRuntime, '_schedule_dispatch', autospec=True))
        self.enterContext(patch.object(worker_routes, '_router_request', return_value='[{"taskKey":"x","task":"read","name":"reader"}]'))
        app = web.Application()
        worker_routes.register_workers(app)
        async with TestClient(TestServer(app)) as client:
            tasks = [dict(taskKey='first', task='Read the project', name='reader', writePaths=[])]
            saved = dict(self.draft, workspace=self.project, goal='Read', sessionFile='original', tasks=tasks)
            await self.post('save', **saved)
            body = dict(project=self.project, goal='Read', workspace=self.project, tasks=tasks,
                        requestId=self.key, draftRevision=2)
            response = await client.post('/api/blueprint/launch', json=body)
            self.assertEqual(response.status, 409)
            self.assertEqual((await (await client.get('/api/superagent')).json())['batches'], [])
            body['draftRevision'] = 1
            changed = dict(body, tasks=[dict(tasks[0], task='Different instruction')])
            self.assertEqual((await client.post('/api/blueprint/launch', json=changed)).status, 409)
            self.assertEqual((await self.post('get', id=self.key))['draft']['tasks'], tasks)

            async def launch():
                response = await client.post('/api/blueprint/launch', json=body)
                self.assertEqual(response.status, 200, await response.text())
                return await response.json()
            first, second = await asyncio.gather(launch(), launch())
            self.assertEqual(first['batchId'], second['batchId'])
            self.assertEqual((await self.post('list'))['drafts'], [])
            direct = await client.post('/api/superagent/dispatch', json={
                'project': self.project, 'goal': 'Direct', 'sessionFile': 'second'})
            self.assertEqual(direct.status, 200, await direct.text())
            other = (await direct.json())['batchId']
            self.assertEqual((await self.post('list'))['links'], {first['batchId']: 'original', other: 'second'})
            self.assertEqual(len((await (await client.get('/api/superagent')).json())['batches']), 2)
            for file, expected in [('original', [first['batchId']]), ('second', [other]), ('not-linked', [])]:
                response = await client.post('/api/blueprint/drafts/conversation', json={
                    'project': self.project, 'sessionFile': file})
                feed = await response.json()
                self.assertEqual([b['batchId'] for b in feed['batches']], expected)
                self.assertEqual(feed['drafts'], [])

    async def test_validation(self):
        for changes in [dict(id='../x'), dict(id=123), dict(revision=True), dict(revision=-1), dict(revision=0.0),
                        dict(goal='a' * 10001), dict(goal='\ud800'), dict(workspace=None), dict(sessionFile=[]),
                        dict(tasks={}), dict(tasks=[self.task] * 17), dict(tasks=[None])]:
            await self.post('save', 400, **dict(self.draft, **changes))
        for changes in [dict(stage=True), dict(stage=17), dict(name=1), dict(task='a' * 16001), dict(extra='x'),
                        dict(dependsOn='abc'), dict(writePaths=[None]), dict(acceptance=[''] * 65),
                        dict(retryGuidance='a' * 2001), dict(taskKey='\x00')]:
            await self.post('save', 400, **dict(self.draft, tasks=[dict(self.task, **changes)]))
        for change in [dict(batchId=''), dict(sessionFile=1), dict(id=self.key), dict(revision=1)]:
            await self.link(status=400, **{**dict(batchId='id', sessionFile=''), **change})
        oversized = BytesIO(b' ' * (blueprint_drafts._MAX_BODY + 1))
        response = await self.client.post('/api/blueprint/drafts/save', data=oversized)
        self.assertEqual(response.status, 413)
        self.assertIn('error', await response.json())
        response = await self.client.post('/api/blueprint/drafts/save', data=b'{')
        self.assertEqual(response.status, 400)
        self.assertIn('error', await response.json())
        self.assertEqual(await self.post('list'), {'ok': True, 'drafts': [], 'links': {}})


if __name__ == '__main__':
    unittest.main()
