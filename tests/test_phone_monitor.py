"""Phone Monitor regression tests: local HTTP, synthetic logs, no Pi process or network provider."""
import asyncio
import base64
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import bridge_services
import config_store
from conversation_hub import ConversationHub
import phone_bridge
import sessions_store

TOKEN = '3f' * 16
MODEL = {'provider': 'demo', 'id': 'original', 'apiKey': 'fixture-only-secret', 'baseUrl': 'http://example.invalid'}


def record(id_, parent, role, text):
    return {'type': 'message', 'id': id_, 'parentId': parent,
            'message': {'role': role, 'content': [{'type': 'text', 'text': text}]}}


def journal(records):
    return b''.join(json.dumps(row).encode() + b'\n' for row in records)


class BoundedHistory(unittest.TestCase):
    def test_earlier_is_bounded_and_preserves_recent_order(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'huge.jsonl'
            with path.open('wb') as fp:
                fp.write(journal([{'type': 'session', 'cwd': directory}]))
                fp.seek(35 * 1024 * 1024)
                fp.write(b'\n')  # Opaque old record larger than every configured read window.
                for i in range(75):
                    fp.write(journal([record(f'u{i}', f'a{i-1}', 'user', f'prompt {i}'),
                                      record(f'a{i}', f'u{i}', 'assistant', f'response {i}')]))
            with patch.object(sessions_store, 'load_full_session_messages', side_effect=AssertionError('full parse')), \
                 patch.object(phone_bridge, '_read_tail_messages', wraps=phone_bridge._read_tail_messages) as tail:
                new = phone_bridge._load_session_turns_for_mobile(str(path), 15)
                older = phone_bridge._load_session_turns_for_mobile(str(path), 50)
            self.assertTrue(new['has_more'])
            self.assertEqual(older['turns'][-15:], new['turns'])
            self.assertEqual(older['turns'][0]['user_text'], 'prompt 25')
            self.assertEqual(older['turns'][-1]['asst_text'], 'response 74')
            self.assertTrue(all(call.args[2] < path.stat().st_size for call in tail.call_args_list))

    def test_tail_honors_active_branch_tombstones_and_uncommitted_lines(self):
        raw = journal([record('old', None, 'user', 'outside'),
                       record('root', 'old', 'user', 'boundary'),
                       record('fork', 'root', 'assistant', 'wrong branch'),
                       record('a', 'root', 'assistant', 'deleted'),
                       {'type': 'context_edit', 'id': 'edit', 'parentId': 'a', 'targetId': 'a', 'replacement': None},
                       record('b', 'edit', 'assistant', 'current')])
        rest = raw.index(b'\n') + 1
        raw += json.dumps(record('pending', 'b', 'user', 'not committed')).encode()
        messages, partial = phone_bridge._read_tail_messages(io.BytesIO(raw), len(raw), len(raw) - rest)
        self.assertTrue(partial)
        self.assertEqual([m['content'][0]['text'] for m in messages], ['boundary', 'current'])
        huge_line = b'x' * 500
        self.assertEqual(phone_bridge._read_tail_messages(io.BytesIO(huge_line), len(huge_line), 40), ([], True))


class FakePi:
    online = True
    running = finishing = False
    _thinking_level = 'low'

    def __init__(self, cwd, session_file):
        self.cwd = self.project = cwd
        self.session_file = session_file
        self._model = MODEL.copy()
        self._seq = 0
        self._replies = {}
        self.commands = []
        self.reject = self.ignore = False
        self.after_catalog = lambda: None

    async def _rpc_reply(self, cmd):
        self._seq += 1
        match cmd['type']:
            case 'get_state':
                return {'model': self._model, 'thinkingLevel': self._thinking_level, 'isStreaming': self.running,
                        'isCompacting': False, 'sessionFile': self.session_file, 'sessionId': 'synthetic',
                        'apiKey': 'fixture-only-state-secret'}
            case 'get_available_models':
                self.after_catalog()
                return {'models': [MODEL, {**MODEL, 'id': 'other'}, {**MODEL, 'id': 'disabled'},
                                   {**MODEL, 'id': 'https://fixture.invalid'}]}
            case 'get_available_thinking_levels':
                return {'levels': ['low', 'high', 'unknown']}
        raise AssertionError(cmd)

    async def send_cmd(self, cmd, *, reply):
        self.commands.append(cmd)
        self._seq += 1
        if not (self.ignore or self.reject):
            if cmd['type'] == 'set_model':
                self._model = {**MODEL, 'id': cmd['modelId']}
            if cmd['type'] == 'set_thinking_level':
                self._thinking_level = cmd['level']
        data = {'disposition': 'queued' if cmd.get('streamingBehavior') else 'started'}
        reply.set_result({'success': not self.reject, 'command': cmd['type'], 'data': data,
                          'error': 'fixture-only-rpc-secret'})
        return f'fake-{self._seq}'


class PairedMonitor(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.root = root
        self.ctrl = root / 'worker-fixtures'
        self.enterContext(patch.dict(os.environ, {'PIX_SUPERAGENT_DIR': str(self.ctrl)}))
        self.enterContext(patch.multiple(config_store, PIX_DIR=root, PIX_CONFIG_FILE=root / 'config.json',
                                         SESSIONS_DIR=root / 'sessions'))
        self.enterContext(patch.multiple(sessions_store, _META_CACHE_FILE=root / 'metadata.json', _MEM_CACHE={}))
        file = root / 'session.jsonl'
        file.write_bytes(journal([{'type': 'session', 'cwd': str(root)}, record('u', None, 'user', 'hello')]))
        self.hub = ConversationHub(self._send, lambda: None)
        self.events = []
        self.s = self.hub.current = FakePi(str(root), str(file))
        self.hub.sessions.append(self.s)
        self.hub.queues[self.s] = []
        self.core = bridge_services.BridgeServices()
        self.core.hub = self.hub
        self.phone = self.core.phone = phone_bridge.PhoneBridge()
        self.phone.token, self.phone.running = TOKEN, True
        self.phone.remote_command = lambda data: self.core._phone_request(self.phone, data)
        self.core.publish()
        self.server = phone_bridge._Server(('127.0.0.1', 0), phone_bridge._Handler)
        self.server.bridge = self.phone
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
        self.thread.start()

    async def _send(self, event):
        self.events.append(event)

    async def asyncTearDown(self):
        await asyncio.to_thread(self.server.shutdown)
        self.server.server_close()
        self.thread.join(timeout=1)

    async def http(self, path, payload=None, *, auth=TOKEN, target=None, method=None):
        def request():
            headers = {'Content-Type': 'application/json', 'X-Pix-Token': auth}
            if target is not None:
                headers['X-Pix-Target'] = target
            data = json.dumps(payload).encode() if payload is not None else None
            try:
                url = f'http://127.0.0.1:{self.server.server_port}{path}'
                result = urlopen(Request(url, data, headers, method=method), timeout=5)
            except HTTPError as exc:
                result = exc
            with result:
                body = result.read().decode()
                return result.code, (json.loads(body) if 'application/json' in result.headers['Content-Type'] else body)
        return await asyncio.to_thread(request)

    async def cmd(self, action, **payload):
        return await self.http('/api/cmd', {'action': action, 'target': self.phone.state['target'], **payload})

    async def test_public_tunnel_probe_is_nonce_and_port_bound(self):
        self.phone.port = self.server.server_port
        nonce = '9b' * 16
        code, proof = await self.http('/api/tunnel-check/' + nonce, auth='')
        self.assertEqual(code, 200)
        self.assertEqual(proof.encode(), phone_bridge.tunnel_probe_response(self.phone.port, nonce))
        self.assertNotIn(TOKEN, proof)
        self.assertEqual((await self.http('/api/tunnel-check/invalid', auth=''))[0], 401)
        self.assertEqual((await self.http('/api/state', auth=''))[0], 401)

    async def test_public_app_preview_and_paired_history_errors(self):
        status, html = await self.http('/', auth='')
        self.assertEqual(status, 200)
        self.assertIn('Model &amp; Thinking', html)
        self.assertIn('Unable to load messages', html)
        messages = '/api/messages?' + urlencode({'file': self.s.session_file})
        # Pre-body rejections close immediately. An unread POST body can reset Windows loopback sockets.
        for path, method in [('/api/state', 'GET'), (messages, 'GET'), ('/api/cmd', 'POST'), ('/api/upload', 'POST')]:
            self.assertEqual((await self.http(path, method=method, auth=''))[0], 401)
        self.assertEqual((await self.http('/api/state?token=%E4%BD%A0', auth=''))[0], 401)
        self.assertEqual((await self.http(messages))[1]['turns'][0]['user_text'], 'hello')
        self.assertEqual((await self.http('/api/messages?file=other.jsonl'))[0], 409)
        Path(self.s.session_file).unlink()
        self.assertFalse((await self.http(messages))[1]['ok'])
        self.assertEqual((await self.http('/api/cmd', []))[0], 400)

    async def test_blueprint_is_paired_current_project_only_and_never_a_command(self):
        from superagent_core import SuperAgentBatch, WorkerSpec
        project = self.s.project
        other = str(self.root / 'other')
        sibling = str(self.root / 'docs')
        config_store.save_pix_config({'projects': [{'path': project, 'folders': [project, sibling]}, {'path': other}]})
        self.core.publish()
        initial = self.phone.state
        self.assertTrue(initial['blueprint_available'])
        target = initial['target']
        self.assertEqual((await self.http('/api/blueprint', auth='', target=target))[0], 401)
        self.assertEqual((await self.http('/api/blueprint'))[0], 409)
        self.assertEqual((await self.http('/api/blueprint', target='wrong'))[0], 409)
        self.assertEqual((await self.http('/api/blueprint?project=other', target=target))[0], 400)
        self.assertEqual((await self.http('/api/blueprint', method='POST', target=target))[0], 404)
        self.assertEqual((await self.http('/api/blueprint', target=target))[1], {'ok': True, 'drafts': [], 'batches': []})
        db = self.root / 'blueprint_drafts.sqlite3'
        self.assertFalse(db.exists() or self.ctrl.exists())
        conn = sqlite3.connect(db)
        try:
            conn.execute('CREATE TABLE templates(project,id,document,updated)')
            self.assertEqual((await self.http('/api/blueprint', target=target))[1], {'ok': True, 'drafts': [], 'batches': []})
            conn.execute('CREATE TABLE drafts(project,goal,taskCount,updatedAt,sessionFile)')
            conn.executemany('INSERT INTO drafts VALUES (?,?,2,1,?)', [
                (project, '文档\nprivate notes', self.s.session_file), (other, 'private draft', 'private')])
            conn.commit()
        finally:
            conn.close()
        self.ctrl.mkdir()
        batch = SuperAgentBatch('b-main', 'Release', cwd=sibling, worker_ids=['a', 'b', 'c', '../bad'])
        done = SuperAgentBatch('b-done', 'History', cwd=project, worker_ids=['removed'], finished_at=1,
                               notice={'outcome': 'completed', 'doneCount': 1, 'originToken': 'private'})
        workers = [WorkerSpec('a', 'Review', 'private', status='running', model=MODEL, plan={'stage': 2}),
                   WorkerSpec('b', 'Docs', 'private', status='done', needs_review=True),
                   WorkerSpec('c', 'private', 'private')]
        for worker in workers:
            worker.cwd = other if worker.worker_id == 'c' else sibling
            worker.batch_id = batch.batch_id
            (self.ctrl / f'worker-{worker.worker_id}.json').write_text(json.dumps(worker.to_dict()))
        board = {'batches': [batch.to_dict(), done.to_dict(), dict(done.to_dict(), cwd=other, userGoal='private')]}
        (self.ctrl / 'board_state.json').write_text(json.dumps(board))
        files = [db, *self.ctrl.glob('*')]
        before = [p.read_bytes() for p in files]
        with patch.object(self.phone, 'run_command', side_effect=AssertionError('no command')):
            code, result = await self.http('/api/blueprint', target=target)
        self.assertEqual(code, 200)
        self.assertEqual(result['drafts'], [{'title': '文档', 'total': 2}])
        live, finished = result['batches']
        self.assertEqual((live['status'], live['done'], live['total']), ('running', 1, 4))
        self.assertEqual([n['name'] for n in live['nodes']], ['Docs', 'Review'])
        self.assertTrue(live['nodes'][0]['review'])
        self.assertEqual((finished['status'], finished['done']), ('completed', 1))
        for value in ('private', 'model', project, 'originToken', 'sessionFile', 'workerIds'):
            self.assertNotIn(value, str(result))
        self.assertEqual(before, [p.read_bytes() for p in files])
        self.assertEqual(self.phone.state, initial)
        self.assertIs(self.hub.current, self.s)
        self.assertEqual((self.s._seq, self.s.commands, self.events), (0, [], []))
        config_store.set_superagent_enabled(False)
        code, disabled = await self.http('/api/blueprint', target=target)
        self.assertEqual((code, disabled['batches'], disabled['drafts']), (200, [], result['drafts']))

    async def test_blueprint_rechecks_target_and_market_gate_and_fails_closed(self):
        target = self.phone.state['target']
        self.assertFalse(self.phone.state['blueprint_available'])
        self.assertEqual((await self.http('/api/blueprint', target=target))[0], 403)
        config_store.add_project(self.s.project)
        self.core.publish()
        self.ctrl.mkdir()
        (self.ctrl / 'board_state.json').write_text('broken')
        code, error = await self.http('/api/blueprint', target=target)
        self.assertEqual(code, 503)
        self.assertNotIn(str(self.root), str(error))

        def changed(*_):
            self.phone.publish_state({**self.phone.state, 'target': 'new'})
            return {'ok': True, 'private': 'stale'}

        with patch.object(phone_bridge, '_blueprint_progress', side_effect=changed):
            code, error = await self.http('/api/blueprint', target=target)
        self.assertEqual(code, 409)
        self.assertNotIn('private', error)
        config_store.set_market_native_enabled('pix-blueprint', False)
        self.core.publish()
        self.assertFalse(self.phone.state['blueprint_available'])
        self.assertEqual((await self.http('/api/blueprint', target=target))[0], 403)

    async def test_sidebar_lists_projects_and_reads_only_catalog_history(self):
        root = self.root
        project = root / 'project'
        secondary = root / 'previous-folder'
        config_store.save_pix_config({'projects': [{'name': 'Demo Folder', 'path': str(project),
                                                   'session_folders': [str(secondary)]}]})
        folder = config_store.SESSIONS_DIR / 'fixture'
        folder.mkdir(parents=True)

        def add(id_, cwd, text):
            file = folder / (id_ + '.jsonl')
            file.write_bytes(journal([{'type': 'session', 'id': id_, 'cwd': str(cwd)},
                                      record('u', None, 'user', text)]))
            return file

        old = add('old', secondary, 'Read this earlier thread')
        records = [json.loads(line) for line in old.read_bytes().splitlines()]
        records[1]['message']['content'].append({'type': 'image', 'data': 'dGVzdA==', 'mimeType': 'image/png'})
        old.write_bytes(journal(records))
        common = add('common', root, 'General thread')
        archived = add('archived', project, 'Archived thread')
        (folder / 'bad-header.jsonl').write_bytes(b'[]\n')
        mixed = add('mixed', project, 'Mixed journal still listed')
        with mixed.open('ab') as fp:
            fp.write(journal([['malformed record'], {'type': 'message', 'message': 'malformed message'}]))
        config_store.update_pix_config(lambda cfg: cfg.update(session_names={str(old): 'Named history'},
                                                              archived_sessions=[str(archived)]))
        self.assertEqual((await self.http('/api/threads', auth=''))[0], 401)
        status, catalog = await self.http('/api/threads')
        self.assertEqual(status, 200)
        self.assertNotIn(str(root), json.dumps(catalog))
        groups = {p['name']: p for p in catalog['projects']}
        self.assertEqual({t['title'] for t in groups['Demo Folder']['threads']}, {'Named history', 'Mixed journal still listed'})
        self.assertEqual([t['title'] for t in groups['通用对话']['threads']], ['General thread'])
        key = next(t['id'] for t in groups['Demo Folder']['threads'] if t['title'] == 'Named history')
        url = '/api/messages?' + urlencode({'thread': key})
        self.assertEqual((await self.http(url, auth=''))[0], 401)
        with patch.object(phone_bridge, '_materialize_b64_media', side_effect=AssertionError('read-only history')):
            status, result = await self.http(url)
        self.assertEqual(status, 200)
        self.assertEqual(result['turns'][0]['user_text'], 'Read this earlier thread')
        self.assertNotIn('file', result)
        self.assertNotIn('cwd', result)
        self.assertEqual((await self.http('/api/messages?' + urlencode({'thread': self.phone.thread_key(str(archived))})))[0], 404)
        self.assertEqual((await self.http('/api/messages?' + urlencode({'file': str(common)})))[0], 409)
        self.assertEqual((await self.cmd('send', text='wrong thread', session_file=str(old)))[0], 409)
        self.assertEqual((await self.cmd('send', text='wrong target', target=key))[0], 409)
        self.assertEqual(self.phone.sessions, {self.s.session_file})
        config_store.update_pix_config(lambda cfg: cfg['archived_sessions'].append(str(old)))
        self.assertEqual((await self.http(url))[0], 404, 'A cached catalog ID must not bypass archive')

    async def test_catalog_skips_symlink_journals_before_parsing_metadata(self):
        root = config_store.SESSIONS_DIR
        folder = root / 'fixture'
        folder.mkdir(parents=True)
        outside = self.root / 'outside'
        outside.mkdir()
        elsewhere = outside / 'external.jsonl'
        elsewhere.write_bytes(journal([{'type': 'session', 'cwd': str(self.root)}, record('u', None, 'user', 'Outside')]))
        file_link, dir_link = folder / 'link.jsonl', root / 'linked-folder'
        try:
            file_link.symlink_to(elsewhere)
            dir_link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            # Windows without Developer Mode: simulate only the final path resolution.
            if not file_link.exists():
                file_link.write_bytes(elsewhere.read_bytes())
            if not dir_link.exists():
                dir_link.mkdir()
                (dir_link / elsewhere.name).write_bytes(elsewhere.read_bytes())
            resolve = type(root).resolve

            def resolved(path, *args, **kwargs):
                if path in (file_link, dir_link / elsewhere.name):
                    return elsewhere
                return resolve(path, *args, **kwargs)

            self.enterContext(patch.object(type(root), 'resolve', resolved))
        with patch.object(sessions_store, '_get_cached_meta', wraps=sessions_store._get_cached_meta) as parse:
            status, result = await self.http('/api/threads')
        self.assertEqual(status, 200)
        self.assertFalse(any(g['threads'] for g in result['projects']))
        parse.assert_not_called()

    async def test_catalog_epoch_changes_on_real_bridge_restart(self):
        bridge = phone_bridge.PhoneBridge()
        self.addAsyncCleanup(asyncio.to_thread, bridge.stop)
        server = phone_bridge._Server
        with patch.object(phone_bridge, '_Server', side_effect=lambda address, handler: server(('127.0.0.1', address[1]), handler)):
            self.assertTrue((await asyncio.to_thread(bridge.start, 0, TOKEN))[0])
            old = bridge.thread_key('')
            bridge.thread_catalog()
            await asyncio.to_thread(bridge.stop)
            self.assertTrue((await asyncio.to_thread(bridge.start, 0, TOKEN))[0])
        self.assertNotEqual(bridge.thread_key(''), old)
        self.assertEqual(bridge._catalog_cache, (0.0, [], {}))

    async def test_idle_event_stream_sends_browser_visible_heartbeat(self):
        def read_events():
            request = Request(f'http://127.0.0.1:{self.server.server_port}/api/events',
                              headers={'X-Pix-Token': TOKEN})
            with urlopen(request, timeout=2) as response:
                return [response.readline().strip() for _ in range(8)]

        with patch.object(phone_bridge, '_SSE_HEARTBEAT', .03):
            lines = await asyncio.to_thread(read_events)
        self.assertIn(b'event: state', lines)
        self.assertIn(b'event: heartbeat', lines)

    async def test_bridge_start_rotates_short_legacy_pairing_codes(self):
        config_store.save_pix_config({'phone_bridge_token': 'deadbeef'})
        token = phone_bridge.load_token()
        self.assertRegex(token, r'^[0-9a-f]{32}$')
        self.assertEqual(phone_bridge.load_token(), token)
        config_store.save_pix_config({'phone_bridge_token': TOKEN})
        self.assertEqual(phone_bridge.load_token(), TOKEN)

    async def test_prompt_rejection_and_steer_receipt_are_not_optimistic(self):
        self.s.reject = True
        code, result = await self.cmd('send', text='draft')
        self.assertEqual(code, 503)
        self.assertNotIn('fixture-only', str(result))
        self.assertFalse(self.events)
        self.s.reject, self.s.running = False, True
        code, result = await self.cmd('steer', text='steer')
        self.assertEqual((code, result['disposition']), (200, 'steered'))
        self.assertEqual(self.s.commands[-1]['streamingBehavior'], 'steer')
        self.assertTrue(self.events[-1]['steering'])

    async def test_queue_consumes_staged_files_and_rejects_paths_or_stale_sessions(self):
        self.s.running = True
        target = self.phone.state['target']
        code, staged = await self.http('/api/upload', {'target': target, 'name': 'phone.wav',
                                                      'data': base64.b64encode(b'dummy').decode()})
        self.assertEqual(code, 200)
        self.assertNotIn('path', staged)
        self.assertEqual((await self.cmd('queue', attachments=[self.s.session_file]))[0], 400)
        self.assertEqual((await self.cmd('queue', images=[{'type': 'image'}]))[0], 400)
        code, result = await self.cmd('queue', attachments=[staged['upload_id']])
        self.assertEqual((code, result['disposition']), (200, 'queued'))
        self.assertFalse(self.s.commands)
        self.assertEqual(self.phone.state['projects'][0]['queued_items'], [{'text': '', 'attachment_count': 1}])
        self.assertTrue(Path(self.hub.queues[self.s][0]['attachments'][0]['path']).is_file())
        self.assertEqual((await self.cmd('queue', attachments=[staged['upload_id']]))[0], 400)
        self.hub.view = 17  # A new view of the same file must not inherit a stale action.
        self.assertEqual((await self.cmd('queue', text='wrong view'))[0], 409)
        self.core.publish()
        self.assertNotEqual(self.phone.state['target'], target)
        self.hub.queues[self.s] *= 6
        self.assertEqual((await self.cmd('queue', text='full'))[0], 409)

    async def test_model_controls_verify_and_reject_unavailable_busy_or_stale_options(self):
        with patch.object(config_store, 'get_disabled_models', return_value={('demo', 'disabled')}):
            code, data = await self.cmd('controls')
            self.assertEqual(code, 200)
            self.assertEqual([m['id'] for m in data['models']], ['original', 'other'])
            self.assertEqual(data['levels'], ['low', 'high'])
            self.assertNotIn('fixture-only', json.dumps([data, self.phone.state]))
            guard = {'expected_model': data['model'], 'expected_thinking': data['thinking']}
            self.assertEqual((await self.cmd('set_thinking', level='xhigh', **guard))[0], 400)
            self.s.ignore = True
            self.assertEqual((await self.cmd('set_thinking', level='high', **guard))[0], 409)
            self.s.ignore = False
            code, result = await self.cmd('set_thinking', level='high', **guard)
            self.assertEqual((code, result['thinking']), (200, 'high'))
            candidate = {'provider': 'demo', 'id': 'other'}
            self.assertEqual((await self.cmd('set_model', model=candidate, **guard))[0], 409)
            guard['expected_thinking'] = 'high'
            self.hub.pending.add(self.s)
            self.assertEqual((await self.cmd('set_model', model=candidate, **guard))[0], 409)
            self.hub.pending.clear()
            self.assertEqual((await self.cmd('set_model', model=candidate, **guard))[1]['model'], candidate)
            self.s.after_catalog = lambda: setattr(self.hub, 'current', None)
            self.assertEqual((await self.cmd('controls'))[0], 409)
