"""Offline restart delivery tests; all credentials, origins and transports are fixtures."""
import asyncio
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import bridge_services as service
import bridge_tunnel as tunnel
import config_store
import feishu_bridge
from host_events import Event

TOKEN = 'f' * 32
PUBLIC = 'https://first.example.invalid'
NEXT_PUBLIC = 'https://next.example.invalid'
SAVED = {'enabled': True, 'app_id': 'cli_fixture', 'app_secret': 'fixture-secret', 'chat_id': 'oc_fixture'}


class FakePhone:
    running = False

    def __init__(self):
        self.commandReceived = Event(queued=True)

    def start(self, port, token):
        self.running, self.port, self.token = True, port, token
        return True, ''

    def stop(self):
        self.running = False

    def publish_state(self, _state):
        pass


class FeishuPairingRestartTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self._patch(config_store, 'PIX_DIR', Path(tmp.name))
        self._patch(config_store, 'PIX_CONFIG_FILE', Path(tmp.name) / 'config.json')
        self._patch(config_store, 'IS_TEST_MODE', False)
        self._patch(service, 'PhoneBridge', FakePhone)
        self._patch(service, 'lan_ips', Mock(return_value=[]))
        self._patch(service, 'find_cpolar', Mock(return_value=None))
        self._patch(service, 'cpolar_bound', Mock(return_value=False))
        self._patch(service._AuthorizedFeishu, 'start', self._start_offline_feishu)
        self._patch(asyncio, 'create_subprocess_exec', Mock(side_effect=AssertionError('No subprocess allowed')))
        self._patch(feishu_bridge.urllib.request, 'urlopen', Mock(side_effect=AssertionError('No network allowed')))
        config_store.save_pix_config({'feishu': dict(SAVED), 'phone_bridge_token': TOKEN})

    def _patch(self, obj, attr, value):
        scoped = patch.object(obj, attr, value)
        self.addCleanup(scoped.stop)
        return scoped.start()

    @staticmethod
    def _start_offline_feishu(bridge):
        bridge._stopped = False
        # A restart notice uses the outbound API, not a new inbound WS event.
        bridge._ws_thread = SimpleNamespace(is_alive=lambda: False, join=lambda timeout: None)

    def _new_host(self):
        host = service.BridgeServices()
        self._patch(host, 'publish', Mock())  # The phone conversation UI is out of scope.
        start = Mock(side_effect=lambda port, token: host.tunnel._publish_url(PUBLIC))
        self._patch(host.tunnel, 'start', start)
        self._patch(host, '_schedule_tunnel_autostart', lambda: service.BridgeServices._schedule_tunnel_autostart(host, 0))
        self.addAsyncCleanup(host.close)
        return host, start

    @staticmethod
    async def _finish_autostart(host):
        if host._autostart_task is not None:
            await host._autostart_task

    @staticmethod
    async def _settle_verify(host):
        if host._feishu_verify_task is not None:
            await asyncio.wait_for(asyncio.shield(host._feishu_verify_task), 3)
        for _ in range(4):
            await asyncio.sleep(0)

    @staticmethod
    async def _p2p(bridge, chat='oc_fixture', chat_type='p2p'):
        await asyncio.to_thread(bridge._on_message_event, {'message': {
            'chat_id': chat, 'chat_type': chat_type, 'message_type': 'text'}})
        await asyncio.sleep(0)

    async def _drain_outbox(self, bridge, *, api_error=None, responses=None):
        await asyncio.sleep(0)  # Let the scheduled notice enter the outbox.
        posts = []

        def fake_api(req, timeout):
            self.assertEqual(req.full_url, feishu_bridge.FEISHU_API + '/im/v1/messages?receive_id_type=chat_id')
            self.assertEqual(req.get_header('Authorization'), 'Bearer fixture-tenant-token')
            posts.append(json.loads(req.data))
            if responses is None:
                data = {'code': 0} if api_error is None else {'code': 42, 'msg': api_error}
            else:
                data = responses[len(posts) - 1]
                if len(posts) == len(responses):
                    bridge._out_q.put(('__quit__', ''))
            return BytesIO(json.dumps(data).encode())

        if responses is None:
            bridge._out_q.put(('__quit__', ''))
        with patch.object(bridge, '_fetch_token', return_value='fixture-tenant-token'), \
             patch.object(feishu_bridge.urllib.request, 'urlopen', side_effect=fake_api), \
             patch.object(feishu_bridge.time, 'sleep'):
            worker = asyncio.create_task(asyncio.to_thread(bridge._out_loop, bridge._ws_gen))
            try:
                await asyncio.wait_for(asyncio.shield(worker), 3)
            finally:
                if not worker.done():
                    bridge._out_q.put(('__quit__', ''))
                    await worker
        await asyncio.sleep(0)  # Apply the delivery acknowledgement on the host loop.
        return posts

    def _check_notice(self, posts, origin=PUBLIC, token=TOKEN, chat='oc_fixture'):
        self.assertEqual(len(posts), 1)
        self.assertEqual((posts[0]['receive_id'], posts[0]['msg_type']), (chat, 'interactive'))
        card = json.loads(posts[0]['content'])
        self.assertEqual(card['header']['template'], 'green')
        self.assertIn('公网隧道已就绪', card['header']['title']['content'])
        body = card['elements'][0]['text']['content']
        self.assertIn('请勿外传', body)
        self.assertEqual(body.splitlines()[-1], f'{origin}/?token={token}')

    async def test_first_live_p2p_persists_proof_then_restart_sends_without_a_new_event(self):
        config_store.update_pix_config(lambda cfg: cfg.update(phone_bridge_token='8' * 8))
        first, start = self._new_host()
        await first.startup()
        await self._finish_autostart(first)
        rotated = config_store.load_pix_config()['phone_bridge_token']
        self.assertRegex(rotated, r'^[0-9a-f]{32}$')
        start.assert_called_once_with(8517, rotated)
        bridge = first.feishu
        bridge._on_p2p_entered_event({'chat_id': bridge.chat_id})
        await self._p2p(bridge, chat_type='group')
        await self._p2p(bridge, chat='oc_wrong')
        self.assertTrue(bridge._out_q.empty())
        self.assertNotIn('verified_p2p', config_store.load_pix_config()['feishu'])
        self.assertEqual(first.snapshot()['feishuDetails']['pairingVerification'], 'awaiting-chat')

        await self._p2p(bridge)
        self.assertIn('verified_p2p', config_store.load_pix_config()['feishu'])
        first._on_tunnel_url(PUBLIC)
        await self._p2p(bridge)
        self._check_notice(await self._drain_outbox(bridge), token=rotated)
        await first.close()

        # Plan A deduplicates the startup notice per natural day. Simulate a new day
        # so the restart still proves persisted proof sends without a new inbound event.
        config_store.update_pix_config(lambda c: c['feishu_tunnel_notice'].update(day='2000-01-01'))
        restarted, start = self._new_host()
        await restarted.startup()
        await self._finish_autostart(restarted)
        start.assert_called_once_with(8517, rotated)
        bridge = restarted.feishu
        self.assertFalse(bridge.authorized)  # No broader command/reply authorization on startup.
        bridge.reply('a normal task message')
        self._check_notice(await self._drain_outbox(bridge), token=rotated)
        details = restarted.snapshot()['feishuDetails']
        self.assertEqual(details['pairingVerification'], 'verified')
        self.assertNotIn('verified_p2p', details)

    async def test_daily_refresh_republishes_same_domain_once_after_success(self):
        cfg = {**SAVED, 'verified_p2p': service._feishu_pairing_key(SAVED)}
        config_store.save_pix_config({'feishu': cfg, 'phone_bridge_token': TOKEN})
        host, _ = self._new_host()
        await host.startup()
        await self._finish_autostart(host)
        first = await self._drain_outbox(host.feishu)
        self._check_notice(first)
        self.assertEqual(tunnel.DAILY_REFRESH_SECONDS, 24 * 60 * 60)
        stop = asyncio.Event()
        async def reconnect():
            host.tunnel.url = ''
            stream = asyncio.StreamReader()
            stream.feed_data(f'public_url="{PUBLIC}"\n'.encode())
            return asyncio.create_task(host.tunnel._watch(stream, 4047, TOKEN, stop))

        with patch.object(tunnel, '_append_tunnel_log'), patch.object(tunnel, 'DAILY_REFRESH_SECONDS', .05):
            task = await reconnect()
            self.assertEqual(await asyncio.wait_for(task, 1), 'refresh')
            # Regular reconnect did not duplicate the startup notification. Expiry
            # alone must never send the old URL before the new tunnel is ready.
            self.assertEqual(await self._drain_outbox(host.feishu), [])
            # Model the calendar change independently of the short refresh interval.
            config_store.update_pix_config(lambda c: c['feishu_tunnel_notice'].update(day='2000-01-01'))
            host._last_feishu_tunnel_notice = (*host._last_feishu_tunnel_notice[:2], '2000-01-01')
            task = await reconnect()
            try:
                async with asyncio.timeout(1):
                    while host.tunnel.refresh_cycle != 1:
                        await asyncio.sleep(.001)
                host._on_tunnel_url(PUBLIC)
                again = await self._drain_outbox(host.feishu)
                self._check_notice(again)
                self.assertNotEqual(first[0]['uuid'], again[0]['uuid'])
                host._on_tunnel_url(PUBLIC)
                self.assertEqual(await self._drain_outbox(host.feishu), [])
            finally:
                stop.set()
                await task

    async def test_tunnel_first_and_rotating_endpoint_never_posts_stale_pairing_url(self):
        host, _ = self._new_host()
        await host._start_phone_with_fallback(8517, save_port=False)
        host.tunnel._publish_url(PUBLIC)
        await host._control_feishu({}, True)
        bridge = host.feishu
        self.assertTrue(bridge._out_q.empty())
        await self._p2p(bridge)
        host.phone.token = 'updated_fixture_token'
        host.tunnel._publish_url(NEXT_PUBLIC)
        self._check_notice(await self._drain_outbox(bridge), NEXT_PUBLIC, 'updated_fixture_token')

    async def test_restored_feishu_resolves_an_already_running_tunnel(self):
        cfg = {**SAVED, 'verified_p2p': service._feishu_pairing_key(SAVED)}
        config_store.save_pix_config({'feishu': cfg, 'phone_bridge_token': TOKEN})
        host, _ = self._new_host()
        await host._start_phone_with_fallback(8517, save_port=False)
        host.tunnel._publish_url(PUBLIC)
        await host.startup()
        self.assertFalse(host.feishu.authorized)
        self._check_notice(await self._drain_outbox(host.feishu))

    async def test_recipient_or_credentials_change_requires_reverification(self):
        host, _ = self._new_host()
        await host.startup()
        await self._finish_autostart(host)
        original = host.feishu
        await self._p2p(original)
        for new_fields, chat in [({'app_secret': 'rotated-fixture-secret'}, 'oc_fixture'),
                                 ({'chat_id': 'oc_replacement'}, 'oc_replacement')]:
            with self.subTest(field=list(new_fields)):
                changes = {key: value + '_rotated' if key == 'app_secret' else value
                           for key, value in new_fields.items()}
                await host._control_feishu(changes, True)
                current = host.feishu
                self.assertFalse(original.notify_pairing)
                self.assertTrue(current._out_q.empty())
                self.assertNotIn('verified_p2p', config_store.load_pix_config()['feishu'])
                await self._p2p(current, chat=chat)
                self._check_notice(await self._drain_outbox(current), chat=chat)
                original = current

    async def test_stop_or_market_disable_prevents_already_queued_notice_and_restart(self):
        for action in ['stop', 'market']:
            with self.subTest(action=action):
                config_store.save_pix_config({'feishu': dict(SAVED)})
                host, _ = self._new_host()
                await host.startup()
                await self._finish_autostart(host)
                await self._p2p(host.feishu)
                if action == 'stop':
                    await host._control_feishu({}, False)
                else:
                    config_store.set_market_native_enabled(service.FEISHU, False)
                self.assertEqual(await self._drain_outbox(host.feishu), [])
                await host.close()
                restarted, _ = self._new_host()
                await restarted.startup()
                self.assertIsNone(restarted.feishu)

    async def test_existing_phone_preferences_and_incomplete_feishu_config_are_respected(self):
        for extra in [{'phone_bridge_enabled': False}, {'phone_tunnel_autostart': False},
                      {'market_native_enabled': {service.PHONE: False}}]:
            with self.subTest(extra=extra):
                config_store.save_pix_config({'feishu': dict(SAVED), **extra})
                host, start = self._new_host()
                await host.startup()
                await self._finish_autostart(host)
                start.assert_not_called()
                self.assertIsNotNone(host.feishu)
                self.assertTrue(host.feishu._out_q.empty())
                await host.close()
        config_store.save_pix_config({'feishu': {**SAVED, 'app_secret': ''}})
        host, start = self._new_host()
        await host.startup()
        await self._finish_autostart(host)
        start.assert_called_once()
        self.assertIsNone(host.feishu)

    async def test_guarded_notice_failures_do_not_log_reflected_pairing_url(self):
        host, _ = self._new_host()
        await host.startup()
        await self._finish_autostart(host)
        await self._p2p(host.feishu)
        with patch.object(feishu_bridge, '_log') as log:
            posts = await self._drain_outbox(host.feishu, api_error=f'{PUBLIC}/?token={TOKEN}')
        self.assertEqual(len(posts), 2)  # Standard outbound retry remains in effect.
        logs = str(log.call_args_list)
        self.assertIn('SEND dead', logs)
        self.assertNotIn(PUBLIC, logs)
        self.assertNotIn(TOKEN, logs)
        self.assertIsNone(host._last_feishu_tunnel_notice)

    async def test_retry_exhausting_outbox_attempts_keeps_dedupe_until_confirmed(self):
        host, _ = self._new_host()
        await host.startup()
        await self._finish_autostart(host)
        with patch.object(service, '_FEISHU_PAIRING_RETRY_DELAYS', (0, .01)):
            await self._p2p(host.feishu)
            self.assertIsNone(host._last_feishu_tunnel_notice)
            # A response without an application code is not proof of delivery.
            posts = await self._drain_outbox(host.feishu, responses=[{}, {'code': 42}, {'code': 0}])
        self._check_notice(posts[-1:])
        self.assertRegex(posts[0]['uuid'], r'^[0-9a-f]{32}$')
        self.assertEqual(len({post['uuid'] for post in posts}), 1)
        self.assertIsNotNone(host._last_feishu_tunnel_notice)
        host._on_tunnel_url(PUBLIC)
        self.assertEqual(await self._drain_outbox(host.feishu), [])

    async def test_outbound_p2p_verification_restores_notice_without_inbound(self):
        config_store.save_pix_config({'feishu': dict(SAVED), 'phone_bridge_token': TOKEN})
        host, _ = self._new_host()
        with patch.object(service._AuthorizedFeishu, 'verify_p2p_outbound', return_value=True):
            await host.startup()
            await self._finish_autostart(host)
            await self._settle_verify(host)
            posts = await self._drain_outbox(host.feishu)
        self._check_notice(posts)
        # Outbound proof enables only the pairing notice, never command authorization.
        self.assertFalse(host.feishu.authorized)
        self.assertTrue(host.feishu.notify_pairing)
        cfg = config_store.load_pix_config()['feishu']
        self.assertEqual(cfg.get('verified_p2p'), service._feishu_pairing_key(SAVED))
        details = host.snapshot()['feishuDetails']
        self.assertEqual(details['pairingVerification'], 'verified')
        self.assertEqual(details['tunnelNotice'], 'sent')

    async def test_outbound_verification_non_p2p_keeps_notice_blocked_and_visible(self):
        config_store.save_pix_config({'feishu': dict(SAVED), 'phone_bridge_token': TOKEN})
        host, _ = self._new_host()
        with patch.object(service._AuthorizedFeishu, 'verify_p2p_outbound', return_value=False):
            await host.startup()
            await self._finish_autostart(host)
            await self._settle_verify(host)
            posts = await self._drain_outbox(host.feishu)
        self.assertEqual(posts, [])
        self.assertFalse(host.feishu.authorized)
        self.assertFalse(host.feishu.notify_pairing)
        self.assertNotIn('verified_p2p', config_store.load_pix_config()['feishu'])
        self.assertEqual(host._feishu_verify_failed_key, host.feishu.pairing_key)
        self.assertEqual(host.snapshot()['feishuDetails']['tunnelNotice'], 'awaiting-chat')
        # A repeated trigger must not hammer the outbound check again this run.
        task = host._feishu_verify_task
        host._on_tunnel_url(PUBLIC)
        self.assertIs(host._feishu_verify_task, task)

    async def test_chat_http_error_then_entry_event_recovers_without_command_authority(self):
        host, _ = self._new_host()
        reflected = json.dumps({'code': 99991672, 'msg': PUBLIC + TOKEN}).encode()
        failure = HTTPError('https://fixture.invalid', 403, 'denied', {}, BytesIO(reflected))
        with patch.object(service._AuthorizedFeishu, '_fetch_token', return_value='fixture'), \
             patch.object(feishu_bridge.urllib.request, 'urlopen', side_effect=failure), \
             patch.object(feishu_bridge, '_log') as log:
            await host.startup()
            await self._finish_autostart(host)
            await self._settle_verify(host)
        self.assertNotIn(TOKEN, str(log.call_args_list))
        details = host.snapshot()['feishuDetails']
        self.assertEqual(details['tunnelNotice'], 'awaiting-chat')
        self.assertEqual(details['verificationError'], 'HTTP 403 / API 99991672')
        bridge = host.feishu
        handler = feishu_bridge._WsEventHandler(bridge)
        def event(**changes):
            payload = {'chat_id': 'oc_fixture', 'operator_id': {'open_id': 'ou_fixture'}, **changes}
            handler._do_without_validation(json.dumps({
                'header': {'event_type': feishu_bridge.EV_P2P_ENTERED}, 'event': payload}).encode())
        event(chat_id='oc_other')
        event(chat_type='group')
        event(operator_id={})
        handler._gen = -1
        event()
        self.assertFalse(bridge.notify_pairing)
        self.assertTrue(bridge._out_q.empty())
        handler._gen = bridge._ws_gen
        event()
        await asyncio.sleep(0)
        self._check_notice(await self._drain_outbox(bridge))
        self.assertFalse(bridge.authorized)
        self.assertEqual(host.snapshot()['feishuDetails']['pairingVerification'], 'verified')
        self.assertEqual(host.snapshot()['feishuDetails']['verificationError'], '')
        event()
        self.assertEqual(await self._drain_outbox(bridge), [])

    async def test_transient_verification_error_retried_without_restart(self):
        host, _ = self._new_host()
        with patch.object(service._AuthorizedFeishu, 'verify_p2p_outbound', side_effect=[False, True]) as check:
            await host.startup()
            await self._finish_autostart(host)
            await self._settle_verify(host)
            host._maybe_notify_feishu_tunnel()
            self.assertEqual(check.call_count, 1)
            host._verify_retry_at = 0
            host._maybe_notify_feishu_tunnel()
            await self._settle_verify(host)
            self.assertEqual(check.call_count, 2)
        self._check_notice(await self._drain_outbox(host.feishu))
        self.assertFalse(host.feishu.authorized)

    async def test_url_in_verified_chat_without_desktop_session_dedupes_first_but_allows_manual_resend(self):
        host, _ = self._new_host()
        await host.startup()
        await self._finish_autostart(host)
        await self._settle_verify(host)
        bridge = host.feishu
        await host._command(bridge, '/url')
        self.assertTrue(bridge._out_q.empty())
        for command in ('/url', '/tunnel'):
            bridge._on_message_event({'message': {'chat_id': bridge.chat_id, 'chat_type': 'p2p',
                                      'message_type': 'text', 'content': json.dumps({'text': command})}})
            for _ in range(4):
                await asyncio.sleep(0)
            self._check_notice(await self._drain_outbox(bridge))
            host._maybe_notify_feishu_tunnel()
            self.assertEqual(await self._drain_outbox(bridge), [])
        host.tunnel.url = ''
        await host._command(bridge, '/url')
        msg_type, content = bridge._out_q.get_nowait()
        self.assertEqual(msg_type, 'text')
        self.assertNotIn(TOKEN, content)

    async def test_same_day_restart_does_not_resend_startup_notice(self):
        cfg = {**SAVED, 'verified_p2p': service._feishu_pairing_key(SAVED)}
        config_store.save_pix_config({'feishu': cfg, 'phone_bridge_token': TOKEN})
        host, _ = self._new_host()
        await host.startup()
        await self._finish_autostart(host)
        self._check_notice(await self._drain_outbox(host.feishu))
        await host.close()
        restarted, _ = self._new_host()
        await restarted.startup()
        await self._finish_autostart(restarted)
        self.assertEqual(await self._drain_outbox(restarted.feishu), [])
        self.assertEqual(restarted.snapshot()['feishuDetails']['tunnelNotice'], 'sent')

    async def test_new_day_resends_startup_notice(self):
        cfg = {**SAVED, 'verified_p2p': service._feishu_pairing_key(SAVED)}
        config_store.save_pix_config({'feishu': cfg, 'phone_bridge_token': TOKEN})
        host, _ = self._new_host()
        await host.startup()
        await self._finish_autostart(host)
        self._check_notice(await self._drain_outbox(host.feishu))
        await host.close()
        config_store.update_pix_config(lambda c: c['feishu_tunnel_notice'].update(day='2000-01-01'))
        restarted, _ = self._new_host()
        await restarted.startup()
        await self._finish_autostart(restarted)
        self._check_notice(await self._drain_outbox(restarted.feishu))

    async def test_calendar_tick_without_reconnect_and_same_day_refresh(self):
        cfg = {**SAVED, 'verified_p2p': service._feishu_pairing_key(SAVED)}
        config_store.save_pix_config({'feishu': cfg, 'phone_bridge_token': TOKEN})
        host, _ = self._new_host()
        await host.startup()
        await self._finish_autostart(host)
        self._check_notice(await self._drain_outbox(host.feishu))
        host.tunnel.refresh_cycle += 1
        host._on_tunnel_url(PUBLIC)
        self.assertEqual(await self._drain_outbox(host.feishu), [])
        with patch.object(service, 'time', SimpleNamespace(strftime=lambda _: '2099-03-02', time=lambda: 1e9)):
            host._maybe_notify_feishu_tunnel()
            self._check_notice(await self._drain_outbox(host.feishu))
            self.assertEqual(config_store.load_pix_config()['feishu_tunnel_notice']['day'], '2099-03-02')
            host._maybe_notify_feishu_tunnel()
            self.assertEqual(await self._drain_outbox(host.feishu), [])

    async def test_changed_url_resends_same_day(self):
        cfg = {**SAVED, 'verified_p2p': service._feishu_pairing_key(SAVED)}
        config_store.save_pix_config({'feishu': cfg, 'phone_bridge_token': TOKEN})
        host, _ = self._new_host()
        await host.startup()
        await self._finish_autostart(host)
        self._check_notice(await self._drain_outbox(host.feishu))
        host.tunnel._publish_url(NEXT_PUBLIC)
        self._check_notice(await self._drain_outbox(host.feishu), origin=NEXT_PUBLIC)
        host.tunnel._publish_url(PUBLIC)
        self._check_notice(await self._drain_outbox(host.feishu))
        self.assertNotIn(TOKEN, json.dumps(config_store.load_pix_config()['feishu_tunnel_notice']))


