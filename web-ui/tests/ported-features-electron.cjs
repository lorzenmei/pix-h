const assert = require('node:assert/strict')
const http = require('node:http')
const path = require('node:path')
const electron = require('electron')
const { app, BrowserWindow } = electron

const profile = process.env.PIX_PORTED_PROFILE
if (!profile) throw new Error('Run via ported-features.test.mjs')
for (const key of ['userData', 'sessionData', 'crashDumps']) app.setPath(key, profile)
app.commandLine.appendSwitch('disable-background-networking')

const delay = ms => new Promise(resolve => setTimeout(resolve, ms))
async function until(read, label) {
  for (let i = 0; i < 80; i++) {
    const val = await read()
    if (val) return val
    await delay(50)
  }
  throw new Error(`Timed out: ${label}`)
}

const webRoot = path.resolve(__dirname, '..')
const { outputFiles } = require(path.join(webRoot, 'node_modules/esbuild')).buildSync({
  absWorkingDir: webRoot,
  entryPoints: ['tests/ported-features-fixture.tsx'],
  bundle: true,
  jsx: 'automatic',
  outdir: profile,
  write: false,
})

const svgData = 'data:image/svg+xml;base64,' + Buffer.from('<svg xmlns="http://www.w3.org/2000/svg" width="120" height="60"><rect width="120" height="60" fill="#f8fafc"/></svg>').toString('base64')

