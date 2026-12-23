"""Exercise the real subprocess/JSONL -> WebSocket bridge, without model/network credentials."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)
from aiohttp.test_utils import TestClient, TestServer
import pix_web_server as server

FIXTURE = '''import sys,json
for line in sys.stdin:
    cmd=json.loads(line)
    def emit(obj): print(json.dumps(obj),flush=True)
    data={'models':[{'id':'long','padding':'M'*100000}]} if cmd['type']=='get_available_models' else {}
    emit({'type':'response','success':True,'command':cmd['type'],'id':cmd['id'],'data':data})
    if cmd['type']=='prompt':
        for obj in [{'type':'agent_start'}, {'type':'message_update','assistantMessageEvent':{'type':'thinking_delta','delta':'planning'}},
          {'type':'tool_execution_update','toolCallId':'t1','partialResult':{'content':[{'type':'text','text':'working'}]}},
          {'type':'message_end','message':{'role':'assistant','content':[{'type':'text','text':'done'}]}}, {'type':'agent_settled'}]: emit(obj)
        break
'''

class LiveRpcTest(unittest.IsolatedAsyncioTestCase):
    async def test_large_catalog_then_stream_then_exit(self):
        with tempfile.TemporaryDirectory() as td:
            fixture = Path(td)/'fixture.py'
            fixture.write_text(FIXTURE, encoding='utf8')
            app = server.create_web_app(plugins_root=Path(td)/'plugins')
            with patch.object(server.pi_backend,'resolve_pi_argv',return_value=[sys.executable,'-u',str(fixture)]), patch.object(server.memory_store,'memory_context_block',return_value=''):
                async with TestClient(TestServer(app)) as client, client.ws_connect('/ws') as ws:
                    await ws.send_json({'type':'connect','project':td,'startEmpty':True})
                    types = []
                    async with asyncio.timeout(10):
                        while True:
                            packet = await ws.receive_json()
                            if packet['type']=='rpc_offline': break
                            rec = packet.get('event',{})
                            types.append(rec.get('type'))
                            if rec.get('command')=='get_available_models':
                                self.assertGreater(len(json.dumps(rec)), 65536)
                                await ws.send_json({'type':'prompt','text':'test'})
                    self.assertEqual([t for t in types if t and t!='response'],
                                     ['agent_start','message_update','tool_execution_update','message_end','agent_settled'])
