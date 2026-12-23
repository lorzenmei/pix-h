"""Session-only Blueprint HTTP integration. Real drafts/admission; no Pi, secrets or model calls."""
import asyncio
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from aiohttp import StreamReader, web
from aiohttp.test_utils import make_mocked_request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import blueprint_routes
import blueprint_schedule
import config_store
import worker_routes
from superagent_runtime import SuperAgentRuntime


class BlueprintScheduleTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        agent = root / 'agent'
        self.enterContext(patch.dict(os.environ, PIX_SUPERAGENT_DIR=str(root / 'workers'),
                                     PI_CODING_AGENT_DIR=str(agent)))
        self.enterContext(patch.multiple(config_store, HOME=root, PIX_DIR=root / 'pix', PIX_CONFIG_FILE=root / 'config.json',
                                         PI_AGENT_DIR=agent, SESSIONS_DIR=root / 'sessions', _PIX_CFG_CACHE=None,
                                         AUTH_FILE=agent / 'auth.json', MODELS_FILE=agent / 'models.json',
                                         SETTINGS_FILE=agent / 'settings.json'))
        blocked = Mock(side_effect=AssertionError('unexpected subprocess, network or secrets access'))
        for target in ('subprocess.Popen', 'socket.socket.connect', 'config_store.load_known_local_secrets'):
            self.enterContext(patch(target, blocked))
        self.addCleanup(blocked.assert_not_called)
        self.project, self.workspace, self.other = [str(root / n) for n in ('project', 'tree', 'other')]
        for folder in (self.project, self.workspace, self.other):
            Path(folder).mkdir()
        config_store.add_project(self.project)
        config_store.add_project(self.other)
        config_store.set_project_folders(self.project, [self.project, self.workspace], self.workspace)
        self.models = self.enterContext(patch.object(worker_routes, '_select_models', return_value=[
            dict(provider='offline', id='reviewer', apiKey='fixture-only')]))
        self.options = self.enterContext(patch.object(worker_routes, 'list_dsh_adaptation_models', return_value=[]))
        self.router = self.enterContext(patch.object(worker_routes, '_router_request', side_effect=AssertionError))
        self.enterContext(patch('superagent_runtime.resolve_pi_argv', return_value=['fixture']))
        self.enterContext(patch.object(SuperAgentRuntime, '_schedule_dispatch'))
        self.start = self.enterContext(patch.object(SuperAgentRuntime, '_start_worker'))
        self.rt = SuperAgentRuntime()
        self.enterContext(patch.object(worker_routes, 'SuperAgentRuntime', return_value=self.rt))
        self.connect()
        self.task = dict(taskKey='read', name='review', task='Read only', writePaths=[])
        self.body = dict(project=self.project, workspace=self.workspace, goal='Check', tasks=[self.task],
                         requestId=str(uuid4()), draftRevision=1, maxParallel=2)
        self.run_at = int(time.time()) + 600
        await self.save()

        # Keep the host loop real. Capture only these one-shot callbacks so races,
        # suspension and wall-clock changes do not require sleeps or global time patches.
        self.timers = []
        loop = asyncio.get_running_loop()
        call_at = loop.call_at

        def capture(when, callback, *args, **kw):
            handle = call_at(when, callback, *args, **kw)
            if isinstance(getattr(callback, '__self__', None), blueprint_schedule.Reservations):
                self.timers.append((handle, callback, args))
            return handle
        self.enterContext(patch.object(loop, 'call_at', capture))

    def connect(self):
        self.app = web.Application()
        self.halt = worker_routes.register_workers(self.app)
        self.app.freeze()

    async def asyncTearDown(self):
        await self.app.shutdown()
        await self.app.cleanup()
        self.router.assert_not_called()

    async def request(self, path, fields):
        payload = StreamReader(Mock(_reading_paused=False), 65536, loop=asyncio.get_running_loop())
        payload.feed_data(json.dumps(fields).encode())
        payload.feed_eof()
        request = make_mocked_request('POST', '/api/blueprint/' + path, app=self.app, payload=payload,
                                      headers={'Content-Type': 'application/json'})
        match = await self.app.router.resolve(request)
        self.assertIsNone(match.http_exception)
        return await match.handler(request)

    async def post(self, path, status=200, **fields):
        fields.setdefault('project', self.project)
        response = await self.request(path, fields)
        data = json.loads(response.body)
        self.assertEqual(response.status, status, data)
        if status == 200:
            self.assertTrue(data['ok'])
        else:
            self.assertTrue(data['error'])
        return data

    async def save(self, revision=0, session='private.jsonl'):
        await self.post('drafts/save', **self.body, id=self.body['requestId'], revision=revision, sessionFile=session)

    def payload(self, **fields):
        return {**self.body, 'runAt': self.run_at, 'authorized': True, **fields}

    async def reserve(self, status=200, **fields):
        data = await self.post('schedule/create', status, **self.payload(**fields))
        return data.get('schedule', data)

    async def rows(self, **fields):
        return (await self.post('schedule/list', **fields))['schedules']

    async def wake(self, *, offset=0, index=-1):
        _, callback, args = self.timers[index]
        with patch.object(blueprint_schedule, 'time', return_value=self.run_at + offset):
            callback(*args)
            await asyncio.gather(*callback.__self__.running)

    async def assert_failed(self, *, offset=0):
        await self.wake(offset=offset)
        row = (await self.rows())[-1]
        self.assertEqual(row['status'], 'failed', row)
        self.assertTrue(row['error'])
        self.assertFalse(self.rt.board_batch_rows())
        self.start.assert_not_called()
        self.router.assert_not_called()

    async def test_one_real_wakeup_shared_receipt_and_batch_link(self):
        run_at = time.time() + 0.35
        row = await self.reserve(runAt=run_at, sessionFile='ignored')
        self.assertEqual(row, dict(status='pending', runAt=run_at, goal='Check', id=row['id']))
        self.assertFalse(self.rt.board_batch_rows())
        self.assertEqual(await self.rows(), [row])
        async with asyncio.timeout(5):
            while True:
                result, = await self.rows()
                if result['status'] not in ('pending', 'running'):
                    break
                await asyncio.sleep(0.02)
        receipt = await self.post('launch', **self.body)
        batch = receipt['batchId']
        self.assertEqual(result, dict(row, status='submitted', batchId=batch))
        await self.reserve(409)
        await self.post('schedule/cancel', 409, id=row['id'])
        await self.wake()  # A stale timer callback cannot dispatch twice.
        self.assertEqual(len(self.rt.board_batch_rows()), 1)
        self.assertEqual(self.rt._batches[batch].max_parallel, 2)
        worker, = self.rt._batch_workers[batch]
        self.assertEqual(worker.cwd, self.workspace)
        self.assertEqual(worker.model, {'provider': 'offline', 'id': 'reviewer'})
        self.assertEqual(await self.post('drafts/list'), dict(ok=True, drafts=[], links={batch: 'private.jsonl'}))
        self.start.assert_called_once()
        self.router.assert_not_called()

    async def test_explicit_authorization_time_and_saved_plan_required(self):
        for key in ('authorized', 'runAt', 'requestId', 'draftRevision'):
            body = self.payload()
            del body[key]
            await self.post('schedule/create', 400, **body)
        for auth in [None, False, 1, 'true']:
            await self.reserve(400, authorized=auth)
        for value in [None, True, '123', 0, time.time() - 60, time.time() + 604900, float('nan'), float('inf')]:
            await self.reserve(400, runAt=value)
        for rev in [None, True, '1', 0, 1.0]:
            await self.reserve(400, draftRevision=rev)
        for change in [dict(workspace=self.project), dict(requestId=str(uuid4())), dict(draftRevision=2),
                       dict(goal='other'), dict(maxParallel=1), dict(tasks=[dict(self.task, task='other')])]:
            await self.reserve(409, **change)
        await self.reserve(400, tasks=[dict(self.task, dependsOn=['missing'])])
        await self.reserve(400, project='unknown')
        self.assertFalse(self.timers)
        self.assertFalse(self.rt.board_batch_rows())

    async def test_unfilled_parameters_rejected_before_manual_or_scheduled_launch(self):
        slot = '{{参数}}'
        for change in [dict(goal=slot), *(dict(tasks=[dict(self.task, **item)]) for item in (
                dict(task=slot), dict(name=slot), dict(writePaths=[slot]), dict(retryGuidance=slot)))]:
            response = await self.post('launch', 400, **{**self.body, **change})
            self.assertEqual(response['errorCode'], 'unfilled_parameters')
            self.assertEqual((await self.reserve(400, **change))['errorCode'], response['errorCode'])
        self.assertFalse(self.timers)
        self.assertFalse(self.rt.board_batch_rows())

    async def test_duplicate_cancel_scope_and_session_shutdown(self):
        responses = await asyncio.gather(*[self.request('schedule/create', self.payload()) for _ in range(2)])
        self.assertEqual(sorted(r.status for r in responses), [200, 409])
        row, = await self.rows()
        self.assertEqual(len(self.timers), 1)
        await self.post('launch', 409, **self.body)
        self.assertEqual(await self.rows(project=self.other), [])
        await self.post('schedule/list', 400, project='unknown')
        await self.post('schedule/cancel', 404, project=self.other, id=row['id'])
        await self.post('schedule/cancel', 400, id=[])
        await self.post('schedule/cancel', id=row['id'])
        self.assertTrue(self.timers[0][0].cancelled())
        second = await self.reserve()
        self.assertNotEqual(row['id'], second['id'])
        await self.post('schedule/cancel', 404, id=row['id'])
        await self.wake(index=0)
        self.assertEqual(await self.rows(), [second])
        await self.app.shutdown()
        await self.app.cleanup()
        self.assertTrue(self.timers[1][0].cancelled())
        await self.wake()
        self.connect()
        self.assertEqual(await self.rows(), [])
        self.assertTrue((await self.post('drafts/list'))['drafts'])
        self.assertFalse(self.rt.board_batch_rows())

    async def test_conflict_confirmation_never_authorizes_schedule(self):
        self.body.update(tasks=[dict(self.task, writePaths=['out']),
                                dict(self.task, taskKey='other', writePaths=['out/file'])], draftRevision=2)
        await self.save(revision=1)
        warning = await self.post('launch', 409, **self.body)
        failed = await self.reserve(409, conflictId=warning['conflictId'])
        self.assertEqual(failed['errorCode'], 'write_conflict')
        self.assertNotIn('conflictId', failed)
        # A changed symlink layout can introduce a new overlap even for unchanged paths.
        with patch.object(blueprint_routes, 'plan_write_conflicts', return_value=[]):
            await self.reserve(conflictId=warning['conflictId'])
        await self.assert_failed()

    async def test_both_admissions_check_plugin_runtime_pause_and_models(self):
        for name, status in [('get_market_native_enabled', 403), ('get_superagent_enabled', 400)]:
            await self.reserve()
            with patch.object(config_store, name, return_value=False):
                await self.wake()
                await self.reserve(status)
            self.assertEqual((await self.rows())[-1]['status'], 'failed')
        await self.reserve()
        self.rt.set_paused(True)
        await self.assert_failed()
        await self.reserve(409)
        self.rt.set_paused(False)
        await self.reserve()
        self.models.return_value = [dict(provider='offline', id='changed')]
        await self.assert_failed()
        await self.reserve()
        self.models.return_value = []
        await self.assert_failed()
        await self.reserve(400)
        config_store.set_superagent_role_models({'worker': {'provider': 'offline', 'id': 'other'}})
        await self.reserve(400)
        self.options.return_value = [dict(provider='offline', id='other')]
        await self.reserve()
        self.options.return_value = []
        await self.assert_failed()

    async def test_changed_or_recreated_draft_and_original_workspace(self):
        await self.reserve()
        await self.save(revision=1)
        await self.assert_failed()
        self.body['draftRevision'] = 2
        await self.reserve()
        await self.post('drafts/delete', id=self.body['requestId'], revision=2)
        await self.assert_failed()
        self.body['draftRevision'] = 1
        await self.save()
        await self.reserve()
        await self.post('drafts/delete', id=self.body['requestId'], revision=1)
        await self.save(session='recreated.jsonl')
        await self.assert_failed()
        await self.reserve()
        Path(self.workspace).rename(self.workspace + '-old')
        Path(self.workspace).mkdir()
        await self.assert_failed()
        await self.reserve()
        config_store.set_project_folders(self.project, [self.project, self.workspace], self.project)
        await self.assert_failed()

    async def test_expiration_clock_change_halt_and_internal_error_no_retry(self):
        for offset in (60, -10):
            await self.reserve()
            await self.assert_failed(offset=offset)
        await self.reserve()
        self.halt()
        await self.assert_failed()
        await self.reserve()
        with patch.object(blueprint_routes, 'launch_source', side_effect=RuntimeError('private fixture')):
            await self.assert_failed()
        await self.assert_failed()  # never retry
        self.assertNotIn('private fixture', str(await self.rows()))

    async def test_expires_while_validating_and_project_removed(self):
        original = blueprint_routes.launch_source

        async def takes_too_long(*args):
            result = await original(*args)
            blueprint_schedule.time.return_value = self.run_at + 60
            return result

        await self.reserve()
        with patch.object(blueprint_routes, 'launch_source', takes_too_long):
            await self.assert_failed()
        await self.reserve()
        config_store.remove_project(self.project)
        await self.wake()
        config_store.add_project(self.project)
        self.assertEqual((await self.rows())[-1]['status'], 'failed')
        self.assertFalse(self.rt.board_batch_rows())

    async def test_refused_submission_is_not_retried_or_linked(self):
        row = await self.reserve()
        with patch.object(self.rt, 'submit_plan', return_value={'ok': False, 'error': 'blocked'}) as submit:
            await self.wake()
            await self.wake()
        submit.assert_called_once()
        batch_id = submit.call_args.args[0]
        self.assertEqual(await self.rows(), [dict(row, status='failed', error='blocked', batchId=batch_id)])
        saved = await self.post('drafts/list')
        self.assertEqual(saved['links'], {})
        self.assertEqual(saved['drafts'][0]['id'], self.body['requestId'])
        self.start.assert_not_called()

    async def test_halt_during_final_read_and_no_false_cancel_success(self):
        row = await self.reserve()
        reading, release = asyncio.Event(), asyncio.Event()
        original = blueprint_routes.launch_source

        async def slow_read(*args):
            result = await original(*args)
            reading.set()
            await release.wait()
            return result

        with patch.object(blueprint_routes, 'launch_source', slow_read):
            run = asyncio.create_task(self.assert_failed())
            try:
                await asyncio.wait_for(reading.wait(), 3)
                self.assertEqual(await self.rows(), [dict(row, status='running')])
                await self.post('schedule/cancel', 409, id=row['id'])
                self.halt()
            finally:
                release.set()
                await run


if __name__ == '__main__':
    unittest.main()