const toggles = [], grants = []
const server = http.createServer((req, res) => {
  res.setHeader('Content-Type', 'application/json')
  if (req.url === '/api/language') return res.end(JSON.stringify({ lang: 'zh', dictionary: {} }))
  if (req.url === '/api/slash/catalog') {
    return res.end(JSON.stringify({
      items: [
        { name: 'new', display: '/new', insert: '/new', description: '开启全新对话', kind: 'command', immediate: true, aliases: ['new', 'clear'] },
        { name: 'changelog', display: '/changelog', insert: '/changelog', description: '更新日志', kind: 'command', immediate: true, aliases: ['changelog'] },
      ],
    }))
  }
  if (req.url === '/api/uml/render') {
    return res.end(JSON.stringify({ ok: true, kind: 'sequence', svg: '<svg/>', data_uri: svgData }))
  }
  if (req.url === '/api/changelog') {
    return res.end(JSON.stringify({ entries: [{ hash: 'abc1234', date: '11-24 12:00', message: 'Offline UML SVG', usage: 'Test hint' }] }))
  }
  if (req.url === '/api/codex/detect') {
    return res.end(JSON.stringify({ detected: true, codex_dir: 'C:/Users/demo/.codex', agents_md: true, providers: ['openai'], models_count: 3, skills_count: 2, mcps: ['m1'], projects_count: 1, projects: [], sessions_count: 4 }))
  }
  if (req.url === '/api/setup/status') {
    return res.end(JSON.stringify({ pi_installed: true, pi_path: 'node pi.js', node_installed: true, npm_installed: true, has_providers: true, has_default_model: true, default_model: { provider: 'openai', id: 'gpt-5.2' } }))
  }
  if (req.url === '/api/sessions/archived') {
    return res.end(JSON.stringify({ sessions: [{ file: 'a.jsonl', title: 'Archived chat 1', cwd: 'C:/repo', messages: 4, mtime: 1700000000 }] }))
  }
  if (req.url === '/api/plugins/inventory') {
    const common = { id: 'same', installed: true, enabled: true, version: '1.0', state: 'enabled' }
    return res.end(JSON.stringify({ items: [
      { ...common, key: 'market:same', runtime: 'market', source: 'pix-replacement', name: 'Local Skill' },
      { ...common, key: 'web:same', runtime: 'web', source: 'pix-adapted', name: 'React port' },
      { ...common, key: 'dsh-sidecar:same', runtime: 'dsh-sidecar', source: 'npm', name: 'Upstream',
        has_host: true, has_client: true, npm_name: 'same', runtime_status: 'running', client_state: 'partial',
        gateway: {revision:'rev', grants:grants.at(-1)?.grants || [], available:['settings','storage'], tools:[]},
        bundle_entries: [{ id: 'bundle-a', entry_id: 'reader', npm_name: 'reader-client', runtime_status: 'blocked', requires: ['sessionQuery'] }],
        missing_capabilities: ['service:sessionQuery'], enabled: !toggles.length, state: toggles.length ? 'disabled' : 'partial' },
    ], sidecar: { running: true, port: 9999 } }))
  }
  if (req.url === '/api/plugins/manage') {
    let body = ''
    req.on('data', chunk => { body += chunk })
    req.on('end', () => {
      const data = JSON.parse(body)
      if (data.op === 'capabilities') grants.push(data)
      else toggles.push(data)
      res.end(JSON.stringify({ ok: true }))
    })
    return
  }
  if (req.url === '/api/plugins/preflight') {
    return res.end(JSON.stringify({ package: 'same', version: '1.0.0', limitations: [], missing_capabilities: [] }))
  }
  if (req.url?.startsWith('/api/dsh-market')) {
    if (process.env.PIX_MARKET_SCREENSHOT && req.headers.referer?.endsWith('/inventory')) {
      return res.end(process.env.PIX_MARKET_CATALOG)
    }
    return res.end(JSON.stringify({
      limit: 24,
      index_count: 1,
      items: [{
        id: 'dsh-token-meter',
        npm_name: '@dsh/token-meter',
        title: 'Token Meter',
        description: 'Track token usage across turns and compact safely.',
        title_i18n: { zh: 'Token 计量' },
        description_i18n: { zh: '统计回合 Token 用量并触发上下文压缩。' },
        version: '1.2.0',
        versions: ['1.2.0'],
        origin: 'npm-exact',
        recommended: true,
        adapter: 'dsh-token-meter',
        compatibility: 'pix_adapter',
        mapping: 'token',
        mapped: [],
        unsupported: [],
      }],
    }))
  }
  if (req.url === '/assets/deepseek-dsh.png') {
    const fs = require('node:fs')
    res.setHeader('Content-Type', 'image/png')
    return res.end(fs.readFileSync(path.resolve(__dirname, '../../assets/deepseek-dsh.png')))
  }
  if (req.url?.startsWith('/api/project/')) {
    return res.end(JSON.stringify({ is_git: false, branch: '', folders: [], branches: [], worktrees: [] }))
  }
  const asset = outputFiles.find(file => req.url === '/' + path.basename(file.path))
  if (asset) {
    res.setHeader('Content-Type', path.extname(asset.path) === '.css' ? 'text/css' : 'text/javascript')
    return res.end(asset.contents)
  }
  res.setHeader('Content-Type', 'text/html; charset=utf-8')
  res.end('<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/ported-features-fixture.css"><div id="root"></div><script src="/ported-features-fixture.js" defer></script>')
})

