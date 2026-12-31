// Real phone HTML in headless Chrome, using only local synthetic fixtures and a disposable profile.
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { pathToFileURL } from 'node:url'

const chrome = [process.env.CHROME_BIN, 'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', '/usr/bin/chromium', '/usr/bin/google-chrome']
  .find(p => p && existsSync(p))

function fixture() {
  const live = n => ({ ok: true, online: true, state_epoch: 'ep', state_seq: n, target: 'desktop-' + n,
    active_project: 'demo', active_project_key: 'p', active_session: n + '.jsonl', blueprint_available: true,
    projects: [{ path: 'demo', name: '工程甲', threads: [{ title: 'desktop' }] }] })
  const projects = [{ id: 'p', name: '工程甲', threads: [{ id: 'old', title: '旧对话' }] }]
  const requests = [], commands = []
  const progress = { drafts: [{ title: '<img src=x>', total: 2 }], batches: [{ title: 'A'.repeat(80),
    status: 'running', done: 1, total: 3, nodes: [{ name: 'B'.repeat(80), status: 'awaiting_answer', stage: 2 }] }] }
  let events, release
  window.EventSource = class extends EventTarget { constructor() { super(); events = this } }
  window.fetch = async (path, options) => {
    const reply = data => ({ ok: true, json: async () => ({ ok: true, ...data }) })
    if (path === '/api/state') return reply(live(1))
    if (path === '/api/threads') return reply({ projects })
    if (path.startsWith('/api/messages?')) {
      const params = new URLSearchParams(path.split('?')[1])
      return reply({ ...Object.fromEntries(params), turns: [{ user_text: params.get('thread') || params.get('file') }] })
    }
    if (path === '/api/blueprint') {
      requests.push(options)
      if (requests.length === 2) return new Promise(resolve => { release = () => resolve(reply(progress)) })
      return reply(requests.length === 1 ? progress : { drafts: [], batches: [] })
    }
    commands.push(JSON.parse(options.body))
    return reply({ disposition: 'sent' })
  }
  const el = selector => document.querySelector(selector)
  const check = (ok, reason) => { if (!ok) throw Error(reason) }
  const tick = () => new Promise(resolve => setTimeout(resolve, 30))
  const click = async selector => { el(selector).click(); await tick() }
  const update = state => events.dispatchEvent(new MessageEvent('state', { data: JSON.stringify(state) }))
  async function run() {
    await tick()
    check(el('#historyStream').textContent.includes('1.jsonl') && requests.length === 0, 'initial view')
    if (innerWidth > 800) { await click('#btnMenu'); await click('#btnPinDrawer') }
    const button = el('#btnBlueprint').getBoundingClientRect()
    check(button.width && button.left >= 0 && button.right <= innerWidth, 'entry layout')
    await click('#btnBlueprint')
    const panel = el('#blueprintDialog'), content = el('#blueprintContent'), box = panel.getBoundingClientRect()
    check(panel.open && box.left >= 0 && box.right <= innerWidth && box.bottom <= innerHeight &&
      panel.scrollWidth <= panel.clientWidth && content.scrollWidth <= content.clientWidth, 'dialog layout')
    check(content.textContent.includes('完成 1/3') && content.textContent.includes('待确认') &&
      content.textContent.includes('<img src=x>') && !content.querySelector('img'), 'plain text progress')
    check(!requests[0].method && requests[0].headers['X-Pix-Target'] === 'desktop-1' &&
      requests[0].headers['X-Pix-Token'] === 'fixture', 'paired GET')
    await click('#refreshBlueprint')
    update(live(2))
    await click('#btnBlueprint')
    release(); await tick()
    check(panel.open && content.textContent.includes('暂无') && !content.querySelector('progress'), 'stale response')
    await click('#blueprintDialog button:last-child')
    if (innerWidth < 800) await click('#btnMenu')
    await click('[data-thread="old"]')
    check(el('#phoneComposer').hidden && el('#historyStream').textContent.includes('old'), 'history view')
    await click('#btnBlueprint')
    check(!panel.open && requests.length === 3 && !commands.length, 'history read-only')
    await click('#followDesktop')
    check(el('#historyStream').textContent.includes('2.jsonl'), 'follow latest desktop')
    el('#msgInput').value = 'synthetic prompt'
    await click('#btnSend')
    check(commands.length === 1 && commands[0].action === 'send' && commands[0].target === 'desktop-2', 'send target')
    update({ ...live(3), blueprint_available: false })
    check(!el('#btnBlueprint').getClientRects().length, 'disabled plugin')
  }
  window.addEventListener('load', () => run().then(() => parent.postMessage(innerWidth + ':ok', '*'),
    error => parent.postMessage(innerWidth + ':' + error, '*')))
}

test('phone blueprint: narrow and wide layouts, stale progress and live action target', { skip: !chrome }, () => {
  const dir = mkdtempSync(join(tmpdir(), 'pix-phone-blueprint-'))
  try {
    const html = readFileSync(new URL('../assets/phone/app.html', import.meta.url), 'utf8')
    writeFileSync(join(dir, 'phone.html'), html.replace('<script>', `<script>(${fixture})();</script><script>`))
    const page = join(dir, 'test.html')
    writeFileSync(page, `<body><script>onmessage = e => document.body.append(e.data)</script>
      <iframe src="phone.html?token=fixture" width="360" height="720"></iframe>
      <iframe src="phone.html?token=fixture" width="1100" height="740"></iframe>`)
    const env = { ...process.env, HOME: dir, USERPROFILE: dir, APPDATA: dir, LOCALAPPDATA: dir, TMP: dir, TEMP: dir }
    const run = spawnSync(chrome, ['--headless',
      // Ubuntu CI runners restrict unprivileged user namespaces; the page is a local
      // synthetic fixture with all network resolution disabled, so no sandbox is safe here.
      ...(process.platform === 'linux' ? ['--no-sandbox', '--disable-dev-shm-usage'] : []),
      '--window-size=1600,1024', '--disable-background-networking',
      '--disable-sync', '--no-first-run',
      '--disable-extensions', '--host-resolver-rules=MAP * ~NOTFOUND', '--user-data-dir=' + join(dir, 'profile'),
      '--virtual-time-budget=2500', '--dump-dom', pathToFileURL(page).href], { env, encoding: 'utf8', timeout: 20000 })
    assert.equal(run.status, 0, run.stderr || String(run.error))
    assert.match(run.stdout, /360:ok/)
    assert.match(run.stdout, /1100:ok/)
  } finally {
    rmSync(dir, { recursive: true, force: true, maxRetries: 5 })
  }
})
