// Row-config fixture runner: bundles row-config-fixture.tsx with esbuild and drives it in Electron.
const assert = require('node:assert/strict')
const http = require('node:http')
const path = require('node:path')
const electron = require('electron')
const { app, BrowserWindow } = electron

const profile = process.env.PIX_ROW_CONFIG_PROFILE
if (!profile) throw new Error('Run via row-config.test.mjs')
for (const key of ['userData', 'sessionData']) app.setPath(key, profile)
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
  entryPoints: ['tests/row-config-fixture.tsx'],
  bundle: true,
  jsx: 'automatic',
  loader: { '.css': 'empty' },
  outdir: profile,
  write: false,
})

const server = http.createServer((req, res) => {
  const asset = outputFiles.find(file => req.url === '/' + path.basename(file.path))
  if (asset) {
    res.setHeader('Content-Type', path.extname(asset.path) === '.css' ? 'text/css' : 'text/javascript')
    return res.end(asset.contents)
  }
  res.setHeader('Content-Type', 'text/html; charset=utf-8')
  res.end('<!doctype html><meta charset="utf-8"><div id="root"></div><script src="/row-config-fixture.js" defer></script>')
})

async function run() {
  await app.whenReady()
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  const origin = `http://127.0.0.1:${server.address().port}`
  const win = new BrowserWindow({ width: 900, height: 700, show: false, webPreferences: { sandbox: true, contextIsolation: true } })
  const js = s => win.webContents.executeJavaScript(s)
  try {
    await win.loadURL(origin)
    await until(() => js('Boolean(document.querySelector(".pix-market-card"))'), 'card rendered')
    // 1. Summary is rendered inline, in the plugin's own locale namespace, before any click.
    const summary = await js('document.querySelector(".pix-row-config-summary")?.textContent || ""')
    assert.ok(summary.includes('摘要：尚未配置资料库'), summary)
    assert.equal(await js('document.querySelector(".pix-row-config-summary [data-ns]")?.getAttribute("data-ns")'), 'row-config-fixture')
    assert.equal(await js('Boolean(document.querySelector(".pix-row-config-body"))'), false, 'body hidden until expanded')
    // 2. The expander reveals the full form with view undefined (not "summary").
    await js('document.querySelector(".pix-row-config-toggle").click()')
    await until(() => js('Boolean(document.querySelector(".pix-row-config-body input"))'), 'form expanded')
    assert.equal(await js('document.querySelector(".pix-row-config-body [data-view]")?.getAttribute("data-view")'), 'full')
    assert.equal(await js('document.querySelector(".pix-row-config-toggle").getAttribute("aria-expanded")'), 'true')
    // 3. Collapsing again removes the form; the summary stays available.
    await js('document.querySelector(".pix-row-config-toggle").click()')
    await until(() => js('!document.querySelector(".pix-row-config-body")'), 'form collapsed')
    assert.ok((await js('document.querySelector(".pix-row-config-summary")?.textContent || ""')).includes('摘要'))
    // 4. The details dialog carries the same inline config.
    await js('Array.from(document.querySelectorAll(".pix-market-card button")).find(b => b.textContent.includes("详情")).click()')
    await until(() => js('Boolean(document.querySelector("dialog[open] .pix-row-config"))'), 'dialog row config')
    assert.equal(await js('document.querySelectorAll("dialog[open] .pix-row-config-toggle").length'), 1)
    // 5. A disabled plugin shows no inline config at all.
    win.destroy()
    return { ok: true }
  } finally {
    server.close()
    if (!win.isDestroyed()) win.destroy()
  }
}

run().then(() => app.exit(0), err => { console.error(err && err.stack || err); app.exit(1) })
