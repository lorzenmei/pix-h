// Visual probe for Minimal mode: counts what the main screen shows with the setting off and on,
// proves the composer / model picker / send button / session list survive, and saves screenshots.
// Run via tests/minimal_ui_probe.py.
const { app, BrowserWindow } = require('electron')
const { join } = require('node:path')
const { writeFileSync } = require('node:fs')

const dir = process.env.PIX_MINIMAL_DIR || process.env.PIX_AGENTERO_LIVE
const backend = process.env.PIX_BACKEND_URL
if (!dir || !backend) throw Error('Run via tests/minimal_ui_probe.py')
for (const key of ['userData', 'sessionData']) app.setPath(key, join(dir, 'profile'))
app.disableHardwareAcceleration()
app.commandLine.appendSwitch('disable-background-networking')
app.on('window-all-closed', () => {})

const delay = ms => new Promise(r => setTimeout(r, ms))
async function until(read, label, tries = 150) {
  for (let i = 0; i < tries; i++) { const v = await read(); if (v) return v; await delay(100) }
  throw new Error('Timed out: ' + label)
}

const INVENTORY = `(() => {
  const vis = el => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el); return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none' }
  const all = sel => [...document.querySelectorAll(sel)].filter(vis)
  const label = b => (b.getAttribute('aria-label') || b.title || b.textContent || '').trim().slice(0, 28)
  return {
    visibleButtons: all('button').length,
    visibleSvg: all('svg').length,
    sideTools: all('.side-tools button').map(label),
    sideActions: all('.side-action').map(label),
    topbarRight: all('.topbar-right button').map(label),
    composerBar: all('.composer-bar button, .composer-bar [role=button]').map(label),
    forkButtons: all('.reply-fork').length,
    hasComposer: Boolean(document.querySelector('.cm-content')),
    hasModelPicker: all('.composer-bar button').some(b => /model|模型|gpt|claude|deepseek|gemini|glm|qwen/i.test(label(b))),
    hasSend: all('.composer-send-btn').length,
    sessions: all('.session-row').length,
    addTrigger: all('[aria-haspopup=dialog]').map(label),
    titlebar: all('.desktop-menubar button').map(label),
  }
})()`

app.whenReady().then(async () => {
  const win = new BrowserWindow({ width: 1280, height: 860, show: true, webPreferences: { sandbox: true, contextIsolation: true, backgroundThrottling: false } })
  const js = s => win.webContents.executeJavaScript(s)
  const out = {}
  try {
    await win.loadURL(backend)
    await until(() => js('Boolean(document.querySelector(".cm-content")) && document.querySelectorAll(".session-row").length >= 2'), 'app ready')
    await delay(800)
    out.off = await js(INVENTORY)
    writeFileSync(join(dir, 'off.png'), (await win.webContents.capturePage()).toPNG())
    // Flip the setting exactly as the Advanced menu does, then reload so boot picks it up.
    const res = await js(`(async () => { const r = await fetch('/api/settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ minimal_ui: true }) }); return { status: r.status, body: await r.json() } })()`)
    out.saved = { status: res.status, minimal_ui: res.body?.minimal_ui }
    await win.loadURL(backend)
    await until(() => js('Boolean(document.querySelector(".cm-content")) && document.querySelectorAll(".session-row").length >= 2'), 'app ready (minimal)')
    await delay(800)
    out.on = await js(INVENTORY)
    writeFileSync(join(dir, 'on.png'), (await win.webContents.capturePage()).toPNG())
    // Typing still works end to end in minimal mode.
    await js('document.querySelector(".cm-content").focus()')
    win.webContents.sendInputEvent({ type: 'char', keyCode: 'h' }); win.webContents.sendInputEvent({ type: 'char', keyCode: 'i' })
    await delay(250)
    out.typed = await js('document.querySelector(".cm-content").textContent')
    // Restore the user's setting.
    await js(`fetch('/api/settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ minimal_ui: false }) }); void 0`)
  } catch (e) {
    out.fatal = String(e && e.stack || e).slice(0, 600)
  } finally {
    writeFileSync(join(dir, 'result.json'), JSON.stringify(out, null, 2))
    if (!win.isDestroyed()) win.destroy()
    app.exit(0)
    setTimeout(() => process.exit(0), 1500).unref()
  }
})
