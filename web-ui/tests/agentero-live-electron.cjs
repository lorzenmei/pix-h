// Live acceptance: the four unmodified Agentero client bundles, mounted by the Pix SDK in an
// isolated Electron window, talking to a real Node DSH host started by tests/test_dsh_gateway.py.
// Run only through that test (PIX_TEST_AGENTERO_UPSTREAM=1 + PIX_AGENTERO_LIVE + PIX_BACKEND_URL).
const { app, BrowserWindow, session } = require('electron')
const { join } = require('node:path')
const { writeFileSync } = require('node:fs')

const dir = process.env.PIX_AGENTERO_LIVE
const backend = process.env.PIX_BACKEND_URL
if (!dir || !backend || process.env.PIX_TEST_AGENTERO_UPSTREAM !== '1') throw Error('Run via tests.test_dsh_gateway')
if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(backend)) throw Error('Backend must be loopback')
app.setPath('userData', join(dir, 'profile'))
app.setPath('sessionData', join(dir, 'profile'))
app.disableHardwareAcceleration()
app.commandLine.appendSwitch('disable-background-networking')
// Everything except the test backend is blocked; the vault never reaches the network.
app.commandLine.appendSwitch('host-resolver-rules', 'MAP * ~NOTFOUND , EXCLUDE 127.0.0.1')

const denied = []

app.on('window-all-closed', () => {})
app.whenReady().then(async () => {
  const isolated = session.fromPartition('agentero-live')
  isolated.setPermissionRequestHandler((_c, _p, reply) => reply(false))
  isolated.setPermissionCheckHandler(() => false)
  isolated.webRequest.onBeforeRequest((details, reply) => {
    const url = details.url
    // blob: workers (pdfium engine) and data: images are same-document; everything else must be the backend.
    const ok = url.startsWith(backend) || url.startsWith('blob:') || url.startsWith('data:')
    if (!ok) denied.push(url)
    reply({ cancel: !ok })
  })

  // Offscreen: the page is always composited, so the PDF viewer's IntersectionObserver/rAF-driven
  // lazy painting runs even though no window is shown on the desktop.
  const consoleLog = []
  const win = new BrowserWindow({ show: false, width: 1100, height: 860,
    webPreferences: { session: isolated, nodeIntegration: false, contextIsolation: true, sandbox: true, backgroundThrottling: false, offscreen: true } })
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
  win.webContents.on('will-navigate', e => e.preventDefault())
  win.webContents.on('console-message', (_e, _level, message) => { consoleLog.push(String(message).slice(0, 300)) })
  win.webContents.on('render-process-gone', (_e, details) => {
    try { writeFileSync(join(dir, 'result.json'), JSON.stringify({ fatal: `renderer gone: ${details.reason} (${details.exitCode})`, denied }, null, 2)) } catch {}
    app.exit(2)
  })
  try {
    // The page is served from the backend itself so every client call is same-origin.
    // PIX_LIVE_PAGE / PIX_LIVE_ENTRY let other acceptance fixtures reuse this runner.
    await win.loadURL(`${backend}${process.env.PIX_LIVE_PAGE || '/live'}`)
    // pdfium workers can stall a sandboxed renderer; never let the probe outlive the test.
    win.webContents.on('did-fail-load', (_e, code, desc, url) => consoleLog.push(`did-fail-load ${code} ${desc} ${url}`))
    const result = await Promise.race([
      win.webContents.executeJavaScript(process.env.PIX_LIVE_ENTRY || 'window.runLive()'),
      new Promise(resolve => setTimeout(() => resolve({ fatal: 'probe timed out' }), 80000)),
    ])
    result.denied = denied
    result.console = consoleLog.slice(-30)
    writeFileSync(join(dir, 'result.json'), JSON.stringify(result, null, 2))
  } catch (err) {
    writeFileSync(join(dir, 'result.json'), JSON.stringify({ fatal: String(err && err.message || err), denied, console: consoleLog.slice(-30) }, null, 2))
  } finally {
    if (!win.isDestroyed()) win.destroy()
    app.exit(0)
    // Offscreen windows and webRequest hooks have been seen to keep the loop alive; never hang the test.
    setTimeout(() => process.exit(0), 1500).unref()
  }
})
