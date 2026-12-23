// No installed plugin, Cordis runtime, external network, credentials or model requests.
const assert = require('node:assert/strict')
const { app, BrowserWindow, protocol } = require('electron')
const path = require('node:path')
const mockHost = require('./context-hint-mock.cjs')
const profile = process.env.PIX_PET_PROFILE
if (!profile) throw Error('Use pet-commands.test.mjs')
for (const key of ['userData', 'sessionData']) app.setPath(key, profile)
app.commandLine.appendSwitch('disable-background-networking')
const scheme = 'pix-pet-fixture'
protocol.registerSchemesAsPrivileged([{ scheme, privileges: { standard: true, secure: true } }])
const initial = { project: '__projectless__', sessionFile: 'C:/fixture/chat.jsonl' }
function fakeApi() {
  const local = window.fetch
  window.events = []
  window.reports = []
  window.enabled = true
  window.allowed = false
  window.fetch = async (url, init) => {
    if (url === '/api/dsh-runtime/status') return Response.json({
      plugins: enabled ? [{ id: 'dsh-pet', npm_name: 'dsh-pet', version: 'test', enabled, has_client: true,
        client_url: '/fixture.js', runtime_status: 'running', gateway: { grants: allowed ? ['agents','agents.run'] : [] } }] : [],
      commands: ['pet', 'chat', 'balance', 'quit'].map(name => ({ name, pluginId: 'dsh-pet', description: name })),
    })
    if (url === '/api/dsh-runtime/client-state') reports.push(JSON.parse(init.body))
    else if (url === '/api/dsh-runtime/command') events.push(JSON.parse(init.body))
    else return local(url, init)
    return Response.json({ ok: true, result: { kind: 'success', text: 'ok' } })
  }
}
// Synthetic contract exercise: a dynamically decorated candidate and two selectable IDs.
function mockClient() {
  window.__ModuleLoader__.load({ id: 'dsh-pet', factory: () => ({
    inject: ['remote.commands', 'commandUi', 'slots', 'connection', 'locale'],
    apply(ctx) {
      const menu = ctx.get('commandUi')
      const original = menu.candidates
      menu.candidates = async (...args) => (await original(...args)).map(row => ({ ...row, label: `Fixture ${row.name}` }))
      ctx.effect(() => menu.decorate({ name: 'pet', available: () => true, ui: {
        kind: 'popupSelect', options: async () => ['a', 'b'].map(id => ({ id, label: 'Fish ' + id, detail: id })),
        onSelect: (item, info) => ctx.remote.commands.execute(info.sessionId, '/pet ' + item.id),
      }}))
      ctx.effect(() => ctx.shortcuts.register({ id: 'pet-chat.float', resolve: () => ({ status: 'handled', run() {} }) }))
      window.keycap = ctx.shortcuts.catalog.getSnapshot()[0].keys.join('')
      return () => { window.unloaded = true }
    },
  }) })
}
app.whenReady().then(async () => {
  const root = path.resolve(__dirname, '..')
  const { outputFiles } = require('esbuild').buildSync({ absWorkingDir: root, entryPoints: ['src/main.tsx'],
    bundle: true, jsx: 'automatic', format: 'esm', outdir: profile, write: false })
  protocol.handle(scheme, request => {
    const route = new URL(request.url).pathname
    const opts = { initial, other: { project: 'X', sessionFile: 'Y' }, startedAt: Date.now() }
    if (route === '/') return new Response(`<!doctype html><meta charset="utf-8"><div id="root"></div>
      <link rel="stylesheet" href="/main.css"><script>(${mockHost})(${JSON.stringify(opts)});(${fakeApi})();</script>
      <script type="module" src="/main.js"></script>`, { headers: { 'Content-Type': 'text/html; charset=utf-8' } })
    const body = route === '/fixture.js' ? `(${mockClient})();` : outputFiles.find(f => '/' + path.basename(f.path) === route)?.contents
    return new Response(body || '', { headers: { 'Content-Type': route.endsWith('.css') ? 'text/css' : 'text/javascript' } })
  })
  const win = new BrowserWindow({ show: false, webPreferences: { sandbox: true, backgroundThrottling: false } })
  const js = code => win.webContents.executeJavaScript(code)
  const until = async code => {
    for (let i = 0; i < 100; i++) {
      if (await js(code)) return
      await new Promise(resolve => setTimeout(resolve, 30))
    }
    throw Error(`${code}: ${await js('JSON.stringify([reports, events, document.body.innerText.slice(-400)])')}`)
  }
  await win.loadURL(`${scheme}://renderer/`)
  await until('reports.length && document.querySelector(".cm-content") !== null')
  assert.deepEqual(await js('reports.map(r => [r.status,r.missing_capabilities])'), [['mounted', []]])
  assert.equal(await js('keycap'), 'Ctrl+Shift+J')
  await js(`taskFixture.receive({type:'connected',ok:true,view:0,...${JSON.stringify(initial)}}); true`)
  const editor = `document.querySelector('.cm-content')`
  async function type(text) {
    await js(`${editor}.focus();document.execCommand('selectAll');true`)
    await win.webContents.insertText(text)
    await until(`${editor}.textContent === ${JSON.stringify(text)}`)
  }
  const enter = () => js(`${editor}.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true,cancelable:true}))`)
  await type('/pet')
  await until(`document.querySelector('.slash-popup')?.textContent.includes('Fixture pet')`)
  await enter()
  await until(`document.querySelectorAll('dialog[open] .pix-pet-options button').length === 2`)
  await js(`document.querySelectorAll('.pix-pet-options button')[1].click()`)
  await until(`events.length === 1 && !document.querySelector('.pix-pet-options')`)
  await type('/chat hello')
  await enter()
  await until(`document.body.innerText.includes('agents.run')`)
  assert.equal(await js(`${editor}.textContent`), '/chat hello')
  assert.equal(await js('events.length'), 1)
  await js('window.allowed = true; document.dispatchEvent(new Event("visibilitychange"));true')
  await until(`window.allowed`)
  await type('/chat one  two')
  await enter()
  await until('events.length === 2')
  await type('/balance')
  await until(`document.querySelector('.slash-popup')?.textContent.includes('Fixture balance')`)
  await enter()
  await until('events.length === 3')
  await type('/pet blue fish')
  await enter()
  await until('events.length === 4')
  assert.deepEqual(await js('events.map(e => [e.name,e.rawInput])'),
    [['pet', 'b'], ['chat', 'one  two'], ['balance', ''], ['pet', 'blue fish']])
  assert.ok(await js(`events.every(e => e.pluginId === 'dsh-pet' && /^[a-f0-9]{64}$/.test(e.sessionId))`))
  assert.ok(await js(`!taskFixture.sent.some(p => p.type === 'prompt' || p.type === 'enqueue')`))
  await type('/pet')
  await until(`document.querySelector('.slash-popup')?.textContent.includes('Fixture pet')`)
  await js('window.enabled = false;document.dispatchEvent(new Event("visibilitychange"));true')
  await until(`window.unloaded && !document.querySelector('.slash-popup')`)
  console.log('Pet UI passed')
  app.exit(0)
}).catch(error => { console.error(error); app.exit(1) })
