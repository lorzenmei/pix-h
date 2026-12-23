const assert = require('node:assert/strict')
const http = require('node:http')
const path = require('node:path')
const electron = require('electron')
const { app, BrowserWindow } = electron

const profile = process.env.PIX_ADAPT_RETRY_PROFILE
if (!profile) throw new Error('Run via adapt-retry.test.mjs')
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
  entryPoints: ['tests/adapt-retry-fixture.tsx'],
  bundle: true,
  jsx: 'automatic',
  outdir: profile,
  write: false,
})

const server = http.createServer((req, res) => {
  if (req.url === '/api/language') {
    res.setHeader('Content-Type', 'application/json')
    return res.end(JSON.stringify({ lang: 'zh', dictionary: {} }))
  }
  const asset = outputFiles.find(file => req.url === '/' + path.basename(file.path))
  if (asset) {
    res.setHeader('Content-Type', path.extname(asset.path) === '.css' ? 'text/css' : 'text/javascript')
    return res.end(asset.contents)
  }
  res.setHeader('Content-Type', 'text/html; charset=utf-8')
  res.end('<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/adapt-retry-fixture.css"><div id="root"></div><script src="/adapt-retry-fixture.js" defer></script>')
})

async function run() {
  await app.whenReady()
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  const origin = `http://127.0.0.1:${server.address().port}`
  const win = new BrowserWindow({ width: 900, height: 820, show: false, webPreferences: { sandbox: true, contextIsolation: true } })
  const js = s => win.webContents.executeJavaScript(s)
  try {
    await win.loadURL(origin)
    await until(() => js('Boolean(document.querySelector("dialog.pix-dialog[open] .adapt-retry-panel"))'), 'retry panel visible')
    // The picker is preset to the model that just failed.
    assert.equal(await js('document.getElementById("adapt-retry-model").value'), 'custom::Gemini 4 Hydrogen')
    // All configured models are offered plus the automatic default option.
    const optionCount = await js('document.querySelectorAll("#adapt-retry-model option").length')
    assert.equal(optionCount, 1 + 3)
    // Choose a different model and retry; the host must receive that model key.
    await js(`(() => {
      const sel = document.getElementById("adapt-retry-model");
      sel.value = "tencent-tokenplan::deepseek-v4-pro-202606";
      sel.dispatchEvent(new Event("change", { bubbles: true }));
    })()`)
    await js('Array.from(document.querySelectorAll(".adapt-retry-row button")).find(b => b.textContent.includes("用此模型重新改造")).click()')
    assert.equal(await js('document.getElementById("retried").textContent'), 'tencent-tokenplan::deepseek-v4-pro-202606')
    // Automatic option passes through as "(default)".
    await js(`(() => {
      const sel = document.getElementById("adapt-retry-model");
      sel.value = "";
      sel.dispatchEvent(new Event("change", { bubbles: true }));
    })()`)
    await js('Array.from(document.querySelectorAll(".adapt-retry-row button")).find(b => b.textContent.includes("用此模型重新改造")).click()')
    assert.equal(await js('document.getElementById("retried").textContent'), '(default)')
    // The error text is still surfaced for diagnosis.
    assert.ok(await js('document.querySelector(".adapt-alert-box")?.textContent.includes("不完整/无法解析的 JSON")'))
  } finally {
    if (!win.isDestroyed()) win.destroy()
  }
}

const timer = setTimeout(() => { console.error('AdaptRetry fixture timed out'); app.exit(1) }, 20_000)
run().then(() => { clearTimeout(timer); console.log('AdaptRetry fixture passed'); server.close(() => app.exit(0)) }, err => { clearTimeout(timer); console.error(err); app.exit(1) })
