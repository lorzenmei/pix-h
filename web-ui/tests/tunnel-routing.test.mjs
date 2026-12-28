// Exercise the real phone settings UI with synthetic snapshots and no network.
import assert from 'node:assert/strict'
import {spawnSync} from 'node:child_process'
import {existsSync, mkdtempSync, rmSync, writeFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import test from 'node:test'
import {fileURLToPath, pathToFileURL} from 'node:url'
import {build} from 'esbuild'

const chrome = [process.env.CHROME_BIN, 'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', '/usr/bin/chromium', '/usr/bin/google-chrome']
  .find(p => p && existsSync(p))

async function fixture() {
  const posts = [], copies = []
  const providers = Object.fromEntries(['cpolar', 'ngrok', 'natapp'].map(id => [id,
    {installed: true, configured: true, status: '可用'}]))
  const routing = {providers, smart: false, order: ['cpolar'], failback: true, natappUrl: '', active: 'cpolar',
    lastSwitch: 0, reason: '', retryAt: 0}
  const tunnel = {routing, state: 'running', available: true, url: 'https://fixture.example/?token=first'}
  const snapshot = {phone: true, phoneDetails: {enabled: true, bridgeEnabled: true, port: 8517, addresses: []}, tunnel}
  Object.defineProperty(navigator, 'clipboard', {value: {writeText: async text => copies.push(text)}})
  window.fetch = async (_, options) => {
    if (options.body) {
      const body = JSON.parse(options.body)
      posts.push(body)
      if (body.scope === 'tunnel-routing') {
        const {order, smart, failback, natappUrl} = body
        Object.assign(routing, {order, smart, failback, natappUrl})
      }
    }
    return {ok: true, json: async () => structuredClone(snapshot)}
  }
  const check = (condition, why) => { if (!condition) throw Error(why) }
  const tick = (n = 45) => new Promise(resolve => setTimeout(resolve, n))
  const find = (selector, text) => [...document.querySelectorAll(selector)].find(el => el.textContent.includes(text))
  const button = text => find('button', text)
  const field = text => find('label', text).querySelector('input')
  const click = async el => { el.click(); await tick() }
  const type = async (el, value) => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, value)
    el.dispatchEvent(new Event('input', {bubbles: true}))
    await tick()
  }
  const save = () => button('保存隧道设置')
  mount()
  await tick(150)
  check(button('获取安装包') && !field('智能模式').checked && !posts.length, 'legacy default')
  await click(field('智能模式'))
  await click(field('cpolar'))
  check(save().disabled, 'empty selection')
  await click(field('ngrok'))
  await click(field('NATAPP'))
  await click(document.querySelector('[aria-label="上移 NATAPP"]'))
  await click(field('自动回切'))
  await type(field('ngrok authtoken'), 'fixture-token')
  await type(field('固定 HTTPS'), 'https://demo.example/path')
  check(save().disabled, 'reject path')
  await type(field('固定 HTTPS'), 'https://demo.example')
  tunnel.url = 'https://fixture.example/?token=second'
  routing.reason = '测试切换'
  await tick(1600)
  check(document.body.innerText.includes('测试切换') && !copies.length, 'poll without clipboard write')
  await click(save())
  const body = posts.at(-1)
  check(body.scope === 'tunnel-routing' && body.smart && body.consent && !body.failback && body.order.join() === 'natapp,ngrok', 'order and consent')
  check(body.natappUrl === 'https://demo.example' && body.natappToken === '' && body.ngrokToken === 'fixture-token', 'poll preserves draft')
  check(!field('ngrok authtoken').value, 'clear secret after save')
  await click(button('复制公网地址'))
  check(copies.length === 1 && copies[0] === tunnel.url, 'manual copy current URL')
  Object.assign(tunnel, {state: 'starting', url: ''})
  Object.assign(routing, {active: '', retryAt: Date.now() / 1000 + 60})
  await tick(1600)
  check(document.body.innerText.includes('冷却至'), 'cooldown shown')
  await click(button('重连'))
  check(posts.at(-1).scope === 'tunnel' && posts.at(-1).start && posts.at(-1).restart, 'restart')
  await click(field('智能模式'))
  await click(button('应用'))
  check(posts.at(-1).scope === 'apply' && !('order' in posts.at(-1)), 'Apply is independent')
  await click(save())
  check(!posts.at(-1).smart && posts.at(-1).order.join() === 'cpolar', 'restore legacy mode')
}

test('tunnel routing, privacy and manual copying', {skip: !chrome}, async () => {
  const dir = mkdtempSync(join(tmpdir(), 'pix-tunnel-ui-'))
  try {
    const bundle = await build({stdin: {loader: 'tsx', resolveDir: fileURLToPath(new URL('../src/', import.meta.url)), contents: `
      import {createRoot} from 'react-dom/client'
      import {BridgeSettings} from './components/BridgeSettings'
      function mount() {createRoot(document.querySelector('main')).render(<BridgeSettings plugin="pix-phone-monitor"/>)}
      (${fixture})().then(() => document.title = 'passed', err => document.title = String(err))`},
      bundle: true, write: false, jsx: 'automatic', loader: {'.css': 'empty'}})
    writeFileSync(join(dir, 'fixture.js'), bundle.outputFiles[0].text)
    const page = join(dir, 'fixture.html')
    writeFileSync(page, '<meta charset="utf-8"><main></main><script src="fixture.js"></script>')
    const run = spawnSync(chrome, ['--headless', '--disable-background-networking', '--disable-sync', '--no-first-run',
      '--disable-extensions', '--host-resolver-rules=MAP * ~NOTFOUND', '--user-data-dir=' + join(dir, 'profile'),
      '--virtual-time-budget=6500', '--dump-dom', pathToFileURL(page).href], {encoding: 'utf8', timeout: 20000})
    assert.equal(run.status, 0, run.stderr || String(run.error))
    assert.match(run.stdout, /<title>passed<\/title>/)
  } finally { rmSync(dir, {recursive: true, force: true, maxRetries: 5}) }
})
