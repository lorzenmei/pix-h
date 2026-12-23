// Real source Electron windows, synthetic pixels and input, isolated Chromium profile.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const http = require('node:http')
const path = require('node:path')
const { spawnSync } = require('node:child_process')
const electron = require('electron')
const { app, BrowserWindow, nativeImage } = electron
const { installScreenshotCapture } = require('../screenshot.cjs')
const profile = process.env.PIX_SCREENSHOT_TEST_PROFILE
if (!profile) throw new Error('Run through screenshot.test.cjs for an isolated Chromium profile')
app.setName('Pix Screenshot Fixture')
app.commandLine.appendSwitch('disable-background-networking')
app.setPath('userData', profile)
app.setPath('sessionData', profile)
app.setPath('crashDumps', profile)
const timer = setTimeout(() => { console.error('Screenshot fixture timed out'); app.exit(1) }, 22_000)
const delay = ms => new Promise(resolve => setTimeout(resolve, ms))
async function until(read, label) {
  for (let i = 0; i < 80; i++) {
    const value = await read()
    if (value) return value
    await delay(50)
  }
  throw new Error(`Timed out: ${label}`)
}

const webRoot = path.resolve(__dirname, '../../web-ui')
const { outputFiles } = require(path.join(webRoot, 'node_modules/esbuild')).buildSync({
  absWorkingDir: webRoot, entryPoints: ['tests/screenshot-fixture.tsx'], bundle: true,
  jsx: 'automatic', outdir: profile, write: false,
})
const fixture = http.createServer((req, res) => {
  if (req.url === '/api/language') {
    res.setHeader('Content-Type', 'application/json')
    return res.end(JSON.stringify({ lang: 'en', dictionary: {} }))
  }
  const asset = outputFiles.find(file => req.url === '/' + path.basename(file.path))
  if (asset) {
    res.setHeader('Content-Type', path.extname(asset.path) === '.css' ? 'text/css' : 'text/javascript')
    return res.end(asset.contents)
  }
  res.setHeader('Content-Type', 'text/html; charset=utf-8')
  res.end('<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/screenshot-fixture.css">' +
    '<div id="root"></div><script src="/screenshot-fixture.js" defer></script>')
})

function mockSource() {
  const width = 100, height = 80
  const pixels = Buffer.alloc(width * height * 4)
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
    pixels.set([x, y, 143, 255], (y * width + x) * 4)
  }
  return { display_id: '1', thumbnail: nativeImage.createFromBitmap(pixels, { width, height }) }
}

async function click(window, query) {
  const bounds = await window.webContents.executeJavaScript(`(() => {
    const {x,y,width,height} = document.querySelector(${JSON.stringify(query)}).getBoundingClientRect();
    return {x: Math.round(x + width/2), y: Math.round(y + height/2)};
  })()`)
  for (const type of ['mouseMove', 'mouseDown', 'mouseUp']) {
    window.webContents.sendInputEvent({ type, ...bounds, button: 'left', clickCount: 1 })
  }
}

