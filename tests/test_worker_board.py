"""SuperAgent HTTP parity against local runtime/session fixtures, without a Pi process or provider."""
import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import config_store
import sessions_store
from superagent_core import SuperAgentBatch, WorkerSpec
from superagent_runtime import SuperAgentRuntime
import worker_routes

BOARD = '/api/superagent'
PLAN = [
    {'name': 'docs-worker', 'taskKey': 'docs', 'task': 'Review README headings', 'writePaths': []},
    {'name': 'review-worker', 'taskKey': 'review', 'task': 'Review edited navigation',
     'stage': 2, 'dependsOn': ['docs'], 'writePaths': []},
]


class WorkerBoardTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.project = root / 'project'
        self.cwd = self.project / 'docs'
        self.cwd.mkdir(parents=True)
        self.ctrl = root / 'worker-fixtures'
        self.ctrl.mkdir()
        stack.enter_context(patch.dict(os.environ, {'PIX_SUPERAGENT_DIR': str(self.ctrl)}))
        stack.enter_context(patch.multiple(config_store, PIX_DIR=root / 'pix', PIX_CONFIG_FILE=root / 'pix' / 'config.json',
                                           PI_AGENT_DIR=root / 'agent', SESSIONS_DIR=root / 'agent' / 'sessions',
                                           SETTINGS_FILE=root / 'agent' / 'settings.json', _PIX_CFG_CACHE=None))
        stack.enter_context(patch.multiple(sessions_store, _META_CACHE_FILE=root / 'sessions-metadata.json',
                                           _MEM_CACHE={}, _FULL_MSGS_CACHE={}))
        stack.enter_context(patch.object(config_store, 'list_projects', return_value=[{'path': str(self.project)}]))
        stack.enter_context(patch.object(config_store, 'get_project_main_folder', return_value=str(self.cwd)))
        stack.enter_context(patch.object(config_store, 'get_default_model', return_value=('fixture', 'docs-model')))
        stack.enter_context(patch.object(worker_routes, 'list_dsh_adaptation_models', return_value=[
            {'provider': 'fixture', 'id': 'docs-model', 'apiKey': 'not-a-real-key'}]))
        stack.enter_context(patch.object(worker_routes, 'get_constitution', return_value='Fixture instructions'))
        stack.enter_context(patch('superagent_runtime.resolve_pi_argv', return_value=['fixture-pi']))
        stack.enter_context(patch('superagent_runtime.manager_summary_day_key', return_value='2026-01-01'))
        self.start = stack.enter_context(patch.object(SuperAgentRuntime, '_start_reserved_worker', autospec=True,
                                                      side_effect=self.start_fixture_worker))
        self.model = stack.enter_context(patch.object(worker_routes.model_capabilities, '_call_analyzer_endpoint',
                                                      return_value=json.dumps(PLAN)))
        app = web.Application()
        self.halt = worker_routes.register_workers(app)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    @staticmethod
    def start_fixture_worker(runtime, worker):
        worker.turns = 3
        worker.last_activity = 'read README.md'
        worker.last_event_type = 'tool_execution_update'
        worker.last_event_at = time.time()
        worker.tool_calls = [{'name': 'read', 'sig': 'read README.md', 'at': worker.last_event_at, 'args': {'ignored': True}}]
        worker.changed_files = [{'path': 'README.md', 'status': 'modified'}]
        worker.result_text = '<img src=x onerror=alert(1)> Plain fixture output'
        worker.phase = 'executing_tool'
        runtime._persist_worker_snapshot(worker, immediate=True)

    async def read_board(self):
        response = await self.client.get(BOARD)
        self.assertEqual(response.status, 200)
        return await response.json()

    async def post(self, path, body=None):
        response = await self.client.post(BOARD + '/' + path, json={} if body is None else body)
        return response.status, await response.json()

    async def test_web_host_mounts_board_and_dispatch(self):
        from pix_web_server import create_web_app

        # Exercise production route registration without assets or plugin compilation.
        root = self.ctrl.parent
        with patch('dsh_web_plugins.WebPluginRegistry.ensure_builtins', return_value=[]):
            app = create_web_app(plugins_root=root / 'web_plugins', dist_dir=root / 'dist')
        async with TestClient(TestServer(app)) as client:
            async with client.get(BOARD) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual((await response.json())['workers'], [])
            self.model.assert_not_called()
            self.start.assert_not_called()

            payload = {'goal': 'Review docs', 'project': str(self.project)}
            async with client.post(BOARD + '/dispatch', json=payload) as response:
                self.assertEqual(response.status, 200)
                dispatch = await response.json()
            worker_id = dispatch['workers'][0]['workerId']
            async with client.get(f'{BOARD}/workers/{worker_id}') as response:
                self.assertEqual(response.status, 200)
                self.assertEqual((await response.json())['task'], PLAN[0]['task'])
            self.model.assert_called_once()
            self.start.assert_called_once()

    async def test_staged_board_controls_and_exact_report_after_clear(self):
        self.assertEqual((await self.read_board())['workers'], [])
        self.model.assert_not_called()
        self.start.assert_not_called()
        status, dispatch = await self.post('dispatch', {'goal': 'Polish docs', 'project': str(self.project)})
        self.assertEqual(status, 200, dispatch)
        first_batch = dispatch['batchId']
        board = await self.read_board()
        self.assertEqual(board['capacity'][0], 1)
        first, second = board['workers']
        self.assertEqual((first['status'], first['turns'], first['phase']), ('running', 3, 'executing_tool'))
        self.assertEqual((second['taskKey'], second['stage'], second['status'], second['phase'], second['dependsOn']),
                         ('review', 2, 'queued', 'waiting_stage', ['docs']))
        self.assertEqual(board['batches'][0]['cwd'], str(self.cwd))
        self.assertEqual(board['batches'][0]['status'], 'running')
        self.assertNotIn('result', first)
        first_url = BOARD + '/workers/' + first['workerId']
        detail = await (await self.client.get(first_url)).json()
        self.assertIn('<img ', detail['result'])
        self.assertEqual(detail['changedFiles'], [{'path': 'README.md', 'status': 'modified'}])
        self.assertNotIn('args', detail['toolCalls'][0])
        self.assertNotIn('model', detail)
        status, inspected = await self.post(first['workerId'] + '/inspect')
        self.assertEqual(status, 200)
        self.assertIn('executing_tool', inspected['summary'])
        self.assertEqual((await self.post(first['workerId'] + '/remove'))[0], 409)
        self.assertEqual((await self.post('clear'))[1]['count'], 0)
        runtime = self.start.call_args.args[0]
        run = runtime._workers[first['workerId']]
        run.status = 'done'
        runtime._finalize_worker_terminal(run)
        self.assertEqual(runtime._workers[second['workerId']].status, 'running')
        self.assertEqual((await self.post('clear'))[1]['count'], 0)  # Keep batch evidence until summary is saved.
        run = runtime._workers[second['workerId']]
        run.status = 'failed'
        runtime._finalize_worker_terminal(run)
        self.assertEqual((await self.post(first['workerId'] + '/remove'))[0], 200)
        self.assertEqual((await self.post('clear'))[1]['count'], 1)
        board = await self.read_board()
        self.assertEqual(board['batches'][0]['counts']['done'], 1)
        self.assertEqual(board['batches'][0]['status'], 'partial')
        self.assertTrue(any(event['text'].startswith('Manager: ') for event in board['events']))
        self.assertEqual((await self.client.get(first_url)).status, 404)

        status, dispatch = await self.post('dispatch', {'goal': 'Another batch goal', 'project': str(self.project)})
        self.assertEqual(status, 200, dispatch)
        second_batch = dispatch['batchId']
        worker_ids = [worker['workerId'] for worker in dispatch['workers']]
        self.assertEqual((await self.post(worker_ids[1] + '/stop'))[0], 200)  # Stop queued work.
        self.assertEqual((await self.post(worker_ids[0] + '/stop'))[0], 200)
        self.assertEqual((await self.post(worker_ids[0] + '/stop'))[0], 409)
        self.assertEqual((await self.post('clear'))[1]['count'], 2)
        self.assertEqual(self.start.call_count, 3)

        self.assertEqual(runtime.batch_report_reference(first_batch)[0], runtime.batch_report_reference(second_batch)[0])
        report = await (await self.client.get(f'{BOARD}/batches/{first_batch}/report')).json()
        self.assertIn('Polish docs', report['text'])
        self.assertNotIn('Another batch goal', report['text'])
        report = await (await self.client.get(f'{BOARD}/batches/{second_batch}/report')).json()
        self.assertIn('Another batch goal', report['text'])
        self.assertNotIn('Polish docs', report['text'])

        await self.client.close()
        app = web.Application()
        worker_routes.register_workers(app)
        async with TestClient(TestServer(app)) as client:
            restored = await (await client.get(BOARD)).json()
            self.assertEqual(restored['workers'], [])
            self.assertEqual(restored['batches'][1]['counts']['done'], 1)
            report = await (await client.get(f'{BOARD}/batches/{first_batch}/report')).json()
            self.assertIn('Polish docs', report['text'])
        self.assertEqual(self.model.call_count, 2)
        self.assertEqual(self.start.call_count, 3)

    async def test_validation_and_provider_failure_never_start_workers(self):
        for body, code in (([], 'invalid_request'), ({'goal': {}}, 'invalid_goal'),
                           ({'goal': 'Review docs', 'project': str(self.cwd)}, 'invalid_project')):
            status, payload = await self.post('dispatch', body)
            self.assertEqual((status, payload['errorCode']), (400, code))
        with patch.object(config_store, 'get_superagent_enabled', return_value=False):
            status, payload = await self.post('dispatch', {'goal': 'Review docs', 'project': str(self.project)})
            self.assertEqual((status, payload['errorCode']), (400, 'disabled'))
        self.model.assert_not_called()
        self.model.side_effect = RuntimeError('fixture secret from provider')
        status, payload = await self.post('dispatch', {'goal': 'Review docs', 'project': str(self.project)})
        self.assertEqual((status, payload['errorCode']), (400, 'model_request_failed'))
        self.assertNotIn('fixture secret', json.dumps(payload))
        board = await self.read_board()
        self.assertEqual(board['batches'][0]['status'], 'blocked')
        self.assertNotIn('fixture secret', json.dumps(board))
        report = await (await self.client.get(f"{BOARD}/batches/{payload['batchId']}/report")).json()
        self.assertNotIn('fixture secret', report['text'])
        self.start.assert_not_called()

    async def test_retries_report_persistence_only(self):
        self.model.return_value = '[]'
        with patch.object(SuperAgentRuntime, '_manager_create_summary_session', return_value=None):
            status, payload = await self.post('dispatch', {'goal': 'Review docs', 'project': str(self.project)})
        self.assertEqual((status, payload['errorCode']), (400, 'invalid_plan'))
        batch_id = payload['batchId']
        self.assertEqual((await self.read_board())['batches'][0]['status'], 'save_failed')
        path = f'batches/{batch_id}/retry-report'
        self.assertEqual((await self.post(path))[0], 200)
        self.assertEqual((await self.read_board())['batches'][0]['status'], 'blocked')
        self.assertEqual((await self.post(path))[0], 409)
        self.model.assert_called_once()
        self.start.assert_not_called()

    async def test_planning_is_visible_serialized_and_cancelled_without_replay(self):
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = threading.Event()

        def fixture_model(*args, **kwargs):
            loop.call_soon_threadsafe(entered.set)
            release.wait(5)
            return json.dumps(PLAN)

        self.model.side_effect = fixture_model
        payload = {'goal': 'Review docs', 'project': str(self.project)}
        task = asyncio.create_task(self.post('dispatch', payload))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            board = await self.read_board()
            self.assertTrue(board['planning'])
            self.assertEqual(board['batches'][0]['status'], 'planning')
            self.assertEqual((await self.post('dispatch', payload))[0], 409)
            status, stopped = await self.post('dispatch', {**payload, 'goal': 'sjhp-peace'})
            self.assertEqual((status, stopped['errorCode']), (409, 'terminated'))
        finally:
            release.set()
        self.assertEqual((await task)[1]['errorCode'], 'plan_cancelled')
        self.model.assert_called_once()
        board = await self.read_board()
        self.assertFalse(board['planning'])
        self.assertEqual(board['batches'][0]['status'], 'aborted')
        self.start.assert_not_called()

    async def test_orphan_worker_and_planner_recover_without_dispatch(self):
        batch = SuperAgentBatch(batch_id='b-orphan', user_goal='Abandoned plan', cwd=str(self.cwd), dispatch_closed=False)
        (self.ctrl / 'board_state.json').write_text(json.dumps({'batches': [batch.to_dict()]}), encoding='utf8')
        worker = WorkerSpec(worker_id='w-orphan', name='docs-worker', task='Review README', status='running')
        (self.ctrl / 'worker-w-orphan.json').write_text(json.dumps(worker.to_dict()), encoding='utf8')
        board = await self.read_board()
        self.assertEqual(board['workers'][0]['status'], 'aborted')
        self.assertTrue(board['workers'][0]['interrupted'])
        self.assertEqual(board['batches'][0]['status'], 'blocked')
        self.model.assert_not_called()
        self.start.assert_not_called()

    async def test_router_truncation_escalation_prose_json_and_model_fallback(self):
        from model_capabilities import AnalyzerOutputTruncated

        calls = []

        def flaky_model(*args, **kwargs):
            calls.append(kwargs.get('max_tokens'))
            if len(calls) == 1:
                raise AnalyzerOutputTruncated('max_output_tokens')
            return '以下是计划：\n```json\n' + json.dumps(PLAN) + '\n```\n完成。'

        self.model.side_effect = flaky_model
        # Default model missing from available list still falls back to available text model.
        with patch.object(config_store, 'get_default_model', return_value=('missing', 'gone')):
            status, body = await self.post('dispatch', {'goal': 'Review docs', 'project': str(self.project)})
        self.assertEqual(status, 200, body)
        self.assertEqual(calls, [4096, 8192])
        self.assertEqual(len(body['workers']), 2)

        # Timeout reports a clear safe Chinese reason without leaking credentials/URLs.
        self.model.side_effect = TimeoutError('secret-url-must-not-leak')
        status2, body2 = await self.post('dispatch', {'goal': 'Slow goal', 'project': str(self.project)})
        self.assertEqual(status2, 400)
        self.assertEqual(body2['errorCode'], 'model_request_failed')
        self.assertIn('超时', body2['error'])
        self.assertNotIn('secret-url', body2['error'])

    async def test_attention_awaiting_answer_followup_and_review_lifecycle(self):
        status, body = await self.post('dispatch', {'goal': 'Clarify and edit docs', 'project': str(self.project)})
        self.assertEqual(status, 200, body)
        wid = body['workers'][0]['workerId']
        rt = self.start.call_args_list[0].args[0]
        run = rt._workers[wid]

        # 1. Worker requests human clarification via TASK_NEED_INPUT -> enters awaiting_answer without blocking stage 2.
        run.result_text = '需要确认接口兼容策略。\nTASK_NEED_INPUT: 是否保留旧的 v1 参数？'
        run.result_marker = 'TASK_NEED_INPUT: 是否保留旧的 v1 参数？'
        run.last_stop_reason = 'stop'
        rt._settle_worker_result(run)

        board = await self.read_board()
        w_row = next(w for w in board['workers'] if w['workerId'] == wid)
        self.assertEqual(w_row['status'], 'awaiting_answer')
        self.assertEqual(w_row['attentionQuestion'], '是否保留旧的 v1 参数？')
        self.assertFalse(w_row['clearable'])
        self.assertEqual(board['batches'][0]['status'], 'awaiting_answer')
        self.assertEqual(board['batches'][0]['counts']['awaitingAnswer'], 1)
        stage2 = next(w for w in board['workers'] if w['workerId'] != wid)
        self.assertEqual(stage2['status'], 'queued')  # still waiting, not failed/blocked

        # 2. User replies via /followup -> re-queues worker with followupContext and increments followupRounds.
        st_f, res_f = await self.post(f'{wid}/followup', {'message': '保留旧参数并加日志'})
        self.assertEqual(st_f, 200, res_f)
        self.assertEqual(res_f['mode'], 'requeue')
        self.assertEqual(run.followup_rounds, 1)
        self.assertEqual(run.plan['followupContext']['previousQuestion'], '是否保留旧的 v1 参数？')
        self.assertEqual(run.plan['followupContext']['message'], '保留旧参数并加日志')
        self.assertEqual(self.start.call_count, 2)

        # 3. Worker settles as done -> needsReview is True until user approves via /review.
        run.result_text = '已兼容旧参数。\nTASK_COMPLETE: 已完成文档与参数兼容'
        run.result_marker = 'TASK_COMPLETE: 已完成文档与参数兼容'
        run.last_stop_reason = 'stop'
        rt._settle_worker_result(run)

        board2 = await self.read_board()
        w_done = next(w for w in board2['workers'] if w['workerId'] == wid)
        self.assertEqual(w_done['status'], 'done')
        self.assertTrue(w_done['needsReview'])

        st_r, res_r = await self.post(f'{wid}/review')
        self.assertEqual(st_r, 200, res_r)
        self.assertFalse(res_r['worker']['needsReview'])

        # 4. In-place follow-up on a finished worker iterates again cleanly.
        st_f2, res_f2 = await self.post(f'{wid}/followup', {'message': '顺便补一条中文注释'})
        self.assertEqual(st_f2, 200, res_f2)
        self.assertEqual(run.followup_rounds, 2)

    async def test_remote_bridge_superagent_dispatch_reply_and_summary(self):
        from bridge_services import BridgeServices

        replies: list[str] = []

        class FakeBridge:
            running = True
            authorized = True
            notify_task = True
            def is_running(self): return True
            def reply(self, text): replies.append(text)
            def reply_card(self, title, body, **_kw): replies.append(f'[{title}] {body}')

        bridges = BridgeServices()
        bridges.phone = FakeBridge()
        bridges.bind_superagent(self.client.app[worker_routes.SUPERAGENT_BRIDGE_KEY])

        # 1. /sa <goal> dispatches remotely without requiring an active desktop chat session
        await bridges._command(bridges.phone, '/sa 检查 README 标题')
        self.assertTrue(any('正在制定计划' in r for r in replies))
        self.assertTrue(any('已派发 2 个 Worker' in r for r in replies))

        # 2. Worker asks a question -> pushed to remote bridge
        rt = self.start.call_args_list[0].args[0]
        run = next(iter(rt._workers.values()))
        run.result_text = 'TASK_NEED_INPUT: 要顺便更新目录吗？'
        run.result_marker = 'TASK_NEED_INPUT: 要顺便更新目录吗？'
        run.last_stop_reason = 'stop'
        rt._settle_worker_result(run)
        self.assertTrue(any('等待确认' in r and '要顺便更新目录吗？' in r for r in replies))

        # 3. /sa status lists pending attention; /sa reply resumes worker
        replies.clear()
        await bridges._command(bridges.phone, '/sa status')
        self.assertTrue(any('待确认 1' in r for r in replies))

        replies.clear()
        await bridges._command(bridges.phone, '/sa reply 要，顺便更新目录')
        self.assertTrue(any('已回复 Worker' in r for r in replies))
        self.assertEqual(run.followup_rounds, 1)
