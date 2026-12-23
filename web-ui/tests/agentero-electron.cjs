const { app, BrowserWindow, protocol, session } = require('electron')
const { join } = require('node:path')
const { readFileSync, writeFileSync } = require('node:fs')

const dir = process.env.PIX_AGENTERO_TEMP
if (!dir || process.env.PIX_TEST_AGENTERO_UPSTREAM !== '1') throw Error('Run via agentero-upstream.test.mjs')
app.setPath('userData', join(dir, 'profile'))
app.setPath('sessionData', join(dir, 'profile'))
app.disableHardwareAcceleration()
app.commandLine.appendSwitch('disable-background-networking')
app.commandLine.appendSwitch('host-resolver-rules', 'MAP * ~NOTFOUND')
protocol.registerSchemesAsPrivileged([{ scheme: 'fixture', privileges: { standard: true, secure: true } }])

const origin = 'fixture://agentero'
const assets = new Set(['fixture.js', 'host.js', 'library.js', 'notes.js', 'pdf.js'])
async function diagnose(factoryProbe) {
  const isolated = session.fromPartition(`agentero-${factoryProbe}`)
  const loaded = [], denied = []
  isolated.setPermissionRequestHandler((_contents, _permission, reply) => reply(false))
  isolated.setPermissionCheckHandler(() => false)
  isolated.webRequest.onBeforeRequest((details, reply) => {
    const cancel = !details.url.startsWith(`${origin}/`)
    if (cancel) denied.push(details.url)
    reply({ cancel })
  })
  isolated.protocol.handle('fixture', request => {
    const file = new URL(request.url).pathname.slice(1)
    if (!file) return new Response('<!doctype html><script src="/fixture.js"></script>', { headers: {
      'Content-Type': 'text/html',
      'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; base-uri 'none'",
    } })
    if (!assets.has(file)) return new Response(null, { status: 404 })
    loaded.push(`/${file}`)
    return new Response(readFileSync(join(dir, file)), { headers: { 'Content-Type': 'text/javascript' } })
  })
  const win = new BrowserWindow({ show: false, webPreferences: {
    session: isolated, nodeIntegration: false, contextIsolation: true, sandbox: true,
  } })
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
  win.webContents.on('will-navigate', e => e.preventDefault())
  try {
    await win.loadURL(`${origin}/`)
    const result = await win.webContents.executeJavaScript(`window.diagnose(${factoryProbe})`)
    result.blocked.push(...denied)
    return { loaded, ...result }
  } finally {
    win.destroy()
  }
}

app.on('window-all-closed', () => {})
app.whenReady().then(async () => {
  const result = { bundle: await diagnose(false), factoryProbe: await diagnose(true) }
  writeFileSync(join(dir, 'result.json'), JSON.stringify(result))
  app.exit(0)
}).catch(error => {
  console.error(error)
  app.exit(1)
})
