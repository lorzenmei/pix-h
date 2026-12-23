// Regression probe for the dead-composer bug: an upstream right-panel component that throws
// (Agentero before its vault is configured) used to unmount the whole App tree, leaving a
// composer that still accepted IME input but never showed it. The panel is now isolated by an
// error boundary; uninstalling the bundle and switching chats must leave typing intact.
// Run via tests.focus_repro (PIX_TEST_AGENTERO_UPSTREAM=1 + PIX_AGENTERO_LIVE + PIX_BACKEND_URL).
const { app, BrowserWindow } = require('electron')
const { join } = require('node:path')
const { writeFileSync } = require('node:fs')

const dir = process.env.PIX_AGENTERO_LIVE
const backend = process.env.PIX_BACKEND_URL
if (!dir || !backend || process.env.PIX_TEST_AGENTERO_UPSTREAM !== '1') throw Error('Run via tests.test_dsh_gateway')
if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(backend)) throw Error('Backend must be loopback')
for (const key of ['userData', 'sessionData']) app.setPath(key, join(dir, 'profile'))
app.disableHardwareAcceleration()
app.commandLine.appendSwitch('disable-background-networking')
app.commandLine.appendSwitch('host-resolver-rules', 'MAP * ~NOTFOUND , EXCLUDE 127.0.0.1')
app.on('window-all-closed', () => {})

const delay = ms => new Promise(r => setTimeout(r, ms))
async function until(read, label, tries = 100) {
  for (let i = 0; i < tries; i++) { const v = await read(); if (v) return v; await delay(100) }
  throw new Error('Timed out: ' + label)
}

const PROBE = `(() => {
  const cm = document.querySelector('.cm-content')
  return {
    active: document.activeElement && (document.activeElement.tagName + '.' + String(document.activeElement.className || '').split(' ')[0]),
    cmCount: document.querySelectorAll('.cm-content').length,
    cmText: cm ? cm.textContent : null,
    rootChildren: document.getElementById('root')?.children.length ?? -1,
    inert: document.querySelectorAll('[inert]').length,
    bodyChildren: document.body.children.length,
    tabs: Array.from(document.querySelectorAll('.right-tab')).map(e => e.textContent.trim()),
  }
})()`

