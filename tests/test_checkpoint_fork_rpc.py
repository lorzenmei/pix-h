"""The first prompt in a message fork is sent to the new journal, never its parent."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)
import pix_web_server as server


FAKE_PI = '''import json, sys
from pathlib import Path
file = Path(sys.argv[sys.argv.index('--session') + 1])
for line in sys.stdin:
    cmd = json.loads(line)
    t = cmd['type']
    data = {'sessionFile': str(file)} if t == 'get_state' else {}
    if t == 'prompt':
        parent = json.loads(file.read_text(encoding='utf-8').splitlines()[-1])['id']
        with file.open('a', encoding='utf-8') as out:
            out.write(json.dumps({'type':'message','id':'new-prompt','parentId':parent,
                                  'message':{'role':'user','content':cmd['message']}}) + '\\n')
    print(json.dumps({'type':'response','success':True,'id':cmd['id'],'command':t,'data':data}), flush=True)
'''


class CheckpointForkRpcTests(unittest.IsolatedAsyncioTestCase):
    async def test_user_checkpoint_prefills_draft_and_rpc_opens_only_the_fork(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        journal = root / 'original.jsonl'
        rows = [
            {'type': 'session', 'version': 3, 'id': 'original', 'cwd': str(root)},
            {'type': 'message', 'id': 'one', 'parentId': None, 'message': {'role': 'user', 'content': 'first'}},
            {'type': 'message', 'id': 'two', 'parentId': 'one', 'message': {'role': 'assistant', 'content': 'answer'}},
            {'type': 'message', 'id': 'three', 'parentId': 'two', 'message': {'role': 'user', 'content': 'revisit'}},
        ]
        original = ''.join(json.dumps(row) + '\n' for row in rows).encode()
        journal.write_bytes(original)
        fixture = root / 'fake_pi.py'
        fixture.write_text(FAKE_PI, encoding='utf-8')
        self.enterContext(patch.object(server.config_store, 'SESSIONS_DIR', root))
        self.enterContext(patch.object(server.pi_backend, 'resolve_pi_argv', return_value=[sys.executable, '-u', str(fixture)]))
        app = server.create_web_app(plugins_root=root / 'plugins')
        async with TestClient(TestServer(app)) as client:
            history = await (await client.get('/api/session/messages', params={'file': str(journal)})).json()
            self.assertEqual(history['messages'][-1]['checkpoint_id'], 'three')
            denied = await client.post('/api/session/fork', json={'file': str(journal), 'entry_id': 'stale'})
            self.assertEqual(denied.status, 409)
            resp = await client.post('/api/session/fork', json={'file': str(journal), 'entry_id': 'three'})
            fork = await resp.json()
            self.assertEqual(resp.status, 200, fork)
            self.assertEqual(fork['text'], 'revisit')
            fork_file = Path(fork['file'])
            async with client.ws_connect('/ws') as ws, asyncio.timeout(10):
                await ws.send_json({'type': 'connect', 'project': str(root), 'sessionFile': fork['file'], 'view': 1})
                while (packet := await ws.receive_json())['type'] != 'connected':
                    pass
                self.assertTrue(packet['ok'], packet)
                self.assertEqual(Path(packet['sessionFile']), fork_file)
                await ws.send_json({'type': 'prompt', 'text': 'revised question', 'view': 1})
                while (await ws.receive_json()).get('event', {}).get('command') != 'prompt':
                    pass
            self.assertEqual(journal.read_bytes(), original)
            fork_entries = [json.loads(line) for line in fork_file.read_text(encoding='utf-8').splitlines()]
            self.assertEqual([e['id'] for e in fork_entries[1:]], ['one', 'two', 'new-prompt'])
            self.assertIn('revised question', fork_entries[-1]['message']['content'])
