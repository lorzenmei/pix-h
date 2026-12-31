"""Smart tunnel tests: no real executables, credentials or external HTTP."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import bridge_services as service
import bridge_tunnel as tunnel
import config_store
import phone_bridge
import tunnel_providers as providers
import tunnel_routing as routing
if __package__:
    from .test_bridge_services import FakeProcess, wait_until, FakePhone
else:
    from test_bridge_services import FakeProcess, wait_until, FakePhone

A = 'https://primary.example.invalid'
B = 'https://backup.example.invalid'
C = 'https://third.example.invalid'
PAIR = 'e' * 32
OPTIONS = dict(scope='tunnel-routing', plugin=service.PHONE, smart=True, consent=True,
               order=['cpolar', 'ngrok', 'natapp'], ngrokToken='fixture_ngrok_123',
               natappToken='fixture_natapp_345', natappUrl=C, failback=True)


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    def mock(self, target, key, *args, **kw):
        p = patch.object(target, key, *args, **kw)
        value = p.start()
        self.addCleanup(p.stop)
        return value

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.mock(config_store, 'PIX_DIR', self.root)
        self.mock(config_store, 'PIX_CONFIG_FILE', self.root / 'config.json')
        self.mock(service, 'PhoneBridge', FakePhone)
        self.mock(service, 'lan_ips', return_value=[])
        self.mock(service, 'cpolar_bound', return_value=True)
        self.mock(service, 'find_cpolar', return_value='cpolar')
        self.mock(phone_bridge, 'cpolar_bound', return_value=True)
        self.mock(phone_bridge, 'query_ngrok_style_tunnels', return_value=[])
        self.mock(phone_bridge, 'free_inspect_port', return_value=4047)
        self.mock(urllib.request, 'urlopen', side_effect=AssertionError('no network'))
        self.mock(providers, 'executable', side_effect=lambda name: name)
        self.connection = self.mock(providers, '_PublicConnection')
        self.mock(routing, 'TICK', .004)
        self.mock(routing, 'RECHECK', .005)
        self.mock(routing, 'STABLE', .05)
        self.mock(tunnel, '_append_tunnel_log')
        self.available = {A, B, C}
        self.probes = []
        self.processes = []
        self.seen = []
        self.manager = tunnel.BridgeTunnel(on_url=self.seen.append)
        self.addAsyncCleanup(self.manager.stop)
        self.spawn = self.mock(asyncio, 'create_subprocess_exec', side_effect=self.launch)
        self.save()

    def save(self, **changes):
        config_store.update_pix_config(lambda cfg: providers.save_settings(cfg, {**OPTIONS, **changes}))

    async def launch(self, exe, *args, **kwargs):
        child = FakeProcess()
        self.processes.append((exe, child))
        if exe == 'cpolar':
            child.stdout.feed_data(f'public_url="{A}"\n'.encode())
        if exe == 'ngrok':
            child.stdout.feed_data(b'{"msg":"docs", "url":"https://wrong.invalid"}\n')
            child.stdout.feed_data(json.dumps(dict(msg='started tunnel', url=B)).encode() + b'\n')
        return child

    def check(self, url, port):
        self.probes.append((url, port))
        return port == 8517 and url in self.available

    def start(self):
        self.mock(providers, 'check_origin', side_effect=self.check)
        self.manager.start(8517, PAIR)

    async def test_failover_rechecks_then_stable_failback_with_cleanup(self):
        self.available.remove(A)
        self.start()
        await wait_until(lambda: self.seen == [B])
        router = self.manager.router
        self.assertEqual([p[0] for p in self.probes], [A, A, A, B])
        self.assertTrue(self.processes[0][1].terminated)
        self.assertNotIn(PAIR, repr(self.probes))
        self.assertGreater(router.cooldown, 0)
        self.available.add(A)
        router.due['cpolar'] = 0
        await asyncio.sleep(.03)
        self.assertEqual(len(self.processes), 2)
        router.cooldown = 0
        await wait_until(lambda: router.candidate and router.candidate.passes == 1)
        self.assertEqual(self.manager.url, B)
        self.assertFalse(self.processes[1][1].terminated)
        await wait_until(lambda: self.seen == [B, A])
        self.assertTrue(self.processes[1][1].terminated)
        await self.manager.stop()
        self.assertTrue(all(p.terminated for _, p in self.processes))
        self.assertFalse(self.manager.url)

    async def test_live_failure_and_disabled_failback(self):
        self.save(failback=False)
        self.start()
        await wait_until(lambda: self.seen == [A])
        router = self.manager.router
        self.available.remove(A)
        router.active.next_check = 0
        await wait_until(lambda: self.seen == [A, B])
        router.due.clear()
        router.cooldown = 0
        self.available.add(A)
        await asyncio.sleep(.06)
        self.assertEqual(len(self.processes), 2)
        self.processes[-1][1].exit()
        await wait_until(lambda: self.seen == [A, B, A])

    async def test_no_address_before_verification_or_during_backoff(self):
        self.available.clear()
        self.start()
        await wait_until(lambda: self.manager.router.retry_at)
        self.assertFalse(self.seen)
        self.assertEqual([name for name, _ in self.processes], OPTIONS['order'])
        self.assertTrue(all(p.terminated for _, p in self.processes))
        self.assertFalse(list(self.root.glob('pix-route-*')))
        self.assertGreater(self.manager.router.retry_at, 0)
        self.available.add(C)
        self.manager.router.due['natapp'] = 0
        await wait_until(lambda: self.seen == [C])
        self.assertEqual(self.manager.url, C)
        await self.manager.stop()
        self.assertFalse(list(self.root.glob('pix-route-*')))
        for call in self.spawn.await_args_list:
            for value in (PAIR, OPTIONS['ngrokToken'], OPTIONS['natappToken']):
                self.assertNotIn(value, repr(call.args))

    async def test_stale_address_is_withdrawn_and_cannot_reappear_without_proof(self):
        self.start()
        await wait_until(lambda: self.seen == [A])
        self.processes[0][1].stdout.feed_data(b'public_url="https://stale.invalid"\n')
        await wait_until(lambda: self.seen == [A, B])
        self.assertNotIn('https://stale.invalid', self.seen)

    async def test_stop_during_recovery_shuts_down_both_without_relaunch(self):
        self.available.remove(A)
        self.start()
        await wait_until(lambda: self.seen == [B])
        router = self.manager.router
        router.cooldown = 0
        router.due.clear()
        await wait_until(lambda: len(self.processes) == 3)
        await self.manager.stop()
        self.assertEqual(self.manager.state, 'stopped')
        self.assertTrue(all(p.terminated for _, p in self.processes))
        self.assertEqual(self.seen, [B])
        self.assertIsNone(self.manager.router)

    async def test_consent_validation_legacy_and_redaction(self):
        config_store.save_pix_config({})
        host = service.BridgeServices()
        self.addAsyncCleanup(host.close)
        self.assertFalse(host.snapshot()['tunnel']['routing']['smart'])
        for change in [dict(consent=False), dict(order=[]), dict(order=['ngrok', 'ngrok']),
                       dict(order=['other']), dict(smart=False), dict(failback='yes'),
                       dict(natappUrl='http://site.invalid'), dict(natappUrl=C + '/?token=secret'),
                       dict(natappUrl='https://127.0.0.1'), dict(ngrokToken=''),
                       dict(natappToken='value\nlog=x')]:
            with self.subTest(keys=list(change)), self.assertRaises(ValueError):
                await host.control({**OPTIONS, **change})
        self.assertNotIn('phone_tunnel_routing', config_store.load_pix_config())
        result = await host.control(OPTIONS)
        self.assertEqual(result['tunnel']['routing']['order'], OPTIONS['order'])
        for key in ('ngrokToken', 'natappToken'):
            self.assertNotIn(OPTIONS[key], json.dumps(result))
            self.assertNotIn(OPTIONS[key], config_store.redact_sensitive_text(json.dumps(OPTIONS)))
        await host.control({**OPTIONS, 'ngrokToken': '', 'natappToken': ''})
        self.assertEqual(config_store.load_pix_config()['ngrok_authtoken'], OPTIONS['ngrokToken'])
        self.spawn.assert_not_awaited()

    async def test_running_settings_change_revokes_old_provider_and_stop_prevents_new_attempts(self):
        self.mock(providers, 'check_origin', side_effect=self.check)
        host = service.BridgeServices()
        self.addAsyncCleanup(host.close)
        host.phone = FakePhone()
        host.phone.start(8517, PAIR)
        command = {'plugin': service.PHONE, 'scope': 'tunnel', 'start': True}
        await host.control(command)
        await wait_until(lambda: host.tunnel.url == A)
        original = self.processes[0][1]
        with self.assertRaises(ValueError):
            await host.control({**OPTIONS, 'consent': False})
        self.assertFalse(original.terminated)
        await host.control({**OPTIONS, 'order': ['ngrok']})
        self.assertTrue(original.terminated)
        await wait_until(lambda: host.tunnel.url == B)
        status = host.snapshot()['tunnel']
        self.assertEqual(status['tool'], 'ngrok')
        self.assertEqual(status['url'], B + '/?token=' + PAIR)
        await host.control({**command, 'restart': True})
        await wait_until(lambda: host.tunnel.url == B)
        await host.control({**command, 'start': False})
        self.assertIsNone(host._tunnel_day_task)
        self.assertTrue(all(p.terminated for _, p in self.processes))
        self.assertEqual([name for name, _ in self.processes], ['cpolar', 'ngrok', 'ngrok'])

    async def test_changed_natapp_port_requires_reconfirmation(self):
        self.save(order=['natapp'])
        config_store.update_pix_config(lambda cfg: cfg.update(phone_bridge_port=8899))
        self.manager.start(8899, PAIR)
        await wait_until(lambda: self.manager.router.retry_at)
        self.spawn.assert_not_awaited()
        self.assertIn('端口', self.manager.router.status['natapp'])

    async def test_http_challenge_checks_exact_host_response_not_interstitial(self):
        conn = self.connection.return_value
        response = conn.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = b'<html>not ready</html>'
        self.assertFalse(providers.check_origin(A, 8517))
        def reply(_limit):
            path = conn.request.call_args.args[1]
            self.assertRegex(path, r'^/api/tunnel-check/[a-f0-9]{32}$')
            return phone_bridge.tunnel_probe_response(8517, path.split('/')[-1])
        response.read.side_effect = reply
        self.assertTrue(providers.check_origin(B, 8517))
        self.assertFalse(providers.check_origin(B, 8899))
        response.status = 302
        self.assertFalse(providers.check_origin(C, 8517))
        self.assertNotIn(PAIR, repr(conn.request.call_args_list))
        self.assertFalse(providers.check_origin('http://example.invalid', 8517))
