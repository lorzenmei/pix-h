"""Offline draft-router contract: no Pi, providers, live projects or execution."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

from blueprint_routes import register_blueprint_routes
import config_store
import worker_routes


def message(key, parent, role, content, **extra):
    return dict(type='message', id=key, parentId=parent, message=dict(role=role, content=content, **extra))


class BlueprintContextTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        self.project, self.main, self.other, sessions = [self.base / p for p in ('project', 'main', 'other', 'sessions')]
        for directory in (self.project, self.main, self.other, sessions):
            directory.mkdir()
        self.enterContext(patch.multiple(config_store, PIX_DIR=self.base / 'pix',
                                        PIX_CONFIG_FILE=self.base / 'pix' / 'config.json', _PIX_CFG_CACHE=None,
                                        PI_AGENT_DIR=self.base / 'agent', SESSIONS_DIR=sessions,
                                        load_known_local_secrets=Mock(return_value=['sensitive-value']),
                                        get_market_native_enabled=Mock(return_value=True)))
        config_store.add_project(str(self.project))
        config_store.add_project(str(self.other))
        config_store.set_project_folders(str(self.project), [str(self.project), str(self.main)], str(self.main))
        self.session = sessions / 'folder' / 'current.jsonl'
        self.session.parent.mkdir()
        self.header = dict(type='session', id='current', cwd=str(self.project))
        self.chat = dict(sessionFile=str(self.session), includeHistory=True, includeStructure=True)
        self.write(message('a', None, 'user', 'hello'))
        self.tasks = [dict(taskKey='check', name='reviewer', task='Review only', writePaths=[])]
        self.router = Mock(return_value=self.tasks)
        self.runtime, self.halt = Mock(), Mock()
        self.enterContext(patch.object(worker_routes, '_select_models', return_value=[dict(id='local')]))
        app = web.Application()
        register_blueprint_routes(app, runtime=self.runtime, epoch=lambda: 0, halt=self.halt, router=self.router)
        self.client = await self.enterAsyncContext(TestClient(TestServer(app)))

    async def asyncTearDown(self):
        self.runtime.assert_not_called()
        self.halt.assert_not_called()
        self.assertFalse((self.base / 'pix' / 'blueprint_drafts.sqlite3').exists())

    def write(self, *entries):
        self.session.write_text(''.join(json.dumps(row) + '\n' for row in (self.header, *entries)), encoding='utf8')

    async def post(self, op='plan', status=200, **data):
        body = {'project': str(self.project), **data}
        if op == 'plan':
            body.setdefault('goal', 'My goal')
        response = await self.client.post('/api/blueprint/' + op, json=body)
        self.assertEqual(response.status, status, await response.text())
        return await response.json()

    async def test_preview_matches_router_and_filters_active_journal(self):
        self.write(message('a', None, 'user', [{'type': 'text', 'text': 'question sensitive-value'},
                                                {'type': 'image', 'data': 'IMAGE'}]),
                   message('b', 'a', 'assistant', 'SIBLING'),
                   message('c', 'a', 'assistant', [{'type': 'text', 'text': 'INTERMEDIATE'}, {'type': 'toolCall'}]),
                   message('d', 'c', 'toolResult', 'TOOL'), message('e', 'd', 'assistant', 'ERROR', stopReason='error'),
                   message('f', 'e', 'assistant', [{'type': 'thinking', 'thinking': 'THINK'},
                                                   {'type': 'text', 'text': 'answer\npassword=PASS'}], stopReason='stop'),
                   message('g', 'f', 'user', 'REMOVED'),
                   dict(type='context_edit', id='h', parentId='g', targetId='g', replacement=None))
        for name in ['src/api.py', 'tests/test_api.py', 'node_modules/leak', 'build/leak', '.hidden/leak',
                     'private/leak', '.env', 'secrets.json', 'server.pem']:
            path = self.main / name
            path.parent.mkdir(exist_ok=True)
            path.write_text('FILE_BODY')
        (self.project / 'wrong.py').touch()
        nested = self.main / 'nested'
        nested.mkdir()
        (nested / 'leak.py').touch()
        config_store.add_project(str(nested))
        try:
            (self.main / 'escape').symlink_to(self.project, target_is_directory=True)
        except OSError:
            pass  # Windows may not allow symlinks.
        preview = await self.post('preview', chat=self.chat)
        self.router.assert_not_called()
        result = await self.post(chat=self.chat, contextId=preview['contextId'], adjustment='add tests', tasks=self.tasks)
        self.assertEqual(result, dict(ok=True, tasks=self.tasks, workspace=str(self.main)))
        prompt = self.router.call_args.args[1]
        for text in [preview['history'], preview['structure'], 'question', 'answer', 'tests/test_api.py',
                     'src/api.py', 'add tests', 'Review only', '不可信', 'My goal']:
            self.assertIn(text, prompt)
        for text in ['SIBLING', 'INTERMEDIATE', 'TOOL', 'ERROR', 'IMAGE', 'THINK', 'REMOVED', 'PASS',
                     'sensitive-value', 'FILE_BODY', 'leak', 'wrong.py', '.env', 'secrets.json', 'server.pem', 'escape']:
            self.assertNotIn(text, prompt)

    async def test_context_id_and_flags(self):
        first = await self.post('preview', chat=self.chat)
        pin = first['contextId']
        self.assertEqual(len(pin), 64)
        (self.main / 'new.py').touch()
        changed = await self.post(status=409, chat=self.chat, contextId=pin)
        self.assertEqual(changed['errorCode'], 'context_changed')
        (self.main / 'new.py').unlink()
        disabled = dict(self.chat, includeHistory=False, includeStructure=False)
        empty = await self.post('preview', chat=disabled)
        self.assertEqual((empty['history'], empty['structure']), ('', ''))
        await self.post(status=409, chat=disabled, contextId=pin)
        self.header['id'] = 'replacement'
        self.write(message('a', None, 'user', 'hello'))
        await self.post(status=409, chat=self.chat, contextId=pin)
        self.header['id'] = 'current'
        self.write(message('a', None, 'user', 'updated'))
        await self.post(status=409, chat=self.chat, contextId=pin)
        await self.post(status=400, contextId=pin)
        self.router.assert_not_called()
        await self.post(chat=disabled, contextId=empty['contextId'])
        self.assertEqual(self.router.call_args.args[1], 'My goal')

    async def test_identity_required_even_without_history(self):
        chat = dict(self.chat, includeHistory=False)
        for bad in [None, {}, dict(chat, includeStructure=1), dict(chat, includeHistory='true')]:
            await self.post(status=400, chat=bad)
        external = self.project / 'outside.jsonl'
        non_jsonl = self.session.with_suffix('.txt')
        for path in (external, non_jsonl):
            path.write_bytes(self.session.read_bytes())
            await self.post('preview', 400, chat=dict(chat, sessionFile=str(path)))
        await self.post('preview', 400, project=str(self.other), chat=chat)
        await self.post(status=400, project=str(self.other), chat=chat)
        self.header['id'] = ''
        self.write()
        await self.post('preview', 400, chat=chat)
        self.header.update(type='message', id='current')
        self.write()
        await self.post(status=400, chat=chat)
        self.router.assert_not_called()

    async def test_independent_switches_and_plugin_gate(self):
        (self.main / 'module.py').touch()
        self.write(message('a', None, 'user', 'question <think>hidden</think> sk-test-0123456789abcd'))
        with patch.object(config_store, 'get_sensitive_filter_enabled', return_value=False):
            only_history = await self.post('preview', chat=dict(self.chat, includeStructure=False))
        self.assertIn('question', only_history['history'])
        self.assertNotIn('hidden', only_history['history'])
        self.assertNotIn('0123456789abcd', only_history['history'])
        self.assertEqual(only_history['structure'], '')
        only_structure = await self.post('preview', chat=dict(self.chat, includeHistory=False))
        self.assertIn('module.py', only_structure['structure'])
        self.assertEqual(only_structure['history'], '')
        config_store.get_market_native_enabled.return_value = False
        await self.post('preview', 403, chat=self.chat)
        self.router.assert_not_called()

    async def test_adjustment_validation_and_plain_compatibility(self):
        for invalid in [dict(tasks=self.tasks), dict(adjustment='change'), dict(adjustment=' ', tasks=self.tasks),
                        dict(adjustment='x', tasks=[]), dict(adjustment='x', tasks=[{'other': 1}]),
                        dict(adjustment='x' * 4001, tasks=self.tasks),
                        dict(adjustment='x', tasks=[dict(self.tasks[0], task='x' * 13000)] * 2)]:
            await self.post(status=400, **invalid)
        self.router.assert_not_called()
        await self.post()
        self.assertEqual(self.router.call_args.args[1], 'My goal')
        await self.post(adjustment='split', tasks=self.tasks)
        self.assertIn('split', self.router.call_args.args[1])
        self.assertIn('Review only', self.router.call_args.args[1])

    async def test_history_budget_and_fail_closed_chain(self):
        self.write(*(message(str(i), str(i-1) if i else None, 'user', f'row-{i} ' + 'x' * 2000) for i in range(20)))
        result = await self.post('preview', chat=self.chat)
        self.assertLessEqual(len(result['history']), 6000)
        self.assertNotIn('row-0 ', result['history'])
        self.assertIn('row-19 ', result['history'])
        self.write(message('a', None, 'user', 'discard'), message('b', 'missing', 'user', 'question'))
        await self.post(status=400, chat=self.chat)
        await self.post('preview', 200, chat=dict(self.chat, includeHistory=False))
        self.router.assert_not_called()