app.whenReady().then(async () => {
  const win = new BrowserWindow({ width: 1280, height: 860, show: true, webPreferences: { sandbox: true, contextIsolation: true } })
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
  win.webContents.on('will-navigate', e => e.preventDefault())
  const js = s => win.webContents.executeJavaScript(s)
  const out = { steps: {}, errors: [] }
  win.webContents.on('console-message', (_e, level, message) => { if (level >= 3) out.errors.push(message.slice(0, 240)) })
  win.webContents.on('render-process-gone', (_e, details) => { out.fatal = `renderer gone: ${details.reason}`; app.exit(2) })
  const step = async (name, fn) => { try { out.steps[name] = await fn() } catch (e) { out.steps[name] = { error: String(e && e.message || e).slice(0, 300) } } }
  try {
    await win.loadURL(backend)
    await step('ready', () => until(async () => { await win.show(); win.focus(); return js('Boolean(document.querySelector(".cm-content")) && document.querySelectorAll(".session-row").length >= 2') }, 'app ready'))
    // The sidecar starts late; the visible-event reconcile is what mounts late clients.
    // Grant the optional backend capabilities through the gateway API, as the market page does,
    // so all four upstream clients mount exactly as on a machine where Agentero was set up fully.
    // PIX_FOCUS_GRANT=1 grants the optional capabilities so all four clients mount; without it the
    // host backend stays blocked (the state right after install), which is when panels throw.
    const grant = process.env.PIX_FOCUS_GRANT === '1'
    await step('grant', async () => {
      if (!grant) return { skipped: true }
      const r = await js(`(async () => {
        const st = await (await fetch('/api/dsh-runtime/status')).json(); const it = st.plugins.find(p => p.id === 'agentero-dsh')
        const inv = await (await fetch('/api/plugins/inventory')).json()
        const row = (inv.items || []).find(r => r.id === 'agentero-dsh' && r.runtime === 'dsh-sidecar')
        if (!it || !row || !it.gateway) return { skipped: true }
        const post = await fetch('/api/plugins/manage', { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ op: 'capabilities', key: row.key, version: it.version, revision: it.gateway.revision, grants: ['tools', 'agents', 'agents.run', 'sessionQuery'], confirm: true }) })
        return { status: post.status, body: (await post.text()).slice(0, 200) }
      })()`)
      await delay(1500)
      return r
    })
    await step('clients', async () => {
      for (let i = 0; i < 90; i++) {
        await js(`document.dispatchEvent(new Event('visibilitychange')); window.dispatchEvent(new Event('focus')); void 0`)
        const r = await js(`(async () => { const st = await (await fetch('/api/dsh-runtime/status')).json(); const it = st.plugins.find(p => p.id === 'agentero-dsh');
          return { running: st.running, entries: (it && it.bundle_entries || []).map(e => [e.entry_id, e.runtime_status, e.client_state]) } })()`)
        const settled = r.running && r.entries.length === 4 && r.entries.every(e =>
          e[2] === 'mounted' || e[2] === 'failed' || (!grant && e[0] === 'agentero-host' && e[1] === 'blocked'))
        out.clientsTrace ||= []; out.clientsTrace.push([i, ...r.entries.map(e => e[2][0] + ':' + e[1][0])])
        if (settled && (grant ? r.entries.every(e => e[2] === 'mounted') : r.entries.some(e => e[2] === 'mounted'))) { r.errors = (itErrors => itErrors)(await js(`(async () => { const st = await (await fetch('/api/dsh-runtime/status')).json(); const it = st.plugins.find(p => p.id === 'agentero-dsh'); return (it.bundle_entries || []).map(e => e.entry_id + ': ' + (e.client_error || '')) })()`)); return r }
        await delay(1000)
      }
      return { timeout: true }
    })
    await step('open-right', async () => { await js(`document.querySelector('[title="展开右侧插件栏"]')?.click(); void 0`); await delay(500); return js(PROBE) })
    // Visit every Agentero panel: each one throws until a vault is configured.
    await step('visit-panels', async () => {
      const seen = []
      for (const name of ['文献', '笔记', 'PDF']) {
        const ok = await js(`(() => { const b = Array.from(document.querySelectorAll('.right-tab')).find(e => e.textContent.trim() === ${JSON.stringify(name)}); if (!b) return false; b.click(); return true })()`)
        if (ok) { await delay(1200); seen.push([name, await js(`(document.querySelector('.right-body')?.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 80)`)]) }
      }
      return seen
    })
    await step('after-visit', () => js(PROBE))
    // Uninstall from the real market page, exactly as the user does.
    await step('uninstall', async () => {
      await js(`void (window.confirm = () => { throw Error('Native confirm must not be used') })`)
      await js(`Array.from(document.querySelectorAll('button[title="插件市场"]')).find(b => b.offsetParent !== null)?.click(); void 0`)
      await delay(600)
      await js(`Array.from(document.querySelectorAll('button[aria-pressed]')).find(b => b.textContent.includes('已安装'))?.click(); void 0`)
      await until(() => js(`document.querySelectorAll('.pix-market-remove').length`), 'installed rows', 60)
      // plugins.row.config: Agentero's own summary line sits in its list row and expands into its form.
      const row = await js(`(() => { const card = Array.from(document.querySelectorAll('.pix-market-card')).find(c => /agentero/.test(c.textContent)); if (!card) return null
        const summary = card.querySelector('.pix-row-config-summary')?.textContent?.trim() || ''
        card.querySelector('.pix-row-config-toggle')?.click()
        return { summary } })()`)
      await delay(1500)
      const expanded = await js(`(() => { const card = Array.from(document.querySelectorAll('.pix-market-card')).find(c => /agentero/.test(c.textContent)); if (!card) return null
        const body = card.querySelector('.pix-row-config-body'); const text = (body?.textContent || '').replace(/\\s+/g, ' ').trim()
        const out = { text: text.slice(0, 160), inputs: body ? body.querySelectorAll('input').length : -1, buttons: body ? Array.from(body.querySelectorAll('button')).map(b => b.textContent.trim()).slice(0, 6) : [] }
        card.querySelector('.pix-row-config-toggle')?.click(); return out })()`)
      await delay(300)
      const collapsed = await js(`(() => { const card = Array.from(document.querySelectorAll('.pix-market-card')).find(c => /agentero/.test(c.textContent)); return card ? !card.querySelector('.pix-row-config-body') : null })()`)
      out.rowConfig = { row, expanded, collapsed }
      const clicked = await js(`(() => { const b = document.querySelector('.pix-market-remove'); if (!b) return null; b.click(); return b.title })()`)
      await until(() => js(`!!document.querySelector('dialog[open] [data-confirm-removal]')`), 'uninstall confirmation')
      await js(`document.querySelector('[data-confirm-removal]').click()`)
      await until(() => js(`!!document.querySelector('.pix-removal-progress progress')`), 'uninstall progress')
      await until(() => js(`!document.querySelector('.pix-removal-progress')`), 'uninstall completed', 500)
      return { clicked, rows: await js(`document.querySelectorAll('.pix-market-remove').length`) }
    })
    await step('after-uninstall', () => js(PROBE))
    // Back to another conversation and type with real key events.
    await step('switch-and-type', async () => {
      const idx = await js(`Array.from(document.querySelectorAll('.session-row')).findIndex(e => !e.classList.contains('active'))`)
      await js(`document.querySelectorAll('.session-row')[${idx < 0 ? 1 : idx}].click()`)
      const focused = await js(PROBE)
      for (const keyCode of 'pq') win.webContents.sendInputEvent({ type: 'char', keyCode })
      // Native input is queued asynchronously. Wait for its DOM result, not before typing.
      await until(() => js(`document.querySelector('.cm-content')?.textContent.endsWith('pq')`), 'market input', 10)
      return { focused, typed: await js(PROBE) }
    })
    await step('delete-and-type', async () => {
      // Hold the actual DELETE until input is visible. A timeout-based focus workaround
      // or a late switch after refresh would lose the newly typed draft.
      await js(`(() => {
        const original = window.fetch
        window.fetch = async (url, init) => {
          if (init?.method === 'DELETE' && String(url).startsWith('/api/session?')) {
            window.fetch = original
            await new Promise(resolve => { window.releaseDelete = resolve })
          }
          return original(url, init)
        }
        document.querySelector('.session-row.active').dispatchEvent(new MouseEvent('contextmenu', { bubbles: true }))
      })()`)
      await js(`Array.from(document.querySelectorAll('.pix-ctx-item')).find(el => el.textContent.includes('删除对话')).click()`)
      await until(() => js(`!!document.querySelector('dialog[open] [data-confirm-removal]')`), 'delete confirmation')
      await js(`document.querySelector('[data-confirm-removal]').click(); new Promise(r => requestAnimationFrame(() => r(true)))`)
      if (!await js(`Boolean(window.releaseDelete && document.querySelector('.pix-removal-progress progress'))`)) throw Error('Missing delete progress')
      for (const keyCode of 'xy') win.webContents.sendInputEvent({ type: 'char', keyCode })
      await until(() => js(`document.querySelector('.cm-content')?.textContent.endsWith('xy')`), 'input while DELETE pending', 10)
      const during = await js(PROBE)
      await js('window.releaseDelete()')
      await until(() => js(`!document.querySelector('.pix-removal-progress') && document.querySelectorAll('.session-row').length === 1`), 'deleted')
      return { during, after: await js(PROBE) }
    })
  } catch (e) {
    out.fatal = String(e && e.stack || e).slice(0, 600)
  } finally {
    try { writeFileSync(join(dir, 'result.json'), JSON.stringify(out, null, 2)) } catch {}
    if (!win.isDestroyed()) win.destroy()
    app.exit(0)
  }
})
