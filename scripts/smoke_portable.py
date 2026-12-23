"""Bounded Windows desktop smoke; --source uses an isolated development Electron profile."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import aiohttp

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'/'core'))
from version import ELECTRON_EXE_NAME, __version__

FIXTURE=r'''import hashlib,json,os,sys,time,uuid
from pathlib import Path

root=Path(__file__).parent
file=root/'agent'/'sessions'/'fixture'/'turns.jsonl'
work=root/'Documents'/'Codex'
demo=work/'demo.txt'
def text(value): return {'type':'text','text':value}
def emit(event, **fields): print(json.dumps({'type':event, **fields}),flush=True)
def record(message):
 # Pi echoes the same timestamp on RPC and disk; history reconciliation relies on it.
 message['timestamp']=int(time.time()*1000)
 with file.open('a',encoding='utf8') as f:
  f.write(json.dumps({'type':'message','message':message})+'\n')
def end(content, reason):
 message={'role':'assistant','content':content,'stopReason':reason}
 record(message)
 emit('message_end',message=message)
def save_change():
 store=Path(os.environ.get('PIX_TURN_CHANGES_DIR') or str(root/'.pi'/'pix'/'turn_changes'))
 (store/'blobs').mkdir(parents=True,exist_ok=True)
 (store/'rounds').mkdir(parents=True,exist_ok=True)
 work.mkdir(parents=True,exist_ok=True)
 old=b'before line\n'; new=b'after line\n'
 demo.write_bytes(new)
 b_old=hashlib.sha256(old).hexdigest(); b_new=hashlib.sha256(new).hexdigest()
 (store/'blobs'/b_old).write_bytes(old); (store/'blobs'/b_new).write_bytes(new)
 cid=str(uuid.uuid4())
 (store/'rounds'/f'{cid}.json').write_text(json.dumps({
  'version':1,'id':cid,'files':[{'path':str(demo),'before':{'blob':b_old,'kind':'file','mode':0o644},'after':{'blob':b_new,'kind':'file','mode':0o644}}],
  'errors':[],'coverage':{'complete':True}}),encoding='utf8')
 with file.open('a',encoding='utf8') as f:
  f.write(json.dumps({'type':'custom','customType':'pix-turn-changes','data':{'changeId':cid}})+'\n')
 emit('entry_appended',entry={'type':'custom','customType':'pix-turn-changes','data':{'changeId':cid}})

catalog=[{'provider':'fixture','id':mid,'api':'openai-responses'} for mid in ('gpt-5-fixture','gpt-6-backup')]
selected=catalog[0]
level='medium'
for line in sys.stdin:
 cmd=json.loads(line); typ=cmd['type']
 info={}
 if typ=='get_state':
  info={'model':selected,'thinkingLevel':level}
  if file.is_file(): info['sessionFile']=str(file)
 if typ=='get_available_models': info={'models':catalog}
 if typ=='set_model':
  selected=next(row for row in catalog if row['id']==cmd['modelId'])
  info=selected
 if typ=='set_thinking_level': level=cmd['level']
 if typ=='get_available_thinking_levels': info={'levels':['off','medium','high']}
 if typ=='get_session_stats': info={'contextUsage':{'tokens':120000,'contextWindow':200000},'tokens':{'total':120000},'cost':0.01}
 emit('response',id=cmd['id'],command=typ,success=True,data=info)
 if typ=='prompt':
  if not file.is_file():
   file.parent.mkdir(parents=True, exist_ok=True)
   file.write_text(json.dumps({'type':'session','version':3,'id':'turn-fixture','cwd':str(root/'Documents'/'Codex')})+'\n',encoding='utf8')
  emit('agent_start')
  user={'role':'user','content':[text(cmd['message'])]}
  record(user)
  emit('message_end',message=user)
  thought='fixture-reasoning\n\nfixture-thought-detail'
  emit('message_update',assistantMessageEvent={'type':'thinking_delta','contentIndex':0,'delta':thought})
  end([{'type':'thinking','thinking':thought},text('fixture-intermediate'),
       {'type':'toolCall','id':'1','name':'bash','arguments':{'command':'echo fixture'}}], 'toolUse')
  emit('tool_execution_start',toolName='bash',toolCallId='1')
  emit('tool_execution_update',toolCallId='1',partialResult={'content':[text('fixture-progress')]})
  time.sleep(2)
  result={'content':[text('fixture-result')]}
  record({'role':'toolResult','toolCallId':'1',**result})
  emit('tool_execution_end',toolCallId='1',result=result)
  end([text('## fixture-final\n\nUse `pix` and $x^2$.\n\n| Name | Value |\n| --- | --- |\n| Pix | 2 |\n\n$$\n\\frac{1}{2}\n$$\n\n```diff\n--- a/test\n+++ b/test\n-old\n+new\n```')], 'stop')
  emit('agent_end')
  if cmd['message']=='fixture task': save_change()
  time.sleep(.6)
  emit('agent_settled')
'''

async def main(root, source=False, startup_only=False):
    fixture=root/'rpc.py'; fixture.write_text(FIXTURE)
    agent=root/'agent'; agent.mkdir()
    pix_dir=root/'.pi'/'pix'; pix_dir.mkdir(parents=True, exist_ok=True)
    config = {'phone_tunnel_autostart': False}
    if startup_only:
        workspace = root / 'blueprint-smoke'
        workspace.mkdir()
        config['projects'] = [{'name': 'Blueprint smoke', 'path': str(workspace)}]
    (pix_dir/'config.json').write_text(json.dumps(config), encoding='utf8')
    (agent/'settings.json').write_text(json.dumps({
        'defaultProvider': 'fixture', 'defaultModel': 'unavailable-primary',
        'pixComposerSecondaryModel': {'provider': 'fixture', 'id': 'gpt-6-backup'},
    }),encoding='utf8')
    env=dict(os.environ,HOME=str(root),USERPROFILE=str(root),PI_CODING_AGENT_DIR=str(root/'agent'),
             PIX_PI_COMMAND=f'"{Path(sys.executable).as_posix()}" -u "{fixture.as_posix()}"')
    env.update(PIX_DSH_RUNTIME_DIR=str(pix_dir/'dsh-runtime'), PIX_DSH_HOME=str(pix_dir/'dsh-home'))
    env.pop('ELECTRON_RUN_AS_NODE', None)
    with socket.socket() as sock: sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    if source:
        desktop = ROOT / 'desktop-electron'
        launch = [str(desktop / 'node_modules' / 'electron' / 'dist' / 'electron.exe'), str(desktop)]
    else:
        exe = ROOT / ELECTRON_EXE_NAME
        if not exe.is_file():
            raise FileNotFoundError(f'{exe} (run build_web.bat electron first)')
        launch = [str(exe)]
    proc=subprocess.Popen([*launch,f'--remote-debugging-port={port}',f'--user-data-dir={root}/profile'],env=env)
    try:
        async with aiohttp.ClientSession() as s:
            for _ in range(180):
                try:
                    pages=await (await s.get(f'http://127.0.0.1:{port}/json/list')).json()
                    page=next(p for p in pages if p['url'].startswith('http://127.0.0.1:'));break
                except (aiohttp.ClientError,StopIteration): await asyncio.sleep(.25)
            else: raise RuntimeError('No portable renderer. Exit previous Electron instances first.')
            api=page['url'].rstrip('/')
            for path,key in [('/api/superagent','workers'),('/api/native-market','items'),('/api/dsh-market','items'),
                             ('/api/language','dictionary'),('/api/extensions','adapters'),('/api/settings/engine','transport'),
                             ('/api/native-market/bridges','tunnel'),('/api/settings/models','disabled_models'),
                             ('/api/settings/advanced','codemode'),('/api/settings/composer-models','modalities'),
                             ('/api/neural-flow/settings','available'),('/api/drafts','drafts'),
                             ('/api/workspace/shelf','folders')]:
                async with s.get(api+path) as r:
                    assert r.status==200 and key in await r.json(),path
            async with s.get(api+'/api/bootstrap') as r:
                assert r.status==200 and (await r.json())['version']==__version__
            async with s.ws_connect(page['webSocketDebuggerUrl']) as ws:
                async def js(expr):
                    await ws.send_json({'id':1,'method':'Runtime.evaluate','params':{'expression':expr,'returnByValue':True}})
                    while True:
                        r=await ws.receive_json(timeout=5)
                        if r.get('id')==1:
                            if 'exceptionDetails' in r['result']:
                                raise AssertionError(r['result']['exceptionDetails'])
                            return r['result']['result'].get('value')
                async def until(expr):
                    for _ in range(100):
                        if await js(expr):return
                        await asyncio.sleep(.1)
                    raise AssertionError(expr)
                await until("document.querySelector('.composer-textarea') && !document.querySelector('.topbar .dsw-tag') && !document.querySelector('.topbar .topbar-sub')")
                await until(f"document.querySelector('.brand-row small')?.textContent === {json.dumps('V'+__version__)}")
                async def click_text(selector, label):
                    node = f"Array.from(document.querySelectorAll({json.dumps(selector)})).find(n => n.textContent.trim() === {json.dumps(label)})"
                    await until(f'!!({node})')
                    await js(f'({node}).click()')

                async def close_dialog():
                    await js("document.querySelector('dialog[open] > header > button').click()")
                    await until("!document.querySelector('dialog[open]')")

                if startup_only:
                    # Exercise the bundled route, runtime and UI without invoking a model.
                    payload = {'project': str(workspace)}
                    async with s.post(api+'/api/blueprint/templates/render', json={
                            **payload, 'id': 'dsh-review', 'values': {'插件': 'FixturePlugin'}}) as r:
                        assert r.status == 200, await r.text()
                        plan = (await r.json())['plan']
                        assert plan['workspace'] == str(workspace) and 'FixturePlugin' in plan['goal']
                    async with s.post(api+'/api/blueprint/schedule/list', json=payload) as r:
                        assert r.status == 200 and (await r.json())['schedules'] == []
                    await click_text('.sidebar-actions button', '任务中心')
                    await click_text('.pix-task-views button', '模板')
                    await until("document.querySelectorAll('.pix-templates .pix-draft-row').length === 2")
                    print('Blueprint templates, parameters and empty schedule OK')
                    await click_text('.sidebar-actions button', '插件市场')
                    await until("!!document.querySelector('.pix-market-search input')")
                    await until("!!document.querySelector('.pix-market-card[data-compatibility=limited_adapter]')")
                    print(f'Desktop V{__version__}: bundled Web Host, bootstrap, composer and market OK')
                    return
                # Keep focus-dependent controls testable when the desktop is in the background.
                await ws.send_json({'id':2,'method':'Emulation.setFocusEmulationEnabled','params':{'enabled':True}})
                await until("document.querySelector('.pix-model-trigger')?.textContent.includes('gpt-6-backup')")
                assert await js("!document.querySelector('.status-strip').textContent.includes('gpt-6-backup')")
                assert await js("!Array.from(document.querySelectorAll('.sidebar-actions button')).some(n => ['设置','高级'].includes(n.textContent.trim()))")
                await until('document.querySelector(\'.proj-header[data-folder-state=open] svg\') && !!document.querySelector(\'.ctx-ring[data-ctx-pct="60"]\')')
                open_svg = await js("document.querySelector('.proj-header .proj-folder-icon').innerHTML")
                await js("document.querySelector('.proj-header').click()")
                await until("!!document.querySelector('.proj-header[data-folder-state=closed]')")
                closed_svg = await js("document.querySelector('.proj-header .proj-folder-icon').innerHTML")
                assert open_svg != closed_svg, 'Project open and closed icons must differ'
                await js("document.querySelector('.proj-header').click()")
                await until("!!document.querySelector('.proj-header[data-folder-state=open]')")
                await js("document.querySelector('.ctx-ring').click()")
                await until("document.querySelector('.ctx-hover-card')?.textContent.includes('60%') && document.querySelector('.ctx-hover-card')?.textContent.includes('120k / 200k')")
                await js("document.querySelector('.ctx-ring').click()")
                await until("!document.querySelector('.ctx-hover-card')")
                await until("!!document.querySelector('.status-strip .status-phone[data-phone-state=lan]') && !!document.querySelector('.status-strip .status-phone-manage')")
                await js("document.querySelector('.status-strip .status-phone-manage').click()")
                await until("document.querySelector('dialog[open] .dsw-phone-urls')?.value.includes('/?token=') && document.querySelector('dialog[open]')?.textContent.includes('复制局域网地址') && document.querySelector('dialog[open]')?.textContent.includes('启动时自动开公网隧道') && document.querySelector('dialog[open]')?.textContent.includes('cpolar') && !document.querySelector('dialog[open]')?.textContent.includes('Cloudflare')")
                await close_dialog()
                await until("navigator.windowControlsOverlay?.visible && !!document.querySelector('.desktop-menubar')")
                await click_text('.desktop-menubar > button', '高级')
                await until("document.querySelector('dialog[open]')?.textContent.includes('过滤敏感凭据')")
                assert await js("!document.querySelector('dialog[open] .desktop-shortcuts')")
                await click_text('.advanced-tabs button', '执行资源与并发')
                await until("Array.from(document.querySelectorAll('dialog[open] label')).some(e => e.textContent.includes('账户并发上限'))")
                await close_dialog()
                dark = await js("getComputedStyle(document.querySelector('.desktop-titlebar')).backgroundColor")
                await click_text('.desktop-menubar > button', '设置')
                await click_text('.desktop-shortcuts button', '切换深 / 浅主题')
                await until("document.documentElement.dataset.theme==='light'")
                assert await js("getComputedStyle(document.querySelector('.desktop-titlebar')).backgroundColor") != dark
                await click_text('.desktop-menubar > button', '设置')
                await click_text('.desktop-shortcuts button', '切换深 / 浅主题')
                await until("document.documentElement.dataset.theme==='dark'")
                await js("document.querySelector('.pix-model-trigger').click()")
                await until("!!document.querySelector('.pix-model-search input:focus') && !!document.querySelector('.pix-model-popup [role=switch]')")
                await click_text('.pix-model-tool', 'GPT Boost')
                await until("!!document.querySelector('.pix-model-popup [role=switch][aria-checked=true]')")
                await js("document.querySelector('.pix-model-tools details summary').click()")
                await js("document.querySelector('.pix-model-levels input[value=high]').click()")
                await until("document.querySelector('.pix-model-trigger').textContent.includes('high')")
                await until("document.querySelector('.pix-model-tools').textContent.includes('多模态默认模型')")
                await js("document.querySelector('.pix-model-group .pix-model-star').click()")
                await click_text('.pix-model-star-actions button', '主默认')
                await until("document.querySelector('.pix-model-group .pix-model-star').getAttribute('aria-label').includes('主默认')")
                async with s.get(api+'/api/settings/composer-models') as r:
                    prefs=await r.json()
                    assert prefs['primary']['id']=='gpt-5-fixture' and prefs['secondary']['id']=='gpt-6-backup'
                await js("document.querySelector('.pix-model-trigger').click()")
                assert await js("!!document.querySelector('.composer-card [data-pix-screenshot-trigger]:not(:disabled)')")
                await until("""(() => {
                    const cards = document.querySelector('.composer-bar button[title^="快捷指令卡片"] svg');
                    const skills = document.querySelector('.composer-bar .skills-mode-btn svg');
                    return !!cards && !!skills && cards.innerHTML !== skills.innerHTML;
                })()""")
                await js("(()=>{const dt=new DataTransfer();dt.items.add(new File(['hello drop'],'dropped-note.txt',{type:'text/plain'}));document.querySelector('.center-pane').dispatchEvent(new DragEvent('drop',{bubbles:true,cancelable:true,dataTransfer:dt}))})()")
                await until("document.querySelector('.pix-attach-bar')?.textContent.includes('dropped-note.txt')")
                await js("document.querySelector('.pix-attach-bar .pix-attach-chip-remove').click()")
                await until("!document.querySelector('.pix-attach-bar')")
                await until("document.querySelectorAll('.repo-shelf-btn').length >= 2 && !document.querySelector('.repo-shelf-btn:disabled')")
                await js("document.querySelector('[data-shelf-btn=\\'local\\']').click()")
                await until("!!document.querySelector('.repo-shelf-popover')")
                await js("document.querySelector('[data-shelf-btn=\\'local\\']').click()")
                await until("!document.querySelector('.repo-shelf-popover')")
                # CodeMirror renders the editable document inside the composer host.
                editor = "document.querySelector('.composer-textarea .cm-content[contenteditable=true]')"
                draft = f"{editor}?.querySelector('.cm-placeholder') ? '' : {editor}?.textContent"
                draft = f"({draft})"

                async def set_draft(text):
                    await until(f"!!{editor}")
                    await js(f"""(() => {{
                        const input = {editor};
                        input.focus();
                        const key = (key, keyCode, ctrlKey = false) => input.dispatchEvent(
                            new KeyboardEvent('keydown', {{key, keyCode, ctrlKey, bubbles:true, cancelable:true}}));
                        key('a', 65, true);
                        if ({json.dumps(text)}) document.execCommand('insertText', false, {json.dumps(text)});
                        else key('Backspace', 8);
                    }})()""")
                    await until(f"{draft} === {json.dumps(text)}")

                await set_draft('persisted draft A')
                await js("window.__pixReloadPending = 1; setTimeout(() => location.reload(), 30); true")
                await until(f"!window.__pixReloadPending && {draft} === 'persisted draft A'")
                await set_draft('')
                await click_text('.sidebar-actions button', '登录密钥')
                await until("!!document.querySelector('dialog[open] input[type=password]')")
                assert await js("!document.querySelector('dialog[open] .engine-preferences')")
                await close_dialog()
                await click_text('.desktop-menubar > button', '设置')
                await click_text('.desktop-shortcuts button', '引擎偏好')
                await until("document.querySelectorAll('.engine-card select:not(:disabled)').length === 2")
                async def engine_select(index, value):
                    await js(f"(() => {{const e=document.querySelectorAll('.engine-card select')[{index}]; e.value={json.dumps(value)}; e.dispatchEvent(new Event('change', {{bubbles:true}}))}})()")
                    await until(f"document.querySelectorAll('.engine-card select')[{index}]?.value === {json.dumps(value)} && !document.querySelectorAll('.engine-card select')[{index}].disabled")

                await engine_select(0, 'ask')
                await engine_select(1, 'sse')
                async with s.get(api+'/api/bootstrap') as r:
                    assert (await r.json())['skills_mode'] == 'ask'
                async with s.get(api+'/api/settings/engine') as r:
                    assert (await r.json())['transport'] == 'sse'
                await click_text('.engine-tabs button', 'MCP 工具')
                await until("document.querySelector('.engine-preferences').textContent.includes('pix-artifacts')")
                await close_dialog()
                await click_text('.desktop-menubar > button', '设置')
                await click_text('.desktop-shortcuts button', '手机监控端')
                await until("document.querySelector('dialog[open]')?.textContent.includes('cpolar')")
                await close_dialog()
                await click_text('.desktop-menubar > button', '设置')
                await click_text('.desktop-shortcuts button', '飞书远程桥')
                await until("!!document.querySelector('dialog[open] input[type=password]')")
                await close_dialog()
                await click_text('.sidebar-actions button', '插件市场')
                await until("!!document.querySelector('.pix-market-search input')")
                await until("Array.from(document.querySelectorAll('.pix-market-card code')).some(n => n.textContent.includes('dsh-token-meter'))")
                await click_text('.pix-market-studio-actions button', 'AI 工作室')
                await until("!!document.querySelector('.pix-market-studio textarea')")
                assert await js("document.querySelectorAll('.pix-market-card .dsh-deepseek-icon').length >= 1")
                await js("document.querySelector('.pix-market-topbar .dsw-icon-btn').click()")
                await click_text('.sidebar-actions button', '任务中心')
                await until("!!document.querySelector('.sa2-root .sa2-content')")
                await until("Array.from(document.querySelectorAll('.sa2-head button')).some(n => n.textContent.trim() === '新建任务')")
                await click_text('.sa2-head button', '设置')
                await until("Array.from(document.querySelectorAll('dialog[open] .sa2-role-row')).some(row => row.querySelector('span')?.textContent === 'Router' && row.querySelector('select'))")
                await close_dialog()
                await js("document.querySelector('.sa2-head button[aria-label=返回]').click()")
                await until("!!document.querySelector('.composer-textarea')")
                await set_draft('fixture task')
                await until("document.querySelector('.composer-send-btn[title=\"发送消息 (Enter)\"]:not(:disabled)')!==null")
                await js("document.querySelector('.composer-send-btn').click()")
                await until("!!document.querySelector('.work-summary[aria-expanded=true] .run-ring')"
                            " && document.querySelector('.work-trace')?.textContent.includes('fixture-progress')"
                            " && document.querySelector('.work-trace')?.textContent.includes('fixture-reasoning')"
                            " && document.querySelector('.status-strip')?.textContent.includes('运行中')"
                            " && !document.querySelector('.status-strip .run-ring')"
                            " && !document.querySelector('.status-strip')?.textContent.includes('bash')")
                assert await js("!document.querySelector('.msg-prose')")
                # Pix `_update_send_btn_state`: right after sending the composer is empty, so the
                # accent button IS Stop (icon only, no text) and there is no separate red Stop yet.
                assert await js("document.querySelector('.composer-send-btn')?.textContent.trim() === '' && !!document.querySelector('.composer-send-btn svg')")
                assert await js("document.querySelector('.composer-send-btn')?.getAttribute('title')?.includes('停止当前正在运行的生成') && !document.querySelector('.task-stop-button')")
                # Typing a mid-task follow-up brings back the accent Send (steer) + a separate red Stop.
                await set_draft('mid-task follow-up')
                await until("document.querySelector('.composer-send-btn')?.getAttribute('title')?.includes('发送中途追问') && !!document.querySelector('.task-stop-button')")
                assert await js("getComputedStyle(document.querySelector('.task-stop-button')).backgroundColor === 'rgb(217, 72, 72)' && document.querySelector('.task-stop-button').textContent.trim() === ''")
                await set_draft('')
                await until("!document.querySelector('.task-stop-button')")
                await set_draft('second task')
                await until("!!document.querySelector('button[title^=排期]:not(:disabled)')")
                await js("document.querySelector('button[title^=排期]').click()")
                await until("document.querySelector('.queue-chip')?.textContent.includes('second task')")
                await until("document.querySelector('.chat-turn .msg-prose h2')?.textContent === 'fixture-final'"
                            " && !!document.querySelector('.chat-turn .work-summary[aria-expanded=true]')")
                await until("document.querySelectorAll('.msg-prose').length===2 && !document.querySelector('.work-quip')")
                # The queued `second task` auto-dispatches when the first turn settles (Pix `_fire_scheduled`);
                # wait for THAT turn to finish too before touching the changes card, otherwise the card is
                # correctly locked ("该文件夹中有任务正在运行") while the second task is still running.
                await until("document.querySelectorAll('.msg-prose').length===2 && document.querySelectorAll('.chat-turn').length===2 && !document.querySelector('.work-quip') && !document.querySelector('.queue-chip')")
                await until("document.querySelector('.status-strip')?.textContent.includes('空闲')")
                await until("!!document.querySelector('.tcc-card') && document.querySelector('.tcc-card').textContent.includes('demo.txt')")
                await until("Array.from(document.querySelectorAll('.tcc-card button')).some(n => n.textContent.trim() === '撤销更改' && !n.disabled)")
                await click_text('.tcc-card button', '查看变更')
                await until("document.querySelector('dialog[open]')?.textContent.includes('+after line') && document.querySelector('dialog[open]')?.textContent.includes('-before line')")
                await close_dialog()
                await click_text('.tcc-card button', '撤销更改')
                await until("document.querySelector('.tcc-card')?.textContent.includes('已撤销')")
                await until("!!document.querySelector('.session-row .session-time')?.textContent.trim()")
                assert (root/'Documents'/'Codex'/'demo.txt').read_text(encoding='utf8') == 'before line\n'
                assert await js("!document.querySelector('.work-trace') && document.querySelectorAll('.reply-copy').length === 2")
                assert await js("document.querySelectorAll('.msg-prose math').length === 4"
                                " && document.querySelectorAll('.msg-prose table').length === 2"
                                " && document.querySelectorAll('.msg-prose .pix-diff-add').length === 2")
                await js("document.querySelector('.work-summary').click()")
                await until("document.querySelectorAll('.work-trace .step-toggle').length === 3")
                assert await js("!document.querySelector('.work-trace .step-body')")
                await js("document.querySelector('.work-trace .step-toggle').click()")
                await until("document.querySelector('.work-trace .step-body')?.textContent.includes('fixture-thought-detail')")
                await js("document.querySelectorAll('.work-trace .step-toggle')[1].click()")
                await until("Array.from(document.querySelectorAll('.work-trace .step-body')).some(n => n.textContent.includes('fixture-intermediate'))")
                await js("document.querySelectorAll('.work-trace .step-toggle')[2].click()")
                await until("Array.from(document.querySelectorAll('.work-trace .step-body')).some(n => n.textContent.includes('fixture-result'))")
                await js("document.querySelector('.work-summary').click()")
                await until("!document.querySelector('.work-trace')")
                await until("document.querySelectorAll('.turn-rail-tick').length === 2")
                await js("document.querySelector('.turn-rail-tick').click()")
                await until("document.querySelector('.turn-rail-tick')?.getAttribute('aria-current') === 'location'")
                await js("document.querySelector('.turn-rail-tick').dispatchEvent(new PointerEvent('pointerover', {bubbles:true,pointerType:'mouse'}))")
                await until("document.querySelector('.turn-rail-preview strong')?.textContent.includes('fixture task') && document.querySelector('.turn-rail-preview span')?.textContent.includes('fixture-final')")
                async with s.post(api+'/api/language',json={'lang':'en'}) as r:
                    assert (await r.json())['lang']=='en'
                await js("setTimeout(() => location.reload(), 25) && true")
                await until("document.documentElement.lang === 'en' && document.querySelectorAll('.msg-prose').length === 2")
                assert await js("Array.from(document.querySelectorAll('.desktop-menubar button')).some(n=>n.textContent==='Settings')")
                assert await js("!document.querySelector('.work-trace') && document.querySelector('.work-summary')?.textContent.includes('Worked')")
                await js("document.querySelector('.work-summary').click()")
                await until("Array.from(document.querySelectorAll('.work-trace .step-toggle')).some(n => n.textContent.includes('Progress note'))")
                await js("document.querySelectorAll('.work-trace .step-toggle')[2].click()")
                await until("document.querySelector('.work-trace .step-body')?.textContent.includes('fixture-result')")
            print('Desktop: AI adapt market, clean sidebar, status-strip phone pill, turn changes view/revert, and chat regression OK')
    finally:
        if proc.poll() is None:subprocess.run(['taskkill','/pid',str(proc.pid),'/T','/F'],capture_output=True,timeout=15)

if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', action='store_true')
    parser.add_argument('--startup-only', action='store_true', help='Check host, renderer and DSH market, then exit')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        asyncio.run(main(Path(folder), source=args.source, startup_only=args.startup_only))
