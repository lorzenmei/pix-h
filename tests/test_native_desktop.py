"""Host-side native adapters: no desktop installation or real provider credentials."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)
import config_store
from conversation_hub import ConversationHub
from superagent_runtime import SuperAgentRuntime
from aiohttp.test_utils import TestClient, TestServer
from pix_web_server import create_web_app

class NativeDesktopTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.root=Path(tmp.name)
        for key,val in {'PIX_DIR':self.root,'PIX_CONFIG_FILE':self.root/'config.json','AUTH_FILE':self.root/'auth.json','MODELS_FILE':self.root/'models.json','PI_AGENT_DIR':self.root/'agent'}.items():
            p=patch.object(config_store,key,val); p.start(); self.addCleanup(p.stop)
        p=patch.dict('os.environ',PIX_SUPERAGENT_DIR=str(self.root/'sa')); p.start();self.addCleanup(p.stop)

    async def test_queue_background_unread_read(self):
        send=AsyncMock()
        class Session:
            def __init__(self,fn):self.send_cmd=AsyncMock(return_value='rid');self.stop=AsyncMock();self.running=False
            async def start(self,proj,file,start_empty): self.project,self.session_file=proj,file;return True,''
        hub=ConversationHub(send,Session)
        a=await hub.select('p','chat-a',False);a.running=True
        for i in range(7): await hub.queue('task '+str(i))
        self.assertEqual(len(hub.queues[a]),6)
        await hub.select('p','chat-b',False);a.stop.assert_not_awaited()
        # In the real app AsyncPiSession._settle() clears `running` BEFORE it hands the
        # agent_settled packet to the hub; mirror that ordering in the fake.
        a.running = False
        await hub.event(a,{'type':'pi_event','event':{'type':'agent_settled'}})
        self.assertTrue(config_store.is_session_unread('chat-a'))
        # Queued dispatch runs as a background task so agent_settled is never blocked; let it run.
        for _ in range(20):
            if a.send_cmd.await_args_list: break
            await asyncio.sleep(0.01)
        a.send_cmd.assert_awaited_with({'type':'prompt','message':'task 0'})
        await hub.select('p','chat-a',False)
        self.assertFalse(config_store.is_session_unread('chat-a'));self.assertEqual(len(hub.queues[a]),5)
        await hub.close()

    async def test_native_market_and_credentials(self):
        app=create_web_app(plugins_root=self.root/'plugins')
        async with TestClient(TestServer(app)) as c:
            rows=(await (await c.get('/api/native-market')).json())['items'];ids={x['id'] for x in rows}
            self.assertTrue({'pix-feishu-bridge','pix-phone-monitor'}<=ids)
            r=await c.post('/api/native-market/action',json={'op':'publish','id':'unit-example','skill':'# fixture'})
            self.assertTrue((await r.json())['ok']); self.assertTrue((self.root/'agent/skills/unit-example/SKILL.md').exists())
            r=await c.post('/api/auth/key',json={'provider':'local-test','api_key':'test-fixture','base_url':'http://localhost:8010/v1','models':'test-model'})
            self.assertEqual((await r.json())['count'],1)
            self.assertEqual(config_store.load_custom_providers()['local-test']['models'][0]['id'],'test-model')
            self.assertNotIn('test-fixture',await (await c.get('/api/auth')).text())

    async def test_phone_pairing_and_language(self):
        import socket
        from aiohttp import ClientSession
        import i18n
        p=patch.object(i18n,'_LANG',None);p.start();self.addCleanup(p.stop)
        app=create_web_app(plugins_root=self.root/'plugins')
        async with TestClient(TestServer(app)) as c:
            r=await c.post('/api/language',json={'lang':'en'});self.assertEqual((await r.json())['lang'],'en')
            self.assertEqual(config_store.load_pix_config()['lang'],'en')
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
            path='/api/native-market/bridges'; kind='pix-phone-monitor'
            await c.post('/api/native-market/action',json={'op':'install','id':kind})
            r=await c.post(path,json={'plugin':kind,'start':True,'port':port});data=await r.json()
            self.assertTrue(data['phone'],data)
            async with ClientSession() as mobile:
                url=f'http://127.0.0.1:{port}/api/state';self.assertEqual((await mobile.get(url)).status,401)
                self.assertEqual((await mobile.get(url+'?'+data['url'].split('?')[1])).status,200)
            self.assertFalse((await (await c.post(path,json={'plugin':kind,'start':False})).json())['phone'])

    async def test_native_scheduler_executes_stage_plan(self):
        from host_events import Event
        clients=[]
        class Fake:
            def __init__(self,owner): self.eventReceived=Event();self.processExited=Event();clients.append(self)
            def start(self,**kw):return True,''
            def prompt(self,*a,**kw):return 'rid'
            def stop(self):pass
        with patch('superagent_runtime.resolve_pi_argv',return_value=['pi']),patch('superagent_runtime.PiRpcClient',Fake):
            rt=SuperAgentRuntime(); batch=rt.begin_batch('review',str(self.root),planning=True)
            tasks=[{'name':'review','task':'inspect project','taskKey':'first','writePaths':[]},
                   {'name':'report','task':'summarize','taskKey':'next','stage':2,'writePaths':[]}]
            self.assertTrue(rt.submit_plan(batch.batch_id,tasks)['ok']); rt.close_dispatch(batch.batch_id)
            await asyncio.sleep(.05);self.assertEqual(len(clients),1)
            clients[0].eventReceived.emit({'type':'message_end','message':{'role':'assistant','stopReason':'stop','content':[{'type':'text','text':'TASK_COMPLETE: reviewed'}]}})
            clients[0].eventReceived.emit({'type':'agent_settled'});await asyncio.sleep(.05)
            self.assertEqual(len(clients),2); rt.kill_all()
