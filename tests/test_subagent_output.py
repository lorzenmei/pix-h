"""Bounded local results and MCP -> inspector integration without a live Pi."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from aiohttp import web

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths
setup_paths(ROOT)
import advanced_routes
import builtin_plugins_bridges as bridge
import config_store
import pi_backend
import subagent_manager
import subagent_mcp_server as mcp


class SubagentOutputTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ctrl = self.root / 'subagent'
        self.session = str(self.root / 'sessions' / 'owner.jsonl')
        self.secret = 'fixture-only-private-value'
        self.enterContext(patch.dict(os.environ, PIX_SUBAGENT_DIR=str(self.ctrl), PIX_CONFIG_PATH=str(self.root / 'cfg.json')))
        self.enterContext(patch.multiple(config_store, PIX_DIR=self.root, SESSIONS_DIR=self.root / 'sessions',
            get_sensitive_filter_enabled=lambda: True, get_default_model=lambda: ('mock', 'check'),
            load_known_local_secrets=lambda: [self.secret], load_pix_config=lambda: {}))
        self.enterContext(patch.dict(mcp._DISPATCHES, clear=True))
        app = web.Application()
        advanced_routes.register_advanced_routes(app)
        self.handler = next(r.handler for r in app.router.routes() if r.method == 'GET' and r.resource.canonical.endswith('/subagents'))

    async def get(self, aid='', **query):
        response = await self.handler(SimpleNamespace(query={'sessionFile': self.session, 'agentId': aid, **query}))
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        return json.loads(response.text)

    async def test_mcp_dispatch_and_scoped_read(self):
        first = '开头' + '文' * 31000
        output = first + '\n\n' + '🙂' * 30000 + self.secret + ' saved ending'
        events, finished = [], threading.Event()
        def emit(name, message):
            events.append((name, message))
            finished.set()
        owner = SimpleNamespace(_proc=SimpleNamespace(pid=os.getppid(), returncode=None), cwd=str(self.root), session_file=self.session)
        other = SimpleNamespace(_proc=None, cwd=str(self.root), session_file=str(self.root / 'sessions' / 'other.jsonl'))
        hub = SimpleNamespace(current=other, sessions=[other, owner])
        host = SimpleNamespace(active_hubs=[hub], bus=SimpleNamespace(emit=emit))
        self.enterContext(patch.object(bridge, 'HOST_REF', [host]))
        self.enterContext(patch.object(pi_backend, 'resolve_pi_argv', return_value=['mock']))
        self.enterContext(patch.object(pi_backend, 'build_rpc_args', return_value=[]))
        self.enterContext(patch.object(subagent_manager, 'load_experts', return_value={}))
        def run(argv, args, cwd, state, max_turns):
            state.update(status='done', result=output)
        def dispatch(path, timeout_s):
            req = json.loads(path.read_text(encoding='utf8'))
            self.assertNotIn('parentSessionFile', req)
            return bridge._start_child(self.ctrl, {}, threading.Lock(), req, 'sa-1a2b3c4d')
        with patch.object(mcp, '_read_json', dispatch), patch.object(bridge, '_run_child_process', run):
            ack = json.loads(mcp.tool_dispatch_subagent({'task': 'check', 'expert': 'worker', 'parentSessionFile': other.session_file}))
            self.assertTrue(finished.wait(timeout=3))
        aid = ack['childId']
        self.assertEqual([e[0] for e in events], ['subagent_settled'])
        callback = events[0][1]['result']
        self.assertLessEqual(len(callback), 32000)
        self.assertTrue(callback.startswith(first + '\n\n[Result truncated.'))
        listed = json.loads(mcp.tool_list_subagents({}))['recent']
        self.assertEqual(listed[0]['result'], callback)
        self.assertNotIn('requestId', listed[0])
        self.assertNotIn(self.session, str(listed))
        mcp._DISPATCHES[aid] = 'other-client'
        self.assertEqual(json.loads(mcp.tool_list_subagents({'childId': aid}))['recent'], [])
        self.assertEqual([a['id'] for a in (await self.get())['agents']], [aid])
        detail = (await self.get(aid))['agent']
        self.assertEqual(len(detail['output']), 16000)
        self.assertTrue(detail['outputTruncated'] and detail['callbackTruncated'])
        self.assertFalse(detail['storageTruncated'])
        full = (await self.get(aid, full='1'))['agent']
        self.assertEqual(full['output'], output.replace(self.secret, '[REDACTED_SECRET]'))
        self.assertFalse(full['outputTruncated'])
        self.assertNotIn(self.secret, (self.ctrl / 'agents' / f'{aid}.json').read_text(encoding='utf8'))
        with self.assertRaises(web.HTTPNotFound):
            await self.get(aid, sessionFile=other.session_file, full='1')
        self.assertEqual(bridge._subagent_parent(-1), ('', ''))

    async def test_full_output_live_filter_and_size_protection(self):
        aid = 'sub_test'
        path = self.ctrl / 'agents' / f'{aid}.json'
        path.parent.mkdir(parents=True)
        raw = 'x' * 15995 + self.secret + 'y' * 270000
        path.write_text(json.dumps({'id': aid, 'parentSessionFile': self.session, 'lastOutput': raw,
                                    'transcript': [{'thinking': 'private'}], 'cwd': 'hidden'}), encoding='utf8')
        preview = (await self.get(aid))['agent']
        self.assertTrue(preview['output'].endswith('[REDA'))
        record = (await self.get(aid, full='1'))['agent']
        self.assertTrue(record['storageTruncated'])
        self.assertEqual(len(record['output']), 256 * 1024)
        for field in (self.secret, 'transcript', 'cwd', 'parentSessionFile'):
            self.assertNotIn(field, str(record))
        for bad in ('', '../sub_test', 'sa-../sub_test'):
            with self.assertRaises(web.HTTPBadRequest):
                await self.get(bad, full='1')
        path.write_text(json.dumps({'id': aid, 'parentSessionFile': self.session, 'lastOutput': 'a' * 32000}), encoding='utf8')
        self.assertTrue((await self.get(aid))['agent']['storageTruncated'])
        with path.open('wb') as stream:
            stream.truncate(8 * 1024 * 1024 + 1)
        with self.assertRaises(web.HTTPNotFound):
            await self.get(aid, full='1')

    def test_mcp_list_aggregate_limit_and_focused_callback(self):
        self.ctrl.mkdir()
        for aid in ('sa-00000001', 'sa-00000002'):
            mcp._DISPATCHES[aid] = 'fixture'
            bridge._atomic_write(self.ctrl / f'done-{aid}.json', {'childId': aid, 'requestId': 'fixture',
                'status': 'done', 'result': 'z' * 25000, 'lastOutput': 'not for model', 'parentSessionFile': self.session})
        listing = json.loads(mcp.tool_list_subagents({}))['recent']
        self.assertEqual(sum(len(row.get('result', '')) for row in listing), 25000)
        self.assertIn('notice', listing[1])
        self.assertNotIn('not for model', str(listing))
        focused = json.loads(mcp.tool_list_subagents({'childId': 'sa-00000001'}))['recent']
        self.assertEqual(len(focused[0]['result']), 25000)

    def test_mcp_fallback_and_bounds(self):
        self.assertEqual(bridge._callback_output('a' * 32000), 'a' * 32000)
        single = bridge._callback_output('a' * 33000)
        self.assertEqual(len(single), 32000)
        self.assertIn('truncated', single)