async function run() {
  await app.whenReady()
  await new Promise(resolve => fixture.listen(0, '127.0.0.1', resolve))
  const origin = `http://127.0.0.1:${fixture.address().port}`
  const owner = new BrowserWindow({ width: 640, height: 420, show: false, title: 'Pix Screenshot Fixture',
    webPreferences: { preload: path.resolve(__dirname, '../preload.cjs'), sandbox: true, contextIsolation: true } })
  owner.setMenu(null)
  // A second sandboxed renderer can name channels directly, but has no authority.
  const probePreload = path.join(profile, 'probe.cjs')
  fs.writeFileSync(probePreload, `const {contextBridge, ipcRenderer} = require('electron');
    contextBridge.exposeInMainWorld('probe', {
      open: () => ipcRenderer.invoke('pix:screenshot:open', 'en', 'light'),
      info: () => ipcRenderer.invoke('pix:screenshot:info'),
      frame: () => ipcRenderer.invoke('pix:screenshot:frame', 0),
      commit: () => ipcRenderer.send('pix:screenshot:commit', 0, [0,0,1,1]),
      cancel: () => ipcRenderer.send('pix:screenshot:cancel'),
    });`)
  const other = new BrowserWindow({ width: 400, height: 300, show: false,
    webPreferences: { preload: probePreload, sandbox: true, contextIsolation: true } })
  await other.loadURL(origin)
  const probe = script => other.webContents.executeJavaScript(script)
  let reads = 0
  const dispose = installScreenshotCapture(() => owner, origin, {
    ...electron,
    screen: { getDisplayMatching: bounds => ({ id: 1, bounds }) },
    desktopCapturer: { getSources: async options => {
      assert.deepEqual(options.types, ['screen'])
      reads++
      return [mockSource()]
    } },
  })
  try {
    await owner.loadURL(origin)
    owner.show()
    owner.focus()
    await until(() => owner.isFocused(), 'fixture focus')
    const js = source => owner.webContents.executeJavaScript(source)
    assert.equal(await probe('probe.open()'), null)
    assert.equal(await js('typeof pixDesktop.captureScreenshot'), 'function')
    assert.equal(await js('pixDesktop.captureScreenshot("en")'), null)
    await until(() => js('Boolean(document.querySelector("[data-pix-screenshot-trigger]"))'), 'React composer ready')
    await js('document.querySelector("[data-pix-screenshot-trigger]").click()')
    await delay(50)
    assert.equal(reads, 0)

    await click(owner, '[data-pix-screenshot-trigger]')
    const findPicker = () => BrowserWindow.getAllWindows().find(win => win !== owner && win.isVisible() && win.isFocused())
    const picker = await until(findPicker, 'picker after capture icon')
    const pickerJs = source => picker.webContents.executeJavaScript(source)
    await until(() => pickerJs('document.getElementById("snapshot").complete && !document.getElementById("full").disabled'), 'preview decoded')
    assert.equal(await pickerJs('document.documentElement.lang'), 'zh')
    assert.equal(await pickerJs('document.documentElement.dataset.theme'), 'dark')
    assert.equal(await probe('probe.info()'), null)
    assert.equal(await probe('probe.frame()'), null)
    await probe('probe.commit(); probe.cancel()')
    await pickerJs('pixScreenshotPicker.commit(0, [0, 0, 2, 1])')
    assert.equal(picker.isDestroyed(), false)
    assert.equal(reads, 1)
    const [from, to] = await pickerJs(`(() => {
      const {x,y,width,height} = document.getElementById('surface').getBoundingClientRect();
      return [0.25,0.75].map(t=>({x:Math.round(x+t*width),y:Math.round(y+t*height)}));
    })()`)
    picker.webContents.sendInputEvent({ type: 'mouseMove', ...from })
    picker.webContents.sendInputEvent({ type: 'mouseDown', button: 'left', clickCount: 1, ...from })
    picker.webContents.sendInputEvent({ type: 'mouseMove', modifiers: ['leftButtonDown'], ...to })
    picker.webContents.sendInputEvent({ type: 'mouseUp', button: 'left', clickCount: 1, ...to })
    await until(() => pickerJs('!document.getElementById("attach").disabled'), 'crop selection')
    await click(picker, '#attach')
    await until(() => owner.isFocused(), 'focus restored')
    const thumb = await until(() => js('document.querySelector(".screenshot-draft img")?.src'), 'draft thumbnail')
    // Serialization does not depend on pointer focus once a trusted crop is accepted.
    await js('document.getElementById("send").click()')
    const payload = JSON.parse(await until(() => js('document.getElementById("payload").textContent'), 'draft serialized'))
    assert.deepEqual(payload, { type: 'prompt', text: 'fixture prompt', images: [
      { type: 'image', mimeType: 'image/png', data: thumb.split(',')[1] },
    ] })
    const output = nativeImage.createFromBuffer(Buffer.from(payload.images[0].data, 'base64'))
    const { width, height } = output.getSize()
    assert.ok(Math.abs(width - 50) <= 2 && Math.abs(height - 40) <= 2)
    const [blue, green, red, alpha] = output.toBitmap()
    assert.ok(Math.abs(blue - 25) <= 1 && Math.abs(green - 20) <= 1 && red === 143 && alpha === 255)
    const python = process.env.PIX_TEST_PYTHON || 'python'
    const validation = spawnSync(python, ['-c', 'import json,sys; from src.server.prompt_attachments import validate_prompt_images; assert len(validate_prompt_images(json.load(sys.stdin))) == 1'], {
      cwd: path.resolve(__dirname, '../..'), encoding: 'utf-8',
      input: JSON.stringify(payload.images),
    })
    assert.equal(validation.status, 0, validation.stderr || String(validation.error))

    await js('document.querySelector(".screenshot-draft .screenshot-remove-btn").click()')
    await until(() => js('!document.querySelector(".screenshot-draft img")'), 'draft removed')
    await js('document.getElementById("preferences").click()')
    await until(() => js('document.documentElement.lang === "en"'), 'English locale applied')
    await js('document.getElementById("prompt").focus()')
    for (const type of ['keyDown', 'keyUp']) {
      owner.webContents.sendInputEvent({ type, keyCode: 'S', modifiers: ['control', 'alt'] })
    }
    const cancel = await until(findPicker, 'picker after Ctrl+Alt+S')
    await until(() => cancel.webContents.executeJavaScript('document.documentElement.lang === "en" && document.documentElement.dataset.theme === "light"'), 'picker locale and theme')
    cancel.webContents.sendInputEvent({ type: 'keyDown', keyCode: 'Escape' })
    await until(() => cancel.isDestroyed(), 'Escape canceled capture')
    assert.equal(await js('Boolean(document.querySelector(".screenshot-draft img"))'), false)
    assert.equal(reads, 2)
    assert.equal(BrowserWindow.getAllWindows().length, 2)
  } finally {
    dispose()
    if (!other.isDestroyed()) other.destroy()
    if (!owner.isDestroyed()) owner.destroy()
  }
}

run().then(() => {
  console.log('Screenshot fixture passed')
  clearTimeout(timer)
  fixture.close(() => app.exit(0))
}, err => {
  console.error(err)
  app.exit(1)
})
