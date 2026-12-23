"""Offline API tests: resolve the real worker routes in memory, without sockets or Pi."""
import asyncio
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from aiohttp import StreamReader, web
from aiohttp.test_utils import make_mocked_request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import config_store
import worker_routes
from superagent_runtime import SuperAgentRuntime


class BlueprintTemplatesTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = root = Path(self.enterContext(TemporaryDirectory()))
        agent, store = root / 'agent', root / 'pix'
        self.enterContext(patch.dict(os.environ, PIX_SUPERAGENT_DIR=str(root / 'workers'),
                                     PI_CODING_AGENT_DIR=str(agent)))
        self.enterContext(patch.multiple(
            config_store, HOME=root, PIX_DIR=store, PIX_CONFIG_FILE=store / 'config.json',
            _PIX_CFG_CACHE=None, PI_AGENT_DIR=agent, SESSIONS_DIR=root / 'sessions',
            AUTH_FILE=agent / 'auth.json', MODELS_FILE=agent / 'models.json', SETTINGS_FILE=agent / 'settings.json'))
        self.project, self.workspace, self.other = [str(root / p) for p in ('project', 'main', 'other')]
        for folder in (self.project, self.workspace, self.other):
            Path(folder).mkdir()
        for project in (self.project, self.other):
            config_store.add_project(project)
        config_store.set_project_folders(self.project, [self.project, self.workspace], self.workspace)
        self.discovery = self.enterContext(patch('composer_add_routes.discover_local_skills', return_value=[]))
        blocked = Mock(side_effect=AssertionError('unexpected model, process or network access'))
        for target in ('subprocess.Popen', 'socket.socket.connect', 'worker_routes._select_models',
                       'worker_routes._router_request', 'superagent_runtime.SuperAgentRuntime._start_worker'):
            self.enterContext(patch(target, blocked))
        self.addCleanup(blocked.assert_not_called)
        self.service = self.enterContext(patch.object(worker_routes, 'SuperAgentRuntime'))
        self.app = web.Application()
        worker_routes.register_workers(self.app)
        self.app.freeze()
        self.task = dict(taskKey='api', name='backend-worker', task='实现 {{模块}}',
                         writePaths=['{{目录}}/api.py'], retryGuidance='检查 {{模块}}', acceptance=['pytest'])
        self.doc = dict(format='pix-blueprint/v1', title='API 示例', goal='开发 {{模块}}', maxParallel=2,
                        tasks=[self.task, dict(taskKey='check', name='review', task='检查', stage=2,
                                               dependsOn=['api'], writePaths=[])])
        self.values = {'模块': ' 订单 ', '目录': 'src'}

    async def post(self, op, status=200, *, raw=None, **kw):
        if raw is None:
            raw = json.dumps({'project': self.project, **kw}, ensure_ascii=False).encode()
        payload = StreamReader(Mock(_reading_paused=False), 65536, loop=asyncio.get_running_loop())
        payload.feed_data(raw)
        payload.feed_eof()
        path = '/api/blueprint/launch' if op == 'launch' else '/api/blueprint/templates/' + op
        request = make_mocked_request('POST', path, app=self.app, payload=payload,
                                      headers={'Content-Type': 'application/json'})
        match = await self.app.router.resolve(request)
        self.assertIsNone(match.http_exception)
        response = await match.handler(request)
        data = json.loads(response.body)
        self.assertEqual(response.status, status, data)
        if status == 200:
            self.assertTrue(data['ok'])
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
        else:
            self.assertTrue(data['error'])
        return data

    async def custom(self, **kw):
        return [t for t in (await self.post('list', **kw))['templates'] if not t['builtin']]

    async def test_project_scoped_export_import_render_and_delete(self):
        key = (await self.post('save', document=self.doc))['id']
        item, = await self.custom()
        self.assertEqual((item['id'], item['taskCount'], item['parameters']), (key, 2, ['模块', '目录']))
        self.assertEqual(await self.custom(project=self.other), [])
        for op in ('get', 'render', 'delete'):
            await self.post(op, 404, project=self.other, id=key, values=self.values)
        exported = (await self.post('get', id=key))['document']
        self.assertEqual(exported, self.doc)
        copy = (await self.post('save', project=self.other, document=exported))['id']
        self.assertNotEqual(copy, key)
        for project, template, workspace in ((self.project, key, self.workspace), (self.other, copy, self.other)):
            plan = (await self.post('render', id=template, project=project, workspace=self.project,
                                    values=self.values))['plan']
            task = dict(self.task, task='实现 订单', writePaths=['src/api.py'], retryGuidance='检查 订单')
            self.assertEqual(plan, dict(goal='开发 订单', workspace=workspace, maxParallel=2,
                                        tasks=[task, self.doc['tasks'][1]]))
        await self.post('delete', id=key)
        await self.post('delete', 404, id=key)
        await self.post('get', 404, id=key)
        self.assertEqual(await self.custom(), [])
        self.assertEqual((await self.post('get', project=self.other, id=copy))['document'], exported)
        self.service.assert_not_called()

    async def test_builtins_are_read_only_reusable_plans(self):
        builtins = {t['id']: t for t in (await self.post('list'))['templates'] if t['builtin']}
        for key, param, count in [('pix-release', '版本', 2), ('dsh-review', '插件', 3)]:
            self.assertEqual(builtins[key]['parameters'], [param])
            await self.post('delete', 404, id=key)
            before = (await self.post('get', id=key))['document']
            for value in ('alpha', 'beta'):
                plan = (await self.post('render', id=key, values={param: value}))['plan']
                self.assertEqual(len(plan['tasks']), count)
                self.assertIn(value, plan['goal'])
                self.assertNotIn('{{', json.dumps(plan))
                self.assertTrue(all(t['writePaths'] == [] for t in plan['tasks']))
            self.assertEqual((await self.post('get', id=key))['document'], before)
        self.service.assert_not_called()

    async def test_gate_and_registered_project_required_on_every_route(self):
        for enabled, code in [(True, 400), (False, 403)]:
            config_store.set_market_native_enabled('pix-blueprint', enabled)
            for op in ('list', 'get', 'save', 'delete', 'render', 'extract', 'skills'):
                await self.post(op, code, project=self.workspace if enabled else self.project,
                                id='pix-release', document=self.doc, values={'版本': '1'}, batchId='missing')
        self.discovery.assert_not_called()
        self.service.assert_not_called()

    async def test_invalid_documents_and_limits_never_persist(self):
        for raw in (b'{', b'[]', b'\xff'):
            await self.post('save', 400, raw=raw)
        await self.post('save', 413, raw=b' ' * (1024 * 1024 + 1))
        for change in (dict(format='pix-blueprint/v2'), dict(title=' '), dict(goal=''), dict(tasks=[]),
                       dict(workspace=self.other), dict(sessionFile='private'), dict(batchId='old'),
                       dict(tasks=[self.task, self.task]), dict(goal='{{bad slot}}'), dict(goal='{{missing'),
                       dict(goal='{{x}}' * 129), dict(goal=''.join('{{%s}}' % n for n in range(25)))):
            with self.subTest(fields=list(change)):
                await self.post('save', 400, document=dict(self.doc, **change))
        for limit in (True, 0, 17, '1', 1.5):
            await self.post('save', 400, document=dict(self.doc, maxParallel=limit))
        for change in (dict(name='{{名称}}'), dict(acceptance=['pytest {{参数}}']), dict(acceptance=['echo test']),
                       dict(dependsOn=['api']), dict(stage=2), dict(model={}), dict(cwd=self.other),
                       dict(status='done'), dict(verification=[]), dict(permissions=['write'])):
            with self.subTest(task=change):
                await self.post('save', 400, document=dict(self.doc, tasks=[dict(self.task, **change)]))
        tasks = [dict(taskKey=str(i), name='worker', task='测' * 16000) for i in range(12)]
        await self.post('save', 413, document=dict(self.doc, tasks=tasks))
        self.assertEqual(await self.custom(), [])

    async def test_parameters_and_paths_checked_before_and_after_expansion(self):
        key = (await self.post('save', document=self.doc))['id']
        for values in (None, [], {}, {'模块': 'a'}, dict(self.values, extra='x')):
            await self.post('render', 400, id=key, values=values)
        for value in (' ', 3, 'a\nb', 'a\rb', '{{目录}}', 'x}}', '\0', 'x' * 513):
            await self.post('render', 400, id=key, values=dict(self.values, 模块=value))
        for path in ('../out', r'src\..\out', '/root', r'C:\outside', r'\\host\share', 'src/*', 'a:b'):
            with self.subTest(path=path):
                invalid = dict(self.task, writePaths=[path])
                await self.post('save', 400, document=dict(self.doc, tasks=[invalid]))
                await self.post('render', 400, id=key, values=dict(self.values, 目录=path))
        await self.post('render', 400, id=key, values=dict(self.values, 目录='a' * 512))
        self.assertEqual((await self.post('get', id=key))['document'], self.doc)
        Path(self.workspace).rmdir()
        await self.post('render', 400, id=key, values=self.values)

    async def test_unresolved_parameters_block_direct_launch_before_runtime(self):
        plain = dict(name='review', task='review', taskKey='review', writePaths=[])
        for field in ('goal', 'name', 'task', 'retryGuidance', 'writePaths', 'acceptance'):
            with self.subTest(field=field):
                body = dict(requestId=str(uuid4()), workspace=self.workspace, goal='review', tasks=[plain.copy()])
                value = '{{版本}}'
                if field == 'goal':
                    body[field] = value
                elif field == 'writePaths':
                    body['tasks'][0][field] = [value]
                elif field == 'acceptance':
                    body['tasks'][0][field] = ['pytest ' + value]
                else:
                    body['tasks'][0][field] = value
                result = await self.post('launch', 400, **body)
                # Direct test-runner syntax is checked before the placeholder guard.
                expected = 'invalid_plan' if field == 'acceptance' else 'unfilled_parameters'
                self.assertEqual(result['errorCode'], expected)
        self.service.assert_not_called()

    async def test_skill_excerpts_use_only_discovered_temporary_files(self):
        path = self.root / 'fixture' / 'SKILL.md'
        path.parent.mkdir()
        path.write_text('示' * 4000 + 'tail', encoding='utf-8-sig')
        self.discovery.return_value = [dict(name='demo', path=str(path))]
        config_store.set_skills_mode('off')
        await self.post('skills', 403)
        await self.post('skills', 403, name='demo')
        self.discovery.assert_not_called()
        config_store.set_skills_mode('ask')
        self.assertEqual(await self.post('skills'), dict(ok=True, skills=['demo']))
        self.discovery.assert_called_once_with(use_cache=False)
        await self.post('skills', 404, name=str(path))
        self.assertEqual(await self.post('skills', name='demo'), dict(ok=True, excerpt='示' * 4000, truncated=True))
        path.write_text('fresh', encoding='utf-8')
        self.assertEqual(await self.post('skills', name='demo'), dict(ok=True, excerpt='fresh', truncated=False))
        wrong = path.rename(path.with_name('README.md'))
        await self.post('skills', 400, name='demo')
        self.discovery.return_value = [dict(name='demo', path=str(wrong))]
        await self.post('skills', 400, name='demo')
        self.service.assert_not_called()

    async def test_extract_requires_real_runtime_completion_and_verified_evidence(self):
        self.enterContext(patch('superagent_runtime.resolve_pi_argv', return_value=['fixture']))
        self.enterContext(patch.object(config_store, 'get_superagent_role_models', return_value={}))
        self.enterContext(patch.object(SuperAgentRuntime, '_schedule_dispatch'))
        rt = self.service.return_value = SuperAgentRuntime()
        self.enterContext(patch.object(rt, '_manager_create_summary_session', return_value=str(self.root / 'report')))
        await self.post('extract', 404, batchId='unknown')  # Initialize worker service before admission.
        goal = '订单接口\n离线验收'
        task = dict(self.task, task='实现订单', writePaths=['src/api.py'], retryGuidance='检查订单')
        for verified in (False, True):
            batch = rt.begin_batch(goal, self.workspace, planning=True, max_parallel=2)
            bid = batch.batch_id
            result = rt.submit_plan(bid, [task])
            self.assertTrue(result['ok'], result)
            await self.post('extract', 409, batchId=bid)
            worker, = rt._batch_workers[bid]
            worker.status = 'done'
            worker.result_text = 'private result'
            worker.plan.update(humanPriority=True, repairChecks=['private'])
            if verified:
                worker.verification = [dict(command='pytest', startedAt=10, exitCode=0)]
            batch.dispatch_closed = True
            rt._check_batch_completion(bid)
            self.assertEqual(batch.notice['requiredChecks'], 1)
            self.assertEqual(batch.notice['verifiedCount'], int(verified))
            if not verified:
                await self.post('extract', 409, batchId=bid)
                continue
            await self.post('extract', 404, project=self.other, batchId=bid)
            worker.needs_review = True
            await self.post('extract', 409, batchId=bid)
            worker.needs_review = False
            self.assertEqual(await self.custom(), [])
            key = (await self.post('extract', batchId=bid))['id']
            document = (await self.post('get', id=key))['document']
            self.assertEqual(document, dict(format='pix-blueprint/v1', title='订单接口', goal=goal,
                                            maxParallel=2, tasks=[dict(task, name=worker.name)]))
            plan = (await self.post('render', id=key, values={}))['plan']
            self.assertEqual(plan['workspace'], self.workspace)
            self.assertEqual(plan['tasks'], document['tasks'])
