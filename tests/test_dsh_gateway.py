"""Real Cordis host, temporary registry, no external model or user sessions."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)
import dsh_gateway
import dsh_sidecar as sidecar
from plugin_inventory import PluginInventory, sidecar_item

_FIXED_CORS = {'Access-Control-Allow-Origin': 'fixture://agentero-live', 'Access-Control-Allow-Headers': '*',
                'Access-Control-Allow-Methods': 'GET, POST, PUT, OPTIONS'}

HOST = '''
export const inject = ['storage','settings','tools','sessionQuery','agents'];
export function apply(ctx) {
  const count = ctx.storage.get('runs', 0) + 1;
  ctx.storage.set('runs', count);
  ctx.settings.set('echo', 'demo');
  ctx.commands.register({name:'recent', handler:async () => {
    const [chat] = await ctx.sessionQuery.list();
    return { chat, messages: await ctx.sessionQuery.messages(chat.id, 20), count };
  }});
  ctx.commands.register({name:'draft', handler:({sessionId}) =>
    ctx.agents.get(sessionId)?.inject({role:'user',content:[{type:'text',text:'ref'}]})});
  ctx.commands.register({name:'assistant', handler:() => ctx.agents.run?.('short prompt')});
  ctx.commands.register({name:'discovery', handler:async () => ({
    legacyStream:typeof ctx.llm.stream, chats:await ctx.sessionQuery.list(),
    rawKey:await ctx.credentials.resolve('PIX_DSH_TEST_MARKER'),
  })});
  ctx.tools.register({name:'read', parameters:{type:'object',properties:{}},
    execute:() => ctx.settings.get('echo'), output:{render:(_,value)=>[{type:'text',text:value}]}});
}
'''


# Pinned upstream plugin used as the Sessions Bridge acceptance target (npm, MIT, no runtime deps).
# Installed into the test's isolated runtime directory only; never into the user's ~/.pi/pix.
SESSION_COPY_NPM = 'dsh-session-copy'
SESSION_COPY_VERSION = '1.8.1'


def write_sample_pdf(path: Path) -> None:
    """A fixed two-page PDF with a known marker on page 2, for the pdfium rendering check."""
    from io import BytesIO
    from reportlab.pdfgen import canvas
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=(595, 842))
    c.setFont('Helvetica', 24)
    c.drawString(72, 760, 'Pix-H sample paper')
    c.setFont('Helvetica', 12)
    c.drawString(72, 730, 'Page one: generated offline for the Agentero PDF acceptance.')
    c.showPage()
    c.setFont('Helvetica', 18)
    c.drawString(72, 760, 'Second page marker PIXPDFMARKER')
    c.showPage()
    c.save()
    path.write_bytes(buf.getvalue())


@unittest.skipUnless(shutil.which('node'), 'Node required')
class GatewayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.mods = self.root / 'node_modules'
        self.enterContext(patch.object(sidecar, 'runtime_dir', return_value=self.root))
        self.enterContext(patch.object(sidecar, 'dsh_home_dir', return_value=self.root / 'home'))
        self.enterContext(patch.multiple(sidecar.config_store, PIX_DIR=self.root, PI_AGENT_DIR=self.root / 'agent'))
        self.enterContext(patch.object(sidecar, '_disable_conflicting_ai_drafts', return_value=[]))
        self.local_modules = Path.home() / '.pi/pix/dsh-runtime/node_modules'
        self.enterContext(patch.dict(os.environ, HOME=str(self.root), USERPROFILE=str(self.root),
                                     PIX_DSH_TEST_MARKER='do-not-export'))
        self.chat = self.root / 'file.jsonl'
        self.chat.write_text('\n'.join(map(json.dumps, [
            {'type': 'session', 'id': 'test', 'cwd': 'C:\\probe'},
            {'type': 'message', 'id': 'a', 'message': {'role': 'user', 'content': 'abc'}},
            {'type': 'message', 'id': 'b', 'parentId': 'a', 'message': {'role': 'assistant', 'content': [
                {'type': 'thinking', 'thinking': 'private'}, {'type': 'text', 'text': 'ok'}]}},
        ])) + '\n', encoding='utf8')
        self.hub = SimpleNamespace(current=SimpleNamespace(session_file=str(self.chat)), send_current=AsyncMock())

    async def start(self, name='demo'):
        if name == 'demo':
            base = self.mods / name
            base.mkdir(parents=True)
            (base / 'index.js').write_text(HOST, encoding='utf8')
            (base / 'package.json').write_text(json.dumps(dict(name=name, type='module', main='index.js', version='1.0.0')))
        row = dict(sidecar.inspect_installed_pkg(name, rt_dir=self.root), installed_at=1, enabled=True)
        sidecar._save_installed_packages([row])
        app = web.Application()
        self.mgr = sidecar.register_dsh_sidecar(app)
        self.mgr.gateway.hubs = [self.hub]
        app.router.add_post('/api/plugins/manage', PluginInventory(None, None, self.mgr).manage)
        # Serve the acceptance page from this origin so every client call is same-origin.
        async def _live_page(req):
            # ?fixture=<name>.js serves another acceptance bundle; ?session_id / ?session_file are
            # read by fixtures that need the selected chat's DSH identity.
            fixture = req.query.get('fixture', 'fixture.js')
            inject = ''
            if req.query.get('session_id'):
                sid_js = json.dumps(req.query['session_id'])
                file_js = json.dumps(req.query.get('session_file', ''))
                inject += f'<script>window.__PIX_SESSION_ID__={sid_js};window.__PIX_SESSION_FILE__={file_js}</script>'
            return web.Response(text=f'<!doctype html><div id="root"></div>{inject}<script src="/live/{fixture}"></script>',
                                content_type='text/html')

        async def _live_script(req):
            name = Path(req.match_info['name']).name
            return web.Response(body=(self.root / 'live' / name).read_bytes(),
                                content_type='text/javascript')

        app.router.add_get('/live', _live_page)
        app.router.add_get('/live/{name}', _live_script)
        self.client = await self.enterAsyncContext(TestClient(TestServer(app)))
        result = await (await self.client.get('/api/dsh-runtime/status')).json()
        item = sidecar_item(result['plugins'][0])
        self.req = dict(op='capabilities', key=item['key'], version=item['version'], confirm=True,
                        revision=item['gateway']['revision'], grants=['tools', 'agents', 'sessionQuery'])
        return item

    async def grant(self, **fields):
        resp = await self.client.post('/api/plugins/manage', json={**self.req, **fields})
        self.assertEqual(resp.status, 200, await resp.text())
        return self.mgr.snapshot()['plugins'][0]

    async def call_extension(self, suffix, args):
        argv, env = [], {}
        self.mgr.prepare_pi(argv, env)
        self.assertEqual(argv[0], '--extension')
        proc = await asyncio.create_subprocess_exec('node', '--input-type=module', '-e', '''
          import {pathToFileURL} from 'node:url';
          const {default:load} = await import(pathToFileURL(process.argv[1]));
          const tools = [];
          await load({registerTool: tool => tools.push(tool)});
          if (process.env.PIX_DSH_TOOLS_TOKEN) throw Error('inherited token');
          const tool = tools.find(t => t.name.endsWith(process.argv[2]));
          console.log(JSON.stringify(await tool.execute('call',JSON.parse(process.argv[3]))));
        ''', argv[1], suffix, json.dumps(args), env={**os.environ, **env},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(proc.communicate(), 10)
        self.assertEqual(proc.returncode, 0, err)
        return json.loads(out)['content'][0]['text']

    async def verify_pi_registration(self, expected):
        # Real Pi CLI, no prompt, model request, or access to the user's Pi home.
        argv = sidecar.pi_backend.resolve_pi_argv()
        self.assertTrue(argv and len(argv) == 2 and Path(argv[0]).stem.lower() == 'node')
        probe = self.root / 'inspect.mjs'
        probe.write_text('''import fs from 'node:fs';
          export default function(pi) {
            pi.on('session_start', () => {
              fs.writeFileSync('active.json', JSON.stringify(pi.getActiveTools()));
            });
          }''', encoding='utf8')
        env = {**os.environ, 'PI_CODING_AGENT_DIR': str(self.root/'empty-agent'), 'PI_OFFLINE':'1'}
        args = [*argv, '--mode','rpc','--offline','--no-approve','--no-extensions','--no-skills',
                '--no-mcp','--no-session','--no-context-files']
        self.mgr.prepare_pi(args, env)
        proc = await asyncio.create_subprocess_exec(*args, '--extension', str(probe), env=env, cwd=self.root,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            _, err = await asyncio.wait_for(proc.communicate(b'{"type":"get_state"}\n'), 25)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        active = self.root / 'active.json'
        self.assertTrue(active.exists(), err[-512:])
        self.assertTrue(set(expected).issubset(json.loads(active.read_text())), err[-512:])

    async def test_management_and_pi_bridge_lifecycle(self):
        item = await self.start()
        self.assertEqual(item['runtime_status'], 'blocked')
        self.assertEqual(item['gateway']['grants'], [])
        self.assertNotIn('service:settings', item['missing_capabilities'])
        for fields in [dict(key='web:demo'), dict(confirm=False), dict(version='1'), dict(revision='old'),
                       dict(grants=['agents.run']), dict(grants=['credentials'])]:
            r = await self.client.post('/api/plugins/manage', json={**self.req, **fields})
            self.assertIn(r.status, (400, 409))
        r = await self.client.post('/api/plugins/manage', json=self.req, headers={'Origin': 'https://other.invalid'})
        self.assertEqual(r.status, 403)
        current = await self.grant()
        self.assertEqual(current['runtime_status'], 'running', current)
        self.assertEqual(await self.call_extension('_read', {}), 'demo')
        api = self.mgr._get_client()
        url = f'http://127.0.0.1:{self.mgr.port}/_pix/tools'
        self.assertEqual((await api.get(url)).status, 403)
        self.assertEqual((await api.post(self.mgr.gateway.url, json={})).status, 403)
        headers = {'Authorization': 'Bearer ' + self.mgr.gateway.tools_token}
        tool, = await (await api.get(url, headers=headers)).json()
        result = (await self.mgr.run_command('recent'))['result']
        self.assertEqual(result['messages'], [{'role':'user','text':'abc'}, {'role':'assistant','text':'ok'}])
        self.assertNotIn(str(self.chat), json.dumps(result))
        sid = result['chat']['id']
        await self.mgr.run_command('draft', session_id='wrong')
        self.hub.send_current.assert_not_called()
        await self.mgr.run_command('draft', session_id=sid)
        self.assertEqual(self.hub.send_current.await_args.args[1]['type'], 'plugin_draft')
        with patch.object(dsh_gateway, 'run_agent', new=AsyncMock(return_value='answer')) as run:
            await self.mgr.run_command('assistant')
            run.assert_not_called()
            await self.grant(grants=[*self.req['grants'], 'agents.run'])
            self.assertEqual((await self.mgr.run_command('assistant'))['result'], {'text': 'answer'})
            run.assert_awaited_once_with('short prompt')
        self.assertEqual((await self.mgr.run_command('recent'))['result']['count'], 2)
        stale = await api.post(url+'/call', headers=headers, json={**tool, 'args': {}})
        self.assertEqual(stale.status, 400)
        self.assertEqual((await self.grant(grants=[]))['runtime_status'], 'blocked')
        self.assertEqual(await (await api.get(url, headers=headers)).json(), [])
        self.assertEqual(self.mgr.snapshot()['commands'], [])
        self.assertNotIn('gateway', sidecar.list_installed_packages()[0])

    async def test_ambiguous_session_and_legacy_model_access(self):
        await self.start()
        await self.grant()
        sid = dsh_gateway.session_id(str(self.chat))
        self.mgr.gateway.hubs.append(SimpleNamespace(current=None))
        self.assertEqual((await self.mgr.run_command('discovery'))['result'],
                         {'legacyStream':'undefined', 'chats':[]})
        await self.mgr.run_command('draft', session_id=sid)
        self.hub.send_current.assert_not_awaited()
        self.mgr.gateway.hubs.pop()
        self.hub.current.session_file = str(self.root / 'different.jsonl')
        await self.mgr.run_command('draft', session_id=sid)
        self.hub.send_current.assert_not_awaited()
        await self.grant(grants=[*self.req['grants'], 'agents.run'])
        self.assertEqual((await self.mgr.run_command('discovery'))['result']['legacyStream'], 'function')

    async def test_revision_and_cancellation(self):
        await self.start()
        await self.grant(grants=[*self.req['grants'], 'agents.run'])
        entered = asyncio.Event()
        async def wait(_prompt):
            entered.set()
            await asyncio.Future()
        with patch.object(dsh_gateway, 'run_agent', wait):
            task = asyncio.create_task(self.mgr.run_command('assistant'))
            await asyncio.wait_for(entered.wait(), 3)
            self.assertFalse((await self.mgr.run_command('assistant'))['ok'])
            row, = sidecar.list_installed_packages()
            sidecar._save_installed_packages([{**row, 'installed_at': 2}])
            await self.mgr.reload()
            self.assertFalse((await asyncio.wait_for(task, 3))['ok'])
        self.assertFalse(self.mgr.gateway.running)
        self.assertEqual(self.mgr.snapshot()['plugins'][0]['gateway']['grants'], [])

    @unittest.skipUnless(os.environ.get('PIX_TEST_AGENTERO_UPSTREAM') == '1', 'opt-in pinned local source')
    async def test_original_agentero_clients_against_real_host(self):
        # Full stack: real Node host + temporary vault + the four unmodified client bundles in
        # an isolated Electron window. Exercises library, notes, settings and the PDF viewer.
        names = ['agentero-dsh' + suffix for suffix in ('', '-host', '-library', '-notes', '-pdf')]
        for name in names + ['tar','fflate','minipass','minizlib','chownr','yallist','@isaacs/fs-minipass','@embedpdf/pdfium']:
            await asyncio.to_thread(shutil.copytree, self.local_modules / name, self.mods / name)
        vault = self.root / 'vault'
        for name in ('.agentero', 'papers', 'notes'):
            (vault / name).mkdir(parents=True)
        (vault / 'notes' / 'welcome.md').write_text('# Welcome\n\nA vault note.', encoding='utf8')
        write_sample_pdf(vault / 'papers' / 'sample.pdf')
        await self.start(names[0])
        await self.grant(grants=['agents', 'tools'])
        # The TestClient already runs a real loopback server exposing exactly the Sidecar routes.
        base = str(self.client.make_url('/')).rstrip('/')
        probe = await self.client.get('/agentero/api/vault', headers={'Origin': 'fixture://agentero-live'})
        self.assertEqual(probe.status, 200, await probe.text())
        info = await probe.json()
        headers = {'Origin': base, 'x-agentero-vault': info['scope']}
        res = await self.client.put('/agentero/api/vault', json={'path': str(vault)}, headers=headers)
        self.assertEqual(res.status, 200, await res.text())
        try:
            result = await asyncio.wait_for(asyncio.to_thread(self._run_electron_clients, base), 170)
        finally:
            pass
        self.assertNotIn('fatal', result, result)
        self.assertEqual(result['errors'], [], result)
        self.assertEqual(result['denied'], [], result)
        self.assertEqual(result['stacks'], [], result)
        self.assertEqual(result['remaining'], [0, 0, 0, 0], 'every slot is released on unload')
        planned = self.mgr.snapshot()['plugins'][0]['bundle_entries']
        expected = {entry['id'] for entry in planned}
        self.assertEqual({s['id'] for s in result['states']}, expected, result['states'])
        for report in result['states']:
            self.assertEqual(report['status'], 'mounted', report)
            self.assertEqual(report['error'], '', report)
        # Every upstream surface rendered real content from the temporary vault.
        self.assertTrue(result['library']['ok'] and result['notes']['ok'] and result['settings']['ok'] and result['pdf']['ok'], result)
        self.assertEqual(result['remaining'], [0, 0, 0, 0], result)
        self.assertIn('vault note', result['notes']['text'].lower(), result['notes'])
        self.assertEqual(Path(result['vaultPath']), vault)
        self.assertIn('A vault note.', result['noteText'])
        # Real PDF: the upstream viewer fetched pdfium.wasm and the paper, then painted it in the sandbox.
        render = result['pdfRender']
        self.assertNotIn('error', render, render)
        self.assertTrue(render['opened'], render)
        self.assertTrue(render['wasm'] and render['wasm'][0].startswith('200'), render)
        self.assertTrue(render['pdf'] and render['pdf'][0].startswith('200'), render)
        self.assertEqual(render['pages'], 2, render)
        self.assertTrue(render['canvases'] >= 1 or render['tiles'], render)
        ink = render['tileInk']
        self.assertNotIn('error', ink, render)
        self.assertGreater(ink['dark'], 20, render)
        # Paper listing shells out to the external `agentero` CLI, which the isolated test host lacks.
        # The SDK must surface the upstream failure verbatim, never synthesize an empty catalog.
        self.assertIn('502 /agentero/api/papers', result.get('http', []), result.get('http'))
        self.assertEqual(result['configEntry'], 'agentero-host')
        self.assertIn('agenteroBin', result['configFields'])
        self.assertEqual(result['saveResult'], {'ok': True}, result.get('http'))
        self.assertEqual(result['savedValue'], 'agentero-test')
        # The settings page shows the persisted value through the live Node activation.
        # The upstream settings section shows the vault the plugin persisted, in its own input.
        self.assertEqual(result['savedValue'], 'agentero-test', 'Node activation returns the saved value')
        self.assertIn(str(vault), result['settingsInputs'], result['settingsInputs'])
        self.assertIn('知识库', result['settings']['text'], 'upstream zh locale renders')

    def _run_electron_clients(self, base):
        import subprocess
        web_ui = ROOT / 'web-ui'
        work = self.root / 'live'
        work.mkdir()
        esbuild = web_ui / 'node_modules' / '.bin' / 'esbuild.cmd'
        subprocess.run([str(esbuild), str(web_ui / 'tests' / 'agentero-live-fixture.js'), '--bundle',
                        f'--outfile={work / "fixture.js"}', f'--define:PIX_BACKEND="{base}"',
                        '--platform=browser', '--format=iife', '--jsx=automatic'],
                       cwd=web_ui, check=True, capture_output=True, timeout=60)
        electron = ROOT / 'desktop-electron' / 'node_modules' / 'electron' / 'dist' / 'electron.exe'
        env = {**os.environ, 'PIX_AGENTERO_LIVE': str(work), 'PIX_BACKEND_URL': base, 'PIX_TEST_AGENTERO_UPSTREAM': '1',
               'ELECTRON_ENABLE_LOGGING': '1', 'ELECTRON_DISABLE_GPU': '1'}
        env.pop('ELECTRON_RUN_AS_NODE', None)
        proc = subprocess.run([str(electron), f'--user-data-dir={work / "profile"}', str(web_ui / 'tests' / 'agentero-live-electron.cjs')],
                              env=env, capture_output=True, text=True, encoding='utf8', errors='replace', timeout=150,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        out = work / 'result.json'
        self.assertTrue(out.is_file(), f'rc={proc.returncode}\nSTDOUT:{proc.stdout[-1200:]}\nSTDERR:{proc.stderr[-2500:]}')
        return json.loads(out.read_text(encoding='utf8'))

    @unittest.skipUnless(os.environ.get('PIX_TEST_AGENTERO_UPSTREAM') == '1',
                         'opt-in: built web UI, Electron and the pinned local Agentero bundle')
    def _check_app_survives_uninstall(self, grant: bool) -> None:
        # The optional upstream harness is not part of the community source archive.
        from tests import focus_repro
        if not focus_repro.available():
            self.skipTest('requires built UI, Electron and the pinned Agentero bundle')
        result = focus_repro.run(grant=grant)
        steps = result['steps']
        self.assertNotIn('fatal', result, result)
        for name in ('ready', 'grant', 'clients', 'open-right', 'visit-panels', 'after-visit', 'uninstall', 'after-uninstall', 'switch-and-type'):
            self.assertIsNotNone(steps.get(name), (name, result))
            if isinstance(steps.get(name), dict):
                self.assertNotIn('error', steps[name], (name, result))
        if grant:
            self.assertEqual(steps['grant'].get('status'), 200, steps['grant'])
            self.assertTrue(all(e[2] == 'mounted' for e in steps['clients']['entries']), steps['clients'])
            self.assertIn('PDF', steps['open-right']['tabs'], steps['open-right'])
            names = ['文献', '笔记', 'PDF']
        else:
            # Right after install the host backend is blocked, so its client and the PDF viewer do not mount.
            self.assertEqual(steps['grant'], {'skipped': True})
            self.assertNotIn('PDF', steps['open-right']['tabs'], steps['open-right'])
            names = ['文献', '笔记']
        self.assertEqual([v[0] for v in steps['visit-panels']], names, steps['visit-panels'])
        for name, probe in (('after-visit', steps['after-visit']), ('after-uninstall', steps['after-uninstall'])):
            self.assertGreater(probe['rootChildren'], 0, (name, 'App tree unmounted', probe))
        self.assertEqual(steps['after-visit']['cmCount'], 1, steps['after-visit'])
        # The uninstall came from the market page, so the chat view is simply not rendered yet.
        self.assertNotIn('文献', steps['after-uninstall']['tabs'], steps['after-uninstall'])
        # plugins.row.config: the upstream summary line shows in the list row, and expands into its own form.
        # Without the grant the host client never mounts, so there is nothing to show; the row still says why.
        rc = result['rowConfig']
        if grant:
            self.assertTrue(rc['row'] and rc['row']['summary'], rc)
            self.assertNotIn('渲染异常', rc['row']['summary'], rc)
            self.assertGreaterEqual(rc['expanded']['inputs'], 1, rc)
            self.assertTrue(any('应用' in b for b in rc['expanded']['buttons']), rc)
            self.assertTrue(rc['collapsed'], rc)
        else:
            self.assertEqual(rc['expanded']['inputs'], -1, rc)
        typed = steps['switch-and-type']
        self.assertIn('.cm-content', typed['focused']['active'], typed)
        self.assertTrue(typed['typed']['cmText'].endswith('pq'), typed)
        self.assertEqual(typed['typed']['inert'], 0, typed)
        self.assertEqual(typed['typed']['bodyChildren'], 1, typed)
        deleted = steps['delete-and-type']
        self.assertNotIn('error', deleted, deleted)
        self.assertTrue(deleted['during']['cmText'].endswith('xy'), deleted)
        self.assertEqual(deleted['after']['cmText'], deleted['during']['cmText'], deleted)

    def test_throwing_panel_survives_uninstall_and_chat_switch(self):
        # Regression: right after install Agentero's panels throw "尚未配置 Vault" because the host
        # backend is still blocked. That throw unmounted the whole App, leaving the composer as dead
        # DOM: IME kept typing into it but nothing showed. Holds across a real uninstall + chat switch.
        self._check_app_survives_uninstall(grant=False)

    def test_fully_mounted_agentero_survives_uninstall_and_chat_switch(self):
        # With every capability granted all four upstream clients mount, PDF viewer included.
        self._check_app_survives_uninstall(grant=True)

    @unittest.skipUnless(os.environ.get('PIX_TEST_AGENTERO_UPSTREAM') == '1', 'opt-in: downloads the pinned plugin from npm')
    async def test_session_copy_transcript_plugin_against_gateway(self):
        # Third acceptance target for the Sessions Bridge: an unmodified upstream plugin whose host
        # half reads the transcript through sessionQuery.readSession and whose client half adds a
        # session-header menu. Needs the Gateway to speak DSH's event-log contract with the same
        # selected-chat identity check as `messages`.
        # Pix's own installer, into the isolated runtime directory setUp already points at.
        await asyncio.to_thread(sidecar.install_npm_package, SESSION_COPY_NPM, version=SESSION_COPY_VERSION, registry_override='https://registry.npmjs.org')
        await self.start(SESSION_COPY_NPM)
        await self.grant(grants=['sessionQuery'])
        base = str(self.client.make_url('/')).rstrip('/')
        web_ui = ROOT / 'web-ui'
        work = self.root / 'live'
        work.mkdir()
        esbuild = web_ui / 'node_modules' / '.bin' / 'esbuild.cmd'
        subprocess.run([str(esbuild), str(web_ui / 'tests' / 'session-copy-fixture.js'), '--bundle',
                        f'--outfile={work / "session-copy.js"}', f'--define:PIX_BACKEND="{base}"',
                        '--platform=browser', '--format=iife', '--jsx=automatic'],
                       cwd=web_ui, check=True, capture_output=True, timeout=60)
        sid = dsh_gateway.session_id(str(self.chat))
        page = f'/live?fixture=session-copy.js&session_id={sid}&session_file={self.chat.as_posix()}'
        electron = ROOT / 'desktop-electron' / 'node_modules' / 'electron' / 'dist' / 'electron.exe'
        env = {**os.environ, 'PIX_AGENTERO_LIVE': str(work), 'PIX_BACKEND_URL': base, 'PIX_TEST_AGENTERO_UPSTREAM': '1',
               'PIX_LIVE_PAGE': page, 'PIX_LIVE_ENTRY': 'window.runSessionCopy()',
               'ELECTRON_ENABLE_LOGGING': '1', 'ELECTRON_DISABLE_GPU': '1'}
        env.pop('ELECTRON_RUN_AS_NODE', None)
        # The aiohttp TestServer lives on this loop; run Electron off-loop or it can never answer.
        await asyncio.to_thread(subprocess.run, [str(electron), f'--user-data-dir={work / "profile"}', str(web_ui / 'tests' / 'agentero-live-electron.cjs')],
                                env=env, capture_output=True, text=True, encoding='utf8', errors='replace', timeout=150,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        out = work / 'result.json'
        self.assertTrue(out.is_file(), 'electron produced no result')
        result = json.loads(out.read_text(encoding='utf8'))
        self.assertNotIn('fatal', result, result)
        self.assertEqual(result['errors'], [], result)
        self.assertEqual(result['fetchFailures'], [], result)
        self.assertEqual(result['state']['status'], 'mounted', result)
        self.assertEqual(result['state']['missing'], [], result)
        self.assertIn('/api/session-copy.snapshot', result['routes'], result)
        self.assertIsNotNone(result['slot'], result)
        self.assertTrue(result['buttons'], result)
        # The host route answered through sessionQuery.readSession with the chat's own log.
        self.assertEqual(result['snapshotStatus'], 200, result)
        # The plugin's own route answers with the transcript it built from sessionQuery.readSession.
        snapshot = json.loads(result['snapshot'])
        self.assertTrue(snapshot['ok'], snapshot)
        self.assertEqual(snapshot['source'], 'log', snapshot)
        self.assertEqual(snapshot['cwd'], 'C:\\probe', snapshot)
        self.assertEqual((snapshot['stats']['humanMessages'], snapshot['stats']['assistantMessages']), (1, 1), snapshot)
        markdown = snapshot['markdown']
        # DSH consumers read user text from data.content and assistant text from data.message.content;
        # both ended up in the transcript, the thinking block did not.
        self.assertIn('abc', markdown, markdown)
        self.assertIn('ok', markdown, markdown)
        self.assertNotIn('image omitted', markdown, markdown)
        self.assertNotIn('private', markdown, markdown)
        # The raw event log the host route consumed follows DSH's contract (checked at the Gateway too).
        log = dsh_gateway.session_log(str(self.chat), 'Probe')
        types = [e['type'] for e in log['events']]
        self.assertEqual(types, ['session/title', 'turn/start', 'user/message', 'assistant/message', 'turn/end'], types)
        user = log['events'][2]
        self.assertEqual(user['data']['content'][0]['text'], 'abc', user)
        self.assertEqual(user['data']['source']['kind'], 'user', user)
        self.assertEqual(log['events'][3]['data']['message']['content'][0]['text'], 'ok', log['events'][3])
        self.assertEqual(log['session']['cwd'], 'C:\\probe', log)
        self.assertFalse(log['truncated'], log)
        # A caller-supplied id for another chat is refused: the host route gets no transcript at all.
        self.assertNotEqual(result['wrongSessionStatus'], 200, result)
        self.assertEqual(result['remaining'], 0, result)

    @unittest.skipUnless(os.environ.get('PIX_TEST_AGENTERO_UPSTREAM') == '1', 'opt-in pinned local source')
    async def test_original_agentero_backend(self):
        names = ['agentero-dsh' + suffix for suffix in ('', '-host', '-library', '-notes', '-pdf')]
        for name in names:
            meta = json.loads((self.local_modules / name / 'package.json').read_text(encoding='utf8'))
            self.assertEqual((meta['name'], meta['version']), (name, '0.2.0'))
        host = self.local_modules / 'agentero-dsh-host/lib/index.js'
        self.assertEqual(hashlib.sha256(host.read_bytes()).hexdigest(),
                         '93fcbfff33ea3d394776b8e1b2d607f7ecc5e322309baa9f2f458ef6501fae1c')
        for name in names + ['tar','fflate','minipass','minizlib','chownr','yallist','@isaacs/fs-minipass','@embedpdf/pdfium']:
            await asyncio.to_thread(shutil.copytree, self.local_modules / name, self.mods / name)
        item = await self.start(names[0])
        missing = item['bundle_entries'][0]['missing_capabilities']
        self.assertEqual(set(missing), {'service:agents','service:tools'}, item['failures'])
        row = await self.grant(grants=['agents','tools'])
        self.assertEqual(row['runtime_status'], 'running', row['failures'])
        self.assertEqual(len(row['gateway']['tools']), 5)
        await self.verify_pi_registration(row['gateway']['tools'])
        self.assertEqual([part['runtime_status'] for part in row['bundle_entries']], ['running'] * 4)
        url = '/agentero/api/vault'
        vault = self.root / 'vault'
        for name in ('.agentero', 'papers', 'notes'):
            (vault / name).mkdir(parents=True)
        (vault / 'notes/demo.md').write_text('hello gateway', encoding='utf8')
        info = await (await self.client.get(url)).json()
        headers = {'Origin': str(self.client.make_url('/')).rstrip('/'), 'x-agentero-vault': info['scope']}
        res = await self.client.put(url, json={'path': str(vault)}, headers=headers)
        self.assertEqual(res.status, 200, await res.text())
        self.assertEqual(Path((await (await self.client.get(url)).json())['path']), vault)
        await sidecar.toggle_and_reload(self.mgr, names[0], False)
        self.assertFalse(self.mgr.match_route(url))
        await sidecar.toggle_and_reload(self.mgr, names[0], True)
        info = await (await self.client.get(url)).json()
        self.assertEqual(Path(info['path']), vault)
        text = await self.call_extension('_agentero_read_note', {'path':'notes/demo.md'})
        self.assertEqual(json.loads(text)['text'], 'hello gateway')
        headers['x-agentero-vault'] = info['scope']
        sid = hashlib.sha256(str(self.chat).encode()).hexdigest()
        res = await self.client.post('/agentero/api/context', headers=headers, json={'text':'citation', 'sessionId':sid})
        self.assertEqual(res.status, 200, await res.text())
        for _ in range(30):
            if self.hub.send_current.await_count:
                break
            await asyncio.sleep(.05)
        self.assertEqual(self.hub.send_current.await_args.args[1]['text'], 'citation')
