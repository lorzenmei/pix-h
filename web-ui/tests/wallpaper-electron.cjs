// Real Chromium + esbuild, with a private profile and synthetic images only.
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const http = require('node:http')
const path = require('node:path')
const { app, BrowserWindow, nativeImage } = require('electron')
const esbuild = require('../node_modules/esbuild')

const profile = process.env.PIX_TEST_WALLPAPER_PROFILE
if (!profile) throw new Error('Run via wallpaper.test.mjs')
app.setPath('userData', profile)
app.setPath('sessionData', profile)
app.setPath('crashDumps', profile)
app.commandLine.appendSwitch('disable-background-networking')
const fixture = esbuild.buildSync({ absWorkingDir: path.resolve(__dirname, '..'),
  entryPoints: ['tests/wallpaper-fixture.tsx'], jsx: 'automatic', bundle: true, outdir: profile, write: false }).outputFiles
const tsx = readFileSync(path.join(__dirname, '../../assets/web_plugins/dsh-shell-wallpaper.tsx'), 'utf8')
const bundle = 'const __PIX_H__ = globalThis.__PIX_SDK__.React.createElement;\n' +
  esbuild.transformSync(tsx, { loader: 'tsx', format: 'esm', jsxFactory: '__PIX_H__', jsxFragment: '__PIX_FRAG__' }).code
const image = (w, color) => nativeImage.createFromBitmap(Buffer.from(Array(w * w).fill(color).flat()), { width: w, height: w })
const oldImage = image(8, [0, 0, 255, 255]).toDataURL()
const upload = image(16, [0, 255, 0, 255]).toPNG().toString('base64')
const key = 'dsh_shell_wallpaper_v1'
let saved = { [key]: { enabled: true, imageUrl: oldImage, panelAlpha: .2, scrimAlpha: 0, opacity: 1 } }
const server = http.createServer((req, res) => {
  const route = req.url.split('?')[0]
  if (route === '/api/plugin-storage/dsh-shell-wallpaper') {
    res.setHeader('Content-Type', 'application/json')
    if (req.method === 'GET') return res.end(JSON.stringify({ data: saved }))
    let body = ''
    req.on('data', block => { body += block })
    req.on('end', () => {
      const update = JSON.parse(body)
      saved = { ...saved, [update.key]: update.value }
      res.end('{"ok":true}')
    })
    return
  }
  if (route === '/plugin.mjs') {
    res.setHeader('Content-Type', 'text/javascript')
    return res.end(bundle)
  }
  const asset = fixture.find(file => route === '/' + path.basename(file.path))
  if (asset) {
    res.setHeader('Content-Type', route.endsWith('.css') ? 'text/css' : 'text/javascript')
    return res.end(asset.contents)
  }
  res.setHeader('Content-Type', 'text/html; charset=utf-8')
  res.end('<!doctype html><meta charset=utf-8><link rel=stylesheet href=/wallpaper-fixture.css><div id=root></div><script src=/wallpaper-fixture.js></script>')
})

async function run() {
  await app.whenReady()
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  const win = new BrowserWindow({ width: 1080, height: 700, show: false,
    webPreferences: { sandbox: true, contextIsolation: true, backgroundThrottling: false } })
  const js = code => win.webContents.executeJavaScript(code)
  const click = sel => js(`document.querySelector(${JSON.stringify(sel)}).click()`)
  async function until(test, label = test) {
    for (let i = 0; i < 100; i++) {
      if (await (typeof test === 'string' ? js(test) : test())) return
      await new Promise(resolve => setTimeout(resolve, 25))
    }
    throw new Error(`Timed out: ${label}`)
  }
  const layer = '.pix-shell-wallpaper'
  try {
    await win.loadURL(`http://127.0.0.1:${server.address().port}`)
    await until(`document.querySelector('${layer} img')?.naturalWidth === 8`)
    assert.equal(await js(`!!document.querySelector('.right-sidebar')`), false, 'loaded without opening settings')
    // naturalWidth can be available before the compositor has painted the image.
    await until(async () => {
      const frame = await win.webContents.capturePage({ x: 420, y: 260, width: 1, height: 1 })
      const [blue, green, red] = frame.toBitmap()
      return red > 150 && green < 90 && blue < 90
    }, 'wallpaper visible under center pane')
    await click('#toggle-panel')
    await until(`!!document.querySelector('.right-tab svg')`)
    await js(`(() => {
      const dt = new DataTransfer()
      dt.items.add(new File([Uint8Array.from(atob(${JSON.stringify(upload)}), c => c.charCodeAt(0))], 'fixture.png', { type: 'image/png' }))
      const input = document.querySelector('input[type=file]')
      input.files = dt.files
      input.dispatchEvent(new Event('change', { bubbles: true }))
    })()`)
    await until(`document.querySelector('${layer} img')?.naturalWidth === 16`)
    await until(() => saved[key].imageUrl !== oldImage, 'saved the uploaded image')
    await click('#toggle-panel')
    assert.equal(await js(`!!document.querySelector('${layer}')`), true, 'panel close must not remove wallpaper')
    await click('#light')
    await until(`document.documentElement.dataset.theme === 'light'`)
    assert.ok(await js(`getComputedStyle(document.querySelector('.center-pane')).backgroundColor.includes('/ 0.2')`))
    await click('#toggle-plugin')
    await until(`!document.querySelector('${layer}') && !document.getElementById('root').hasAttribute('data-pix-shell-wallpaper')`)
    assert.equal(await js(`getComputedStyle(document.querySelector('.center-pane')).backgroundColor`), 'rgb(255, 255, 255)')
    await click('#toggle-plugin')
    await until(`document.querySelector('${layer} img')?.naturalWidth === 16`)
  } finally {
    win.destroy()
    server.close()
  }
}

const timer = setTimeout(() => { console.error('Wallpaper fixture timed out'); app.exit(1) }, 20_000)
run().then(() => { clearTimeout(timer); console.log('Wallpaper fixture passed'); app.exit(0) },
  err => { clearTimeout(timer); console.error(err); app.exit(1) })
