"""Bridge fixtures for Pix native cpolar tunnel + Feishu bridge: no network or real credentials."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

from aiohttp import web
from aiohttp.test_utils import make_mocked_request
import bridge_services as service
import bridge_tunnel as tunnel
import config_store
import native_routes
import phone_bridge
from host_events import Event
from phone_bridge import _Server


TOKEN = '0' * 32  # Synthetic phone pairing fixture
URL = 'https://fictional123.r1.cpolar.top'
FIXTURE_CPOLAR = 'cpolar_tok_' + '01'
FIXTURE_CPOLAR_NEW = 'cpolar_tok_' + '02'
FIXTURE_FEISHU_KEY = 'feishu_key_' + '01'
CONFIG = {'phone_bridge_enabled': True, 'phone_tunnel_autostart': True,
          'cpolar_authtoken': FIXTURE_CPOLAR,
          'feishu': {'enabled': True, 'app_id': 'cli_fixture', 'app_secret': FIXTURE_FEISHU_KEY,
                     'chat_id': 'oc_vetted_fixture'}}


class FakeProcess:
    def __init__(self, hang_terminate=False):
        self.stdout = asyncio.StreamReader()
        self.returncode = None
        self.pid = 0
        self.done = asyncio.Event()
        self.hang_terminate = hang_terminate
        self.terminated = self.killed = 0

    def exit(self, code=1):
        self.returncode = code
        self.stdout.feed_eof()
        self.done.set()

    async def wait(self):
        await self.done.wait()
        return self.returncode

    def terminate(self):
        self.terminated += 1
        if not self.hang_terminate:
            self.exit(-15)

    def kill(self):
        self.killed += 1
        self.exit(-9)


class FakePhone:
    running = False

    def __init__(self):
        self.commandReceived = Event(queued=True)
        self.notify_task_done = Mock()
        self.reply = Mock()

    def start(self, port, token):
        self.running, self.port, self.token = True, port, token
        return True, 'started'

    def stop(self):
        self.running = False

    def thread_key(self, path):
        return 'fixture-id:' + path

    def publish_state(self, state):
        self.state = state


async def wait_until(condition):
    async def poll():
        while not condition():
            await asyncio.sleep(.002)
    await asyncio.wait_for(poll(), 2)


class CpolarTunnelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.executable = str(root / 'cpolar.exe')
        for obj, name, kw in [
            (config_store, 'PIX_DIR', {'new': root}),
            (config_store, 'PIX_CONFIG_FILE', {'new': root / 'config.json'}),
            (phone_bridge, 'find_cpolar', {'return_value': self.executable}),
            (phone_bridge, 'cpolar_bound', {'return_value': True}),
            (phone_bridge, 'free_inspect_port', {'return_value': 4047}),
            (phone_bridge, 'query_ngrok_style_tunnels', {'return_value': []}),
            (tunnel, 'INSPECT_GRACE_SECONDS', {'new': .01}),
            (tunnel, 'INSPECT_POLL_SECONDS', {'new': .02}),
            (tunnel, 'MAX_RETRIES', {'new': 0}),
        ]:
            p = patch.object(obj, name, **kw)
            p.start()
            self.addCleanup(p.stop)
        self.tunnel = tunnel.BridgeTunnel()
        self.addAsyncCleanup(self.tunnel.stop)

    async def test_cpolar_launch_uses_positional_port_stdout_and_inspector(self):
        process = FakeProcess()
        seen_urls = []
        self.tunnel = tunnel.BridgeTunnel(on_url=seen_urls.append)
        self.addAsyncCleanup(self.tunnel.stop)

        async def launch(*args, **_options):
            self.assertEqual(args, (self.executable, '-log=stdout', '-inspect-addr=127.0.0.1:4047', '8517'))
            return process

        with patch.object(asyncio, 'create_subprocess_exec', side_effect=launch) as spawn:
            self.tunnel.start(8517, TOKEN)
            await wait_until(lambda: spawn.await_count)
            process.stdout.feed_data(f'msg="started tunnel" public_url="{URL}"\n'.encode())
            await wait_until(lambda: self.tunnel.state == 'running')
            self.assertEqual(self.tunnel.url, URL)
            self.assertEqual(seen_urls, [URL])
            self.tunnel.start(8517, TOKEN)
            spawn.assert_awaited_once()
            process.exit()
            await wait_until(lambda: self.tunnel.state == 'error' and self.tunnel._process is None)
            self.assertEqual((self.tunnel.error, self.tunnel.url), ('exited', ''))

    async def test_cpolar_inspector_fallback_and_auto_bind_from_saved_token(self):
        config_store.save_pix_config({'cpolar_authtoken': FIXTURE_CPOLAR})
        process = FakeProcess()
        with patch.object(phone_bridge, 'cpolar_bound', return_value=False), \
             patch.object(phone_bridge, 'bind_cpolar', return_value=(True, 'Authtoken saved')) as bind_mock, \
             patch.object(phone_bridge, 'query_ngrok_style_tunnels', return_value=[URL]), \
             patch.object(asyncio, 'create_subprocess_exec', return_value=process):
            self.tunnel.start(8517, TOKEN)
            await wait_until(lambda: self.tunnel.state == 'running')
            bind_mock.assert_called_once_with(self.executable, FIXTURE_CPOLAR)
            self.assertEqual(self.tunnel.url, URL)

    async def test_timeout_kills_process_that_ignores_terminate(self):
        process = FakeProcess(hang_terminate=True)
        with patch.object(asyncio, 'create_subprocess_exec', return_value=process), \
             patch.object(tunnel, 'STARTUP_SECONDS', .03), patch.object(tunnel, 'EXIT_SECONDS', .015):
            self.tunnel.start(8517, TOKEN)
            process.stdout.feed_data(b'info https://login.cpolar.com/docs\n')
            await wait_until(lambda: self.tunnel._task.done())
        self.assertEqual((process.terminated, process.killed), (1, 1))
        self.assertEqual((self.tunnel.state, self.tunnel.error, self.tunnel.url), ('error', 'startup-timeout', ''))

    async def test_stop_before_and_during_spawn_and_invalid_inputs(self):
        with patch.object(asyncio, 'create_subprocess_exec') as spawn:
            self.tunnel.start(8517, TOKEN)
            await self.tunnel.stop()
        spawn.assert_not_called()
        self.assertEqual(self.tunnel.state, 'stopped')
        with patch.object(phone_bridge, 'find_cpolar') as detect:
            for port, token in [('8517', TOKEN), (True, TOKEN), (80, TOKEN), (70000, TOKEN), (8517, 'bad')]:
                with self.subTest(port=port), self.assertRaises(ValueError):
                    self.tunnel.start(port, token)
            detect.assert_not_called()


class BridgeServicesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self._patch(config_store, 'PIX_DIR', new=root)
        self._patch(config_store, 'PIX_CONFIG_FILE', new=root / 'config.json')
        config_store.save_pix_config(CONFIG)
        self._patch(service, 'PhoneBridge', new=FakePhone)
        self._patch(service, 'lan_ips', return_value=['192.168.5.10', '8.8.8.8', '192.168.5.10'])
        self._patch(service, 'load_token', return_value=TOKEN)
        self._patch(service, 'find_cpolar', return_value='C:/cpolar/cpolar.exe')
        self._patch(service, 'cpolar_bound', return_value=True)
        self.bridges = service.BridgeServices()
        self.addAsyncCleanup(self.bridges.close)

    def _patch(self, obj, name, **kw):
        context = patch.object(obj, name, **kw)
        self.addCleanup(context.stop)
        return context.start()

    async def test_legacy_8char_token_apply_port_fallback_and_one_click_tunnel(self):
        # Legacy Pix installations store 8-char hex tokens (e.g. "0ad0ff70") — must work!
        self._patch(service, 'load_token', return_value='0ad0ff70')
        start = self._patch(self.bridges.tunnel, 'start')
        initial = self.bridges.snapshot()
        self.assertEqual((initial['phone'], initial['tunnel']['tool'], initial['tunnel']['state']),
                         (False, 'cpolar', 'stopped'))
        self.assertEqual(initial['tunnel']['exePath'], 'C:/cpolar/cpolar.exe')
        self.assertEqual(initial['tunnel']['authtoken'], FIXTURE_CPOLAR)
        self.assertNotIn(FIXTURE_FEISHU_KEY, json.dumps(initial))

        with patch.object(service, 'bind_cpolar', return_value=(True, 'saved')) as bind_mock:
            bound = await self.bridges.control({'plugin': service.PHONE, 'scope': 'cpolar-bind', 'authtoken': FIXTURE_CPOLAR_NEW})
        bind_mock.assert_called_once_with('C:/cpolar/cpolar.exe', FIXTURE_CPOLAR_NEW)
        self.assertEqual(config_store.load_pix_config()['cpolar_authtoken'], FIXTURE_CPOLAR_NEW)
        self.assertEqual(bound['tunnel']['authtoken'], FIXTURE_CPOLAR_NEW)

        # Simulate port 8899 occupied -> automatically falls back to 8900 like original Pix
        class BusyFirstPhone(FakePhone):
            def start(self, port, token):
                if port == 8899:
                    return False, '端口 8899 已被占用'
                return super().start(port, token)

        self._patch(service, 'PhoneBridge', new=BusyFirstPhone)
        result = await self.bridges.control({'plugin': service.PHONE, 'scope': 'apply',
                                             'port': '8899', 'enabled': True, 'autostart': False})
        self.assertTrue(result['phone'])
        self.assertEqual(result['phoneDetails']['port'], 8900)
        self.assertEqual(result['phoneDetails']['configPort'], 8899)
        self.assertEqual(result['phoneDetails']['urls'], ['http://192.168.5.10:8900/?token=0ad0ff70'])
        self.assertFalse(_Server.verify_request(SimpleNamespace(bridge=self.bridges.phone), None, ('8.8.8.8', 0)))
        self.assertTrue(_Server.verify_request(SimpleNamespace(bridge=self.bridges.phone), None, ('127.0.0.1', 0)))

        # One-click tunnel start works without extra consent dialog (matches original Pix)
        await self.bridges.control({'plugin': service.PHONE, 'scope': 'tunnel', 'start': True})
        start.assert_called_once_with(8900, '0ad0ff70')
        # Apply disabled stops both phone bridge and tunnel
        stopped = await self.bridges.control({'plugin': service.PHONE, 'scope': 'apply',
                                              'port': '8899', 'enabled': False, 'autostart': False})
        self.assertFalse(stopped['phone'])

    def _fake_feishu_connection(self):
        def start(bridge):
            bridge._stopped = False
            bridge._ws_connected = True
            bridge._ws_thread = SimpleNamespace(is_alive=lambda: True, join=lambda timeout=None: None)

        def stop(bridge):
            bridge._stopped, bridge._ws_thread = True, None

        self._patch(service._AuthorizedFeishu, 'start', new=start)
        self._patch(service._AuthorizedFeishu, 'stop', new=stop)

    async def test_feishu_direct_chat_verification_and_no_cache_routes(self):
        self._fake_feishu_connection()
        dispatch = self._patch(self.bridges, '_command', new_callable=AsyncMock)
        result = await self.bridges.control({'plugin': service.FEISHU, 'start': True, 'app_secret': '', 'chat_id': ''})
        bridge = self.bridges.feishu
        self.assertEqual(result['feishuDetails']['state'], 'awaiting-chat')
        bridge._on_message_event({'message': {'chat_id': bridge.chat_id, 'chat_type': 'p2p', 'message_type': 'text',
                                              'content': '{"text":"/status"}'}})
        await wait_until(lambda: dispatch.await_count)
        self.assertEqual(self.bridges.snapshot()['feishuDetails']['state'], 'connected')

        app = web.Application()
        bridges = native_routes.register_native(app)
        self.addAsyncCleanup(bridges.close)
        request = make_mocked_request('GET', '/api/native-market/bridges', app=app)
        route = await app.router.resolve(request)
        response = await route.handler(request)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers.get('Cache-Control'), 'no-store')
        self.assertNotIn(FIXTURE_FEISHU_KEY, response.text)

    async def test_completion_notifications_are_explicitly_enabled_and_chat_verified(self):
        self._fake_feishu_connection()
        self._patch(service, 'L', side_effect=lambda key, **kw: key.format(**kw))
        self._patch(config_store, 'load_known_local_secrets', return_value=[FIXTURE_FEISHU_KEY])
        command = {'plugin': service.FEISHU, 'start': True}
        self.assertIs(self.bridges.snapshot()['feishuDetails']['notifyTask'], False)
        for value in ('true', 1, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                await self.bridges.control({**command, 'notify_task': value})
        result = await self.bridges.control(command)
        self.assertIs(result['feishuDetails']['notifyTask'], False)
        self.assertIs(config_store.load_pix_config()['feishu']['notify_task'], False)

        current = SimpleNamespace(last_completion=SimpleNamespace(
            id='test-1', status='success', elapsed_ms=1250, reply='Final ' + FIXTURE_FEISHU_KEY + '\x00 ' + 'x' * 4000))
        self.bridges.hub = SimpleNamespace(current=current, sessions=[current])
        settle = {'type': 'pi_event', 'event': {'type': 'agent_settled'}}
        bridge = self.bridges.feishu
        bridge._on_message_event({'message': {'chat_id': bridge.chat_id, 'chat_type': 'p2p', 'message_type': 'text'}})
        intermediate = {'type': 'pi_event', 'event': {'type': 'message_end', 'message': {'role': 'assistant',
                        'content': [{'type': 'text', 'text': 'intermediate text'}]}}}
        self.bridges.observe(current, intermediate)
        self.assertTrue(bridge._out_q.empty())
        self.bridges.observe(current, settle)
        msg_type, content = bridge._out_q.get_nowait()
        self.assertEqual(msg_type, 'text')  # Legacy authorized output, no status card by default.
        text = json.loads(content)['text']
        self.assertTrue(text.startswith('Final [REDACTED_SECRET]'))
        self.assertLessEqual(len(text), 3000)
        self.assertNotIn('\x00', text)
        self.assertTrue(bridge._out_q.empty())

        result = await self.bridges.control({**command, 'notify_task': True})
        self.assertIs(result['feishuDetails']['notifyTask'], True)
        self.assertIs(config_store.load_pix_config()['feishu']['notify_task'], True)
        self.assertFalse(bridge.authorized)  # Old queued instance was stopped.
        bridge = self.bridges.feishu
        bridge._on_p2p_entered_event({'chat_id': bridge.chat_id})
        for chat, chat_type in ((bridge.chat_id, 'group'), ('oc_other', 'p2p')):
            bridge._on_message_event({'message': {'chat_id': chat, 'chat_type': chat_type, 'message_type': 'text'}})
            self.bridges.observe(current, settle)
            self.assertTrue(bridge._out_q.empty())
        bridge._on_message_event({'message': {'chat_id': bridge.chat_id, 'chat_type': 'p2p', 'message_type': 'text'}})
        self.bridges.observe(current, settle)
        msg_type, content = bridge._out_q.get_nowait()
        card = json.loads(content)
        self.assertEqual((msg_type, card['header']['template']), ('interactive', 'green'))
        self.assertIn('耗时 1.2 秒', card['elements'][0]['text']['content'])
        self.assertEqual(card['elements'][1]['actions'][0]['value'], {'cmd': '/status'})
        self.assertNotIn('Final', content)
        self.assertEqual(bridge._out_q.get_nowait()[0], 'text')
        self.assertTrue(bridge._out_q.empty())

    async def test_completion_scope_status_only_background_and_success_only_phone_alarm(self):
        self._fake_feishu_connection()
        self._patch(service, 'L', side_effect=lambda key, **kw: key.format(**kw))
        self._patch(config_store, 'load_known_local_secrets', return_value=[])
        await self.bridges.control({'plugin': service.FEISHU, 'start': True, 'notify_task': True})
        bridge = self.bridges.feishu
        bridge._on_message_event({'message': {'chat_id': bridge.chat_id, 'chat_type': 'p2p', 'message_type': 'text'}})
        self.bridges.phone = phone = FakePhone()
        phone.running = True

        def session(name):
            return SimpleNamespace(project=f'{name}-project', cwd=f'root/{name}-title',
                                   session_file=f'{name}-session.jsonl', running=False,
                                   last_completion=SimpleNamespace(id=name, status='success', elapsed_ms=87200,
                                                                   reply=f'{name}-reply'))

        current, background, other = (session(name) for name in ('current-only', 'background-only', 'other-only'))
        self.bridges.hub = SimpleNamespace(current=current, sessions=[current, background])
        settle = {'type': 'pi_event', 'event': {'type': 'agent_settled'}}
        self.bridges.observe(other, settle)
        self.assertTrue(bridge._out_q.empty())
        phone.notify_task_done.assert_not_called()
        self.bridges.observe(background, settle)
        msg_type, content = bridge._out_q.get_nowait()
        card = json.loads(content)
        self.assertEqual((msg_type, card['elements']), ('interactive', [
            {'tag': 'div', 'text': {'tag': 'lark_md', 'content': '后台会话'}}]))
        self.assertNotIn('background-only', content)
        self.assertTrue(bridge._out_q.empty())
        phone.notify_task_done.assert_not_called()
        phone.reply.assert_not_called()

        self.bridges.hub.sessions.remove(background)
        self.bridges.observe(background, settle)
        self.assertTrue(bridge._out_q.empty())
        for status, color in (('error', 'red'), ('aborted', 'orange'), ('unknown', 'blue'), ('success', 'green')):
            with self.subTest(status=status):
                current.last_completion.status = status
                current.last_completion.elapsed_ms = 0
                current.last_completion.reply = ''
                self.bridges.observe(current, settle)
                msg_type, content = bridge._out_q.get_nowait()
                card = json.loads(content)
                self.assertEqual((msg_type, card['header']['template']), ('interactive', color))
                self.assertEqual(card['elements'][0]['text']['content'], '当前会话')
                self.assertEqual(phone.notify_task_done.call_count, int(status == 'success'))
        phone.notify_task_done.assert_called_once_with('current-only-title')
        current.last_completion = None
        self.bridges.observe(current, settle)
        self.assertTrue(bridge._out_q.empty())


if __name__ == '__main__':
    unittest.main()