class TunnelCurrentUrlTests(unittest.IsolatedAsyncioTestCase):
    async def test_buffered_startup_updates_and_unrelated_output_do_not_republish_stale_origin(self):
        stop = asyncio.Event()
        stream = asyncio.StreamReader()
        observed = []
        watcher = tunnel.BridgeTunnel(on_url=observed.append)
        initial = 'https://transient.example.invalid'
        stream.feed_data(f'public_url="{initial}"\npublic_url="{PUBLIC}"\n'.encode())
        inspector = Mock(return_value=[NEXT_PUBLIC])
        with patch.object(tunnel, '_append_tunnel_log'), \
             patch.object(tunnel, 'INSPECT_GRACE_SECONDS', .01), \
             patch.object(tunnel.phone_bridge, 'query_ngrok_style_tunnels', inspector):
            task = asyncio.create_task(watcher._watch(stream, 4047, TOKEN, stop))
            try:
                async with asyncio.timeout(2):
                    while watcher.url != NEXT_PUBLIC:
                        await asyncio.sleep(.002)
                stream.feed_data(b'new request received\n')
                await asyncio.sleep(0)
                self.assertEqual(observed, [PUBLIC, NEXT_PUBLIC])
                self.assertEqual(watcher.url, NEXT_PUBLIC)
            finally:
                stop.set()
                await task


