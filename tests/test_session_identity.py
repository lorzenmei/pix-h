"""Server-side journal identity checks, independent of the desktop renderer."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import config_store
import pix_web_server as server
from bridge_services import BridgeServices
from conversation_hub import ConversationHub, SessionIdentity


class Pi(server.AsyncPiSession):
    """Keep real response handling and JSONL writes, without launching the CLI."""
    async def start(self, project, session_file, **_):
        self.project = self.cwd = project
        self.expected_session = SessionIdentity(project, session_file)
        self.session_file = session_file
        self.online = True
        self.writes = []
        stdin = SimpleNamespace(write=lambda line: self.writes.append(json.loads(line)), drain=AsyncMock())
        self._proc = SimpleNamespace(stdin=stdin, returncode=None)
        return True, ''

    async def state(self, file='', sid='', command='get_state'):
        await self._handle_record({'type': 'response', 'success': True, 'command': command,
                                   'data': {'sessionFile': file, 'sessionId': sid}})

    async def stop(self, **_):
        self.online = False


class IdentityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(config_store, PIX_DIR=self.root, PI_AGENT_DIR=self.root,
                                         PIX_CONFIG_FILE=self.root / 'config.json', IS_TEST_MODE=True, create=True))
        self.enterContext(patch.object(ConversationHub, '_adoptable', {}))
        self.hub = ConversationHub(AsyncMock(), Pi)
        self.addAsyncCleanup(self.hub.close, keep_running=False)

    async def test_new_chat_pins_first_file_then_blocks_drift_even_after_matching_reply(self):
        s = await self.hub.select('p', 'previous.jsonl', True, view=1)
        self.assertEqual(s.session_file, '')
        await s.state()  # older CLI / new chat: no journal yet
        self.assertTrue(await self.hub._send_entry(s, {'text': 'first', 'attachments': [], 'images': []}))
        await s.state('a.jsonl', 'a')
        self.assertTrue(self.hub.matches_current(s, {'view': 1, 'expectedSessionFile': './a.jsonl'}))
        await s.state('a.jsonl', 'different', 'get_session_stats')
        await s.state('a.jsonl', 'a')
        self.assertFalse(self.hub.matches_current(s))
        for cmd in ('prompt', 'compact', 'set_model', 'set_thinking_level', 'abort'):
            self.assertIsNone(await s.send_cmd({'type': cmd}))
        self.assertEqual([c['type'] for c in s.writes], ['prompt'])

    async def test_wrong_file_on_start_or_reselection_fails_connection(self):
        class WrongPi(Pi):
            async def start(self, project, file, **kw):
                result = await super().start(project, file, **kw)
                await self.state('b.jsonl')
                return result

        self.hub.factory = WrongPi
        s = await self.hub.select('p', 'a.jsonl', False)
        self.assertIsNone(self.hub.current)
        self.assertFalse(self.hub.send.await_args.args[0]['ok'])
        self.assertFalse(ConversationHub._adoptable)
        self.assertEqual(s.session_file, 'a.jsonl')
        self.hub.factory = Pi
        s = await self.hub.select('p', 'a.jsonl', False)
        s._reader_task = object()

        async def drift(_):
            await s.state('b.jsonl')
        s._rpc_reply = AsyncMock(side_effect=drift)
        await self.hub.select('p', 'a.jsonl', False)
        s._rpc_reply.assert_awaited_once_with({'type': 'get_state'})
        self.assertIsNone(self.hub.current)
        self.assertFalse(self.hub.send.await_args.args[0]['ok'])

    async def test_projectless_and_refresh_timeout_keep_existing_identity(self):
        s = await self.hub.select('', 'a.jsonl', False, view=1)
        self.assertEqual(s.project, config_store.PROJECTLESS_KEY)
        await s.state('a.jsonl', 'a')
        s._reader_task = object()
        s._rpc_reply = AsyncMock(side_effect=TimeoutError)
        with self.assertLogs('conversation_hub', level='WARNING'):
            await self.hub.select('', 'a.jsonl', False, view=2)
        self.assertTrue(self.hub.matches_current(s, {'view': 2, 'expectedSessionFile': 'a.jsonl'}))
        await s.state('b.jsonl', 'b')  # late reply must still invalidate it
        self.assertFalse(self.hub.matches_current(s))

    async def test_adoption_while_preparing_queue_blocks_old_hub_and_phone(self):
        s = await self.hub.select('p', 'a.jsonl', False, view=1)
        s.running = True
        await self.hub.queue('draft', attachments=['a.txt'])
        s.running = False
        phone = SimpleNamespace(running=True, thread_key=lambda path: 'key:' + path,
                                publish_state=Mock(), reply=Mock())
        bridge = BridgeServices()
        bridge.hub, bridge.phone = self.hub, phone
        bridge.publish()
        target = bridge._phone_target
        other = ConversationHub(AsyncMock(), None)
        self.addAsyncCleanup(other.close, keep_running=False)

        async def during_prep(*args, **kwargs):
            self.assertIs(await other.select('p', 'a.jsonl', False, view=2), s)
            return [], [], []

        with patch.object(asyncio, 'to_thread', during_prep):
            await self.hub._dispatch_queued_head(s)
        self.assertEqual(self.hub.queues[s][0]['text'], 'draft')
        self.assertFalse(self.hub.can_compact(s))
        await self.hub.halt()
        for action in ('send', 'queue', 'steer', 'stop', 'controls', 'set_model', 'set_thinking'):
            status, _ = await bridge._phone_request(phone, {'action': action, 'text': 'draft', 'target': target})
            self.assertEqual(status, 409)
        await bridge._command(phone, '/stop')
        await self.hub.select('p', 'a.jsonl', False, view=3)
        self.assertTrue(other.matches_current(s))
        self.assertEqual([c['type'] for c in s.writes], ['get_state', 'get_available_thinking_levels', 'get_session_stats'])

    async def socket(self):
        self.enterContext(patch.object(server, 'AsyncPiSession', Pi))
        app = server.create_web_app(plugins_root=self.root / 'plugins')
        client = await self.enterAsyncContext(TestClient(TestServer(app)))
        self.client = client
        ws = await client.ws_connect('/ws')
        self.addAsyncCleanup(ws.close)
        await ws.send_json({'type': 'connect', 'project': 'p', 'sessionFile': 'a.jsonl', 'view': 1})
        self.assertTrue((await self.receive(ws, 'connected'))['ok'])
        return ws, next(iter(ConversationHub._adoptable.values()))

    async def receive(self, ws, kind):
        async with asyncio.timeout(3):
            while True:
                packet = await ws.receive_json()
                if packet['type'] == kind:
                    return packet

    async def test_external_pi_bundle_change_reopens_exact_journal_before_one_prompt(self):
        ws, old = await self.socket()
        old._pi_stamp = ('1.10.0', 12, 34, 56)
        await ws.send_json({'type': 'prompt', 'client_id': 'draft', 'text': 'once', 'view': 1,
                            'expectedSessionFile': 'a.jsonl', 'expectedProject': 'p'})
        connected = await self.receive(ws, 'connected')
        self.assertEqual((connected['sessionFile'], connected['view']), ('a.jsonl', 1))
        self.assertEqual((await self.receive(ws, 'prompt_sent'))['client_id'], 'draft')
        current = next(iter(ConversationHub._adoptable.values()))
        self.assertIsNot(old, current)
        self.assertFalse(old.online)
        self.assertFalse(old.writes)
        self.assertEqual([c['message'] for c in current.writes if c['type'] == 'prompt'], ['once'])

    async def test_install_refuses_active_pi_then_refreshes_idle_socket(self):
        import plugin_runtime
        ws, old = await self.socket()
        old.running = True
        with patch.object(server.pi_backend, 'pi_cli_version', side_effect=['1.10.0', '1.11.0']), \
             patch.object(server.pi_backend, 'npm_cli_argv', return_value=['npm']), \
             patch.object(server.pi_backend, 'missing_pi_chunks', return_value=[]), \
             patch.object(plugin_runtime, 'ensure_portable_plugins_installed'), \
             patch.object(plugin_runtime, '_INSTALLED_RESULT_CACHE', None), \
             patch.object(asyncio, 'create_subprocess_exec', new_callable=AsyncMock) as launch:
            self.assertEqual((await self.client.post('/api/pi/update/run', json={})).status, 409)
            launch.assert_not_called()
            self.assertTrue(old.online)
            old.running = False
            launch.return_value.stdout.read.return_value = b''
            launch.return_value.wait.return_value = 0
            res = await (await self.client.post('/api/pi/update/run', json={})).json()
            self.assertTrue(res['ok'])
            connected = await self.receive(ws, 'connected')
            self.assertEqual((connected['sessionFile'], connected['view']), ('a.jsonl', 1))
            self.assertFalse(old.online)
            self.assertIsNot(next(iter(ConversationHub._adoptable.values())), old)

    async def test_socket_checks_renderer_and_cached_state_on_every_mutation(self):
        ws, s = await self.socket()
        for mismatch in ({'expectedSessionFile': 'b.jsonl'}, {'expectedProject': 'q'}, {'view': 0}):
            await ws.send_json({'type': 'prompt', 'client_id': 'draft', 'text': 'unsent', 'view': 1, **mismatch})
            packet = await self.receive(ws, 'prompt_error')
            self.assertEqual((packet['client_id'], packet['code']), ('draft', 'session_mismatch'))
        self.assertTrue(await s.send_cmd({'type': 'prompt', 'message': 'ok'}))
        await s.state('b.jsonl')
        self.assertEqual((await self.receive(ws, 'rpc_offline'))['code'], 'session_mismatch')
        actions = {'prompt': 'prompt_error', 'compact': 'compact_rejected', 'abort': 'pi_event',
                   'new_session': 'system_notice', 'set_boost': 'system_notice', 'set_thinking': 'system_notice',
                   'set_model': 'system_notice', 'ui_answer': 'system_notice', 'enqueue': 'queue_error',
                   'dequeue': 'queue_error', 'send_queued_now': 'queue_error', 'edit_queue': 'queue_error',
                   'recall_queue': 'queue_error', 'queue_editing': 'queue_error'}
        for command, kind in actions.items():
            await ws.send_json({'type': command, 'view': 1, 'text': 'draft', 'client_id': 'draft', 'enabled': True,
                                'index': 0, 'provider': 'demo', 'modelId': 'demo', 'level': 'low', 'id': 'question'})
            error = await self.receive(ws, kind)
            self.assertEqual(error['code'], 'session_mismatch')
            self.assertTrue(error['text'])
            if command == 'compact':
                self.assertEqual(error['sessionFile'], 'a.jsonl')
        self.assertEqual([c['type'] for c in s.writes], ['prompt'])
        self.assertFalse(s._user_abort_sent)

    async def test_drift_during_attachment_preparation_keeps_client_draft(self):
        ws, s = await self.socket()

        async def drift(*args, **kwargs):
            await s.state('b.jsonl')
            return [], [], []

        with patch.object(asyncio, 'to_thread', drift):
            await ws.send_json({'type': 'prompt', 'client_id': 'draft', 'view': 1, 'text': 'unsent',
                                'attachments': ['a.txt'], 'expectedSessionFile': 'a.jsonl'})
            error = await self.receive(ws, 'prompt_error')
        self.assertEqual((error['code'], error['sessionFile'], error['client_id']),
                         ('session_mismatch', 'a.jsonl', 'draft'))
        self.assertFalse(s.writes)

    async def test_switch_during_attachment_preparation_dispatches_only_to_original_pi(self):
        ws, s = await self.socket()
        started, finish = asyncio.Event(), asyncio.Event()

        async def pause(*args, **kwargs):
            started.set()
            await finish.wait()
            return [], [], []

        with patch.object(asyncio, 'to_thread', pause):
            await ws.send_json({'type': 'prompt', 'client_id': 'draft', 'view': 1, 'text': 'accepted',
                                'attachments': ['a.txt'], 'expectedSessionFile': 'a.jsonl'})
            await asyncio.wait_for(started.wait(), 3)
            await ws.send_json({'type': 'connect', 'project': 'p', 'sessionFile': 'b.jsonl', 'view': 2})
            self.assertTrue((await self.receive(ws, 'connected'))['ok'])
            finish.set()
            ack = await self.receive(ws, 'prompt_sent')
        self.assertEqual((ack['view'], ack['client_id']), (1, 'draft'))
        self.assertEqual([c['message'] for c in s.writes], ['accepted'])
        await ws.send_json({'type': 'prompt', 'client_id': 'next', 'view': 2, 'text': 'ok'})
        self.assertEqual((await self.receive(ws, 'prompt_sent'))['client_id'], 'next')
        b = ConversationHub._adoptable[ConversationHub._adopt_key('p', 'b.jsonl')]
        self.assertEqual([c['type'] for c in b.writes], ['prompt'])