async function run() {
  await app.whenReady()
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  const origin = `http://127.0.0.1:${server.address().port}`
  const win = new BrowserWindow({ width: 1120, height: 760, show: false, webPreferences: { sandbox: true, contextIsolation: true } })
  const js = s => win.webContents.executeJavaScript(s)
  try {
    await win.loadURL(origin)
    await until(() => js('Boolean(document.querySelector(".composer-textarea"))'), 'composer ready')

    // 1. Offline UML card hydrated with img.pix-uml-img and source toggle
    await until(() => js('Boolean(document.querySelector(".pix-uml-img"))'), 'UML diagram hydrated')
    await js('document.querySelector(".pix-uml-btn").click()')
    assert.equal(await js('document.querySelector(".pix-uml-img").hidden'), true)
    assert.equal(await js('document.querySelector(".pix-uml-source").hidden'), false)

    // 2. Slash popup opens on typing '/' and executes immediate command on Enter
    await js(`document.querySelector('.composer-textarea [contenteditable=true]').focus(); document.execCommand('selectAll'); document.execCommand('insertText', false, '/ne')`)
    await until(() => js('Boolean(document.querySelector(".slash-popup .slash-item"))'), 'slash popup visible')
    await win.webContents.sendInputEvent({ type: 'keyDown', keyCode: 'Return' })
    await until(() => js('document.querySelector("[data-slash-ran]")?.dataset.slashRan === "new"'), 'slash /new executed')

    // 3. Ctrl+F find bar locates message
    await js('window.dispatchEvent(new KeyboardEvent("keydown", { key: "f", ctrlKey: true, bubbles: true }))')
    await until(() => js('Boolean(document.querySelector(".pix-find-bar input"))'), 'find bar visible')
    await js(`(() => {
      const inp = document.querySelector(".pix-find-bar input");
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(inp, "NeedleKeywordHere");
      inp.dispatchEvent(new Event("input", { bubbles: true }));
    })()`)
    await until(() => js('document.querySelector(".pix-find-bar")?.textContent.includes("1/1")'), 'find match 1/1')
    assert.ok(await js('Boolean(document.querySelector(".pix-find-match"))'))

    // 4. Dialogs (Changelog, CodexSync, SetupWizard, ArchivedSessions) render data cleanly
    for (const [key, expected] of [
      ['changelog', 'Offline UML SVG'],
      ['codex', 'C:/Users/demo/.codex'],
      ['wizard', 'node pi.js'],
      ['archived', 'Archived chat 1'],
    ]) {
      await js(`document.querySelector('[data-open-modal="${key}"]').click()`)
      await until(() => js(`document.querySelector("dialog[open]")?.textContent.includes(${JSON.stringify(expected)})`), `modal ${key}`)
      await js('document.querySelector("dialog[open] > header > button").click()')
      await until(() => js('!document.querySelector("dialog[open]")'), `close ${key}`)
    }

    // 5. Show only the active language on cards; both descriptions and mapping in details.
    await js(`document.querySelector('[data-open-modal="dsh"]').click()`)
    await until(() => js('Boolean(document.querySelector(".pix-market-card code"))'), 'dsh card rendered')
    const iconTag = await js('document.querySelector(".pix-market-card .dsh-deepseek-icon")?.tagName')
    assert.equal(iconTag, 'IMG')
    const cardText = await js('document.querySelector(".pix-market-card")?.textContent || ""')
    assert.ok(!cardText.includes('Track token usage across turns and compact safely.'), 'card avoids duplicate translated copy')
    assert.ok(cardText.includes('统计回合 Token 用量并触发上下文压缩。'), 'card renders Chinese description')
    assert.equal(await js('Boolean(document.querySelector(".pix-market-card .pix-market-mapping"))'), false)
    await js('Array.from(document.querySelectorAll(".pix-market-card button")).find(b => b.textContent.includes("详情")).click()')
    await until(() => js('Boolean(document.querySelectorAll("dialog[open]")[1]?.querySelector(".pix-market-mapping"))'), 'dsh details dialog opened')
    const detailText = await js('document.querySelectorAll("dialog[open]")[1]?.textContent || ""')
    assert.ok(detailText.includes('Track token usage across turns and compact safely.'), 'detail renders English description')
    assert.ok(detailText.includes('统计回合 Token 用量并触发上下文压缩。'), 'detail renders Chinese description')

    await win.loadURL(origin + '/inventory')
    await until(() => js('document.querySelector(".pix-market-topbar")?.textContent.includes("(3)")'), 'all sources counted')
    await until(() => js('Boolean(document.querySelector(".pix-market-discovery article"))'), 'featured cards')
    assert.equal(await js('document.querySelectorAll(".pix-market-page input[type=search]").length'), 1)
    assert.equal(await js('document.querySelectorAll(".pix-market-studio textarea, [data-plugin-key]").length'), 0)
    if (process.env.PIX_MARKET_SCREENSHOT) {
      await delay(220)
      require('node:fs').writeFileSync(process.env.PIX_MARKET_SCREENSHOT, (await win.webContents.capturePage()).toPNG())
    }
    win.setContentSize(385, 760)
    await delay(140)
    assert.ok(await js('Array.from(document.querySelectorAll(".pix-market-search, .pix-market-page, .pix-market-nav, .pix-market-card")).every(e => e.scrollWidth <= e.clientWidth + 1)'), 'narrow view fits')
    await js(`document.querySelector('.pix-market-search input').focus(); document.execCommand('insertText', false, 'same')`)
    await until(() => js(`!!document.querySelector('.pix-market-search button[type=button]')`), 'preflight offered')
    await js(`document.querySelector('.pix-market-search button[type=button]').click()`)
    await until(() => js(`!!document.querySelector('[data-install-plan="same"]')`), 'preflight opens')
    assert.equal(toggles.length, 0)
    await js(`document.querySelector('.pix-market-plan button:last-of-type').click()`)
    await js('document.querySelector(".pix-market-topbar button:last-of-type[aria-pressed]").click()')
    const installed = 'Array.from(document.querySelectorAll("article")).filter(a => !a.closest("[hidden]"))'
    await until(() => js(installed + '.length === 3'), 'all installed cards')
    const names = await js(installed + '.map(a => a.textContent)')
    assert.ok(names.some(t => t.includes('Upstream') && t.includes('部分兼容') && !t.includes('sessionQuery')))
    await js(`document.querySelector('[data-plugin-key="dsh-sidecar:same"] .pix-market-link').click()`)
    await until(() => js(`document.querySelector('dialog[open]')?.textContent.includes('service:sessionQuery')`), 'diagnostics in details')
    assert.ok(await js(`document.querySelector('dialog[open]').textContent.includes('reader-client')`))
    await js(`document.querySelector('.pix-gateway summary').click()`)
    const permissions = `Array.from(document.querySelectorAll('.pix-gateway input'))`
    assert.deepEqual(await js(permissions + '.map(e=>[e.checked,e.disabled])'),
      [[false,false],[false,false],[false,false],[false,true]])
    await js(permissions + '[2].click()')
    await js(permissions + '[3].click()')
    await js(permissions + '[2].click()')
    assert.ok(await js(permissions + '.every(e=>!e.checked)'))
    await js(permissions + '[1].click()')
    const save = `document.querySelector('.pix-gateway button').click()`
    await js(`window.confirm=()=>false; ${save}`)
    assert.equal(grants.length, 0)
    await js(`window.confirm=msg=>msg.includes('same@1.0') && msg.includes('tools'); ${save}`)
    await until(() => js(`document.querySelector('.pix-gateway summary').textContent.includes('1')`), 'grants refreshed')
    assert.deepEqual(grants, [{ op:'capabilities', key:'dsh-sidecar:same', version:'1.0',
      revision:'rev', grants:['tools'], confirm:true }])
    await js('document.querySelector("dialog[open] > header > button").click()')
    assert.ok(names.some(t => t.includes('React port') && t.includes('已启用') && !t.includes('已挂载')))
    assert.ok(names.some(t => t.includes('Local Skill') && t.includes('Pix 原生替代')))
    await js(installed + '.find(a => a.textContent.includes("Upstream")).querySelector("button").click()')
    await until(() => js(installed + '.some(a => a.textContent.includes("已停用"))'), 'reload inventory after toggle')
    assert.deepEqual(toggles, [{ op: 'toggle', key: 'dsh-sidecar:same', version: '1.0', enabled: false }])
    console.log('PortedFeaturesElectron passed')
  } finally {
    win.destroy()
    server.close()
  }
}

run().catch(err => { console.error(err); process.exitCode = 1 }).finally(() => app.quit())