class VerifyP2pOutboundTests(unittest.IsolatedAsyncioTestCase):
    """Outbound chat verification must only accept an explicit Feishu p2p confirmation."""

    def setUp(self):
        scoped = patch.object(feishu_bridge, '_log')
        self.addCleanup(scoped.stop)
        scoped.start()

    def _bridge(self, chat_id='oc_fixture'):
        bridge = feishu_bridge.FeishuBridge()
        bridge.configure({**SAVED, 'chat_id': chat_id})
        return bridge

    def _verify(self, payload=None, exc=None, chat_id='oc_fixture'):
        bridge = self._bridge(chat_id)
        with patch.object(bridge, '_fetch_token', return_value='fixture-token'):
            if exc is not None:
                with patch.object(feishu_bridge.urllib.request, 'urlopen', side_effect=exc):
                    return bridge.verify_p2p_outbound()

            def fake(req, timeout):
                self.assertIn('/im/v1/chats/oc_fixture', req.full_url)
                self.assertEqual(req.get_header('Authorization'), 'Bearer fixture-token')
                return BytesIO(json.dumps(payload).encode())
            with patch.object(feishu_bridge.urllib.request, 'urlopen', side_effect=fake):
                return bridge.verify_p2p_outbound()

    async def test_p2p_confirmed(self):
        self.assertTrue(self._verify({'code': 0, 'data': {'chat_mode': 'p2p'}}))

    async def test_group_rejected(self):
        self.assertFalse(self._verify({'code': 0, 'data': {'chat_mode': 'group'}}))

    async def test_missing_mode_rejected(self):
        self.assertFalse(self._verify({'code': 0, 'data': {}}))

    async def test_api_error_rejected(self):
        self.assertFalse(self._verify({'code': 99991672, 'msg': 'no permission'}))

    async def test_network_error_rejected(self):
        self.assertFalse(self._verify(exc=OSError('boom')))

    async def test_no_chat_id_rejected(self):
        self.assertFalse(self._verify(chat_id=''))


if __name__ == '__main__':
    unittest.main()
