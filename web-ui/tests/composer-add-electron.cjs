const assert = require('node:assert/strict')
const http = require('node:http')
const path = require('node:path')
const electron = require('electron')
const { app, BrowserWindow, nativeImage } = electron
const { installScreenshotCapture } = require(path.resolve(__dirname, '../../desktop-electron/screenshot.cjs'))

const profile = process.env.PIX_ADD_FIXTURE_PROFILE
if (!profile) throw new Error('Run via composer-add.test.mjs')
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
  entryPoints: ['tests/composer-add-fixture.tsx'],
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
  if (req.url === '/api/attachments/preview') {
    res.setHeader('Content-Type', 'application/json')
    return res.end(JSON.stringify({
      kind: 'text',
      name: 'notes.py',
      path: 'C:\\workspace\\demo\\notes.py',
      size: 42,
      mime: 'text/x-python',
      content: 'print("preview ok")',
      truncated: false,
    }))
  }
  if (req.url?.startsWith('/api/composer/add-menu')) {
    res.setHeader('Content-Type', 'application/json')
    return res.end(JSON.stringify({
      caps: { text: true, image: true, pdf_native: true, audio_native: true, video_native: true },
      supports_image: true,
      has_vision_analyzer: false,
      badges: ['Vision ✓', 'PDF ✓', 'Audio ✓', 'Video ✓'],
      cap_summary: 'Vision ✓ · PDF ✓ · Audio ✓ · Video ✓',
      featured_skills: [
        { name: 'computer-use', title: 'Computer Use', description: 'Control Windows desktop apps and UI', icon: 'monitor' },
        { name: 'documents', title: 'Documents', description: 'Create and edit documents', icon: 'file-text' },
        { name: 'pdf', title: 'PDF', description: 'Read, create, and verify PDFs', icon: 'file-text' },
        { name: 'spreadsheets', title: 'Spreadsheets', description: 'Create and edit spreadsheets', icon: 'file-spreadsheet' },
        { name: 'presentations', title: 'Presentations', description: 'Create and edit presentations', icon: 'presentation' },
        { name: 'visualize', title: 'Visualize', description: 'Create visualizations and interactive tools', icon: 'bar-chart' },
        { name: 'imagegen', title: 'ImageGen', description: 'Generate or edit raster images', icon: 'palette' },
      ],
      local_skills: [
        { name: 'my-skill', title: 'my-skill', description: 'Custom workflow helper', icon: 'puzzle' },
      ],
    }))
  }
  const asset = outputFiles.find(file => req.url === '/' + path.basename(file.path))
  if (asset) {
    res.setHeader('Content-Type', path.extname(asset.path) === '.css' ? 'text/css' : 'text/javascript')
    return res.end(asset.contents)
  }
  res.setHeader('Content-Type', 'text/html; charset=utf-8')
  res.end('<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/composer-add-fixture.css"><div id="root"></div><script src="/composer-add-fixture.js" defer></script>')
})

function mockSource() {
  const width = 100, height = 80
  const pixels = Buffer.alloc(width * height * 4)
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) pixels.set([x, y, 143, 255], (y * width + x) * 4)
  return { display_id: '1', thumbnail: nativeImage.createFromBitmap(pixels, { width, height }) }
}

async function clickEl(win, query) {
  const pt = await win.webContents.executeJavaScript(`(() => {
    const r = document.querySelector(${JSON.stringify(query)}).getBoundingClientRect();
    return { x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2) };
  })()`)
  for (const type of ['mouseMove', 'mouseDown', 'mouseUp']) {
    win.webContents.sendInputEvent({ type, ...pt, button: 'left', clickCount: 1 })
  }
}

async function run() {
  await app.whenReady()
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  const origin = `http://127.0.0.1:${server.address().port}`
  const owner = new BrowserWindow({
    width: 680, height: 640, show: false,
    webPreferences: { preload: path.resolve(__dirname, '../../desktop-electron/preload.cjs'), sandbox: true, contextIsolation: true },
  })
  owner.setMenu(null)
  const dispose = installScreenshotCapture(() => owner, origin, {
    ...electron,
    screen: { getDisplayMatching: bounds => ({ id: 1, bounds }) },
    desktopCapturer: { getSources: async () => [mockSource()] },
  })
  const js = src => owner.webContents.executeJavaScript(src)
  try {
    await owner.loadURL(origin)
    owner.show()
    owner.focus()
    await until(() => owner.isFocused(), 'owner focus')
    await until(() => js('Boolean(document.querySelector(".pix-add-trigger"))'), 'trigger ready')

    // Open `+` popup and verify all ported items + local skill appear
    await clickEl(owner, '.pix-add-trigger')
    await until(() => js('Boolean(document.querySelector(".pix-add-popup"))'), 'popup open')
    await until(() => js('document.body.innerText.includes("my-skill")'), 'local skill loaded')
    const menuText = await js('document.querySelector(".pix-add-popup").innerText')
    for (const label of ['文件与多模态附件', '屏幕截图 (Screenshot)', '手绘草图 (Sketch)', '添加文件夹', '目标 (Goal)', '规划模式 (Plan mode)', 'Computer Use', 'PDF', 'my-skill']) {
      assert.ok(menuText.includes(label), `Missing menu item: ${label}`)
    }

    // Keyboard navigation: ArrowDown focuses Screenshot row, Escape closes
    owner.webContents.sendInputEvent({ type: 'keyDown', keyCode: 'Down' })
    await until(() => js('document.activeElement?.hasAttribute("data-pix-screenshot-trigger")'), 'ArrowDown to screenshot row')
    owner.webContents.sendInputEvent({ type: 'keyDown', keyCode: 'Escape' })
    await until(() => js('!document.querySelector(".pix-add-popup")'), 'Escape closed popup')

    // Trigger Screenshot from inside `+` popup using real trusted mouse click
    await clickEl(owner, '.pix-add-trigger')
    await until(() => js('Boolean(document.querySelector("[data-pix-screenshot-trigger]") && document.querySelector(".pix-add-popup")?.style.bottom)'), 'screenshot row visible')
    if (!owner.isFocused()) { owner.focus(); await until(() => owner.isFocused(), 'focus before screenshot click') }
    await clickEl(owner, '[data-pix-screenshot-trigger]')
    const findPicker = () => BrowserWindow.getAllWindows().find(w => w !== owner && w.isVisible() && w.isFocused())
    const picker = await until(findPicker, 'picker opened from + menu')
    await until(() => picker.webContents.executeJavaScript('document.getElementById("snapshot").complete && !document.getElementById("full").disabled'), 'snapshot ready')
    await clickEl(picker, '#full')
    await until(() => picker.webContents.executeJavaScript('!document.getElementById("attach").disabled'), 'full selected')
    await clickEl(picker, '#attach')
    await until(() => owner.isFocused(), 'owner focus restored')
    await until(() => js('Boolean(document.querySelector(".screenshot-draft img"))'), 'screenshot attached from + menu')

    // Click explicit preview button on screenshot draft -> lightbox opens with zoom controls
    await js('document.querySelector(".screenshot-preview-btn").click()')
    await until(() => js('Boolean(document.querySelector("dialog[open] .pix-attach-lightbox-img"))'), 'screenshot lightbox open')
    await js('document.querySelector("dialog[open] button[aria-label=\'放大\']").click()')
    await until(() => js('document.querySelector("dialog[open] .pix-attach-zoom-readout")?.textContent === "125%"'), 'screenshot zoomed to 125%')
    await js('document.querySelector("dialog[open] > header > button").click()')
    await until(() => js('!document.querySelector("dialog[open]")'), 'screenshot lightbox closed')

    // Open Sketch dialog from `+` popup, draw stroke, attach PNG
    await clickEl(owner, '.pix-add-trigger')
    await until(() => js('Boolean(document.querySelector(".pix-add-popup"))'), 'popup open for sketch')
    await js('Array.from(document.querySelectorAll(".pix-add-item")).find(b => b.textContent.includes("手绘草图")).click()')
    await until(() => js('Boolean(document.querySelector(".pix-sketch-canvas"))'), 'sketch canvas open')
    const box = await js('(() => { const r = document.querySelector(".pix-sketch-canvas").getBoundingClientRect(); return { x: Math.round(r.x + 40), y: Math.round(r.y + 40) }; })()')
    owner.webContents.sendInputEvent({ type: 'mouseMove', ...box })
    owner.webContents.sendInputEvent({ type: 'mouseDown', button: 'left', clickCount: 1, ...box })
    owner.webContents.sendInputEvent({ type: 'mouseMove', modifiers: ['leftButtonDown'], x: box.x + 80, y: box.y + 50 })
    owner.webContents.sendInputEvent({ type: 'mouseUp', button: 'left', clickCount: 1, x: box.x + 80, y: box.y + 50 })
    await clickEl(owner, '.pix-sketch-footer .dsw-btn-primary')
    await until(() => js('Boolean(document.querySelector(".pix-attach-img-card img"))'), 'sketch attached')

    // Click explicit preview button on attached image card -> lightbox opens
    await js('document.querySelector(".pix-attach-img-preview").click()')
    await until(() => js('Boolean(document.querySelector("dialog[open] .pix-attach-lightbox-img"))'), 'image attachment lightbox open')
    await js('document.querySelector("dialog[open] > header > button").click()')
    await until(() => js('!document.querySelector("dialog[open]")'), 'image attachment lightbox closed')

    // Attach non-image file and click explicit preview button -> file preview modal renders text content
    await clickEl(owner, '.pix-add-trigger')
    await until(() => js('Boolean(document.querySelector(".pix-add-popup"))'), 'popup open for file attach')
    await js('Array.from(document.querySelectorAll(".pix-add-item")).find(b => b.textContent.includes("文件与多模态附件")).click()')
    await until(() => js('Boolean(document.querySelector(".pix-attach-chip-preview"))'), 'file attachment chip with preview button')
    await js('document.querySelector(".pix-attach-chip-preview").click()')
    await until(() => js('document.querySelector("dialog[open] .pix-attach-text-pre")?.textContent.includes(\'print("preview ok")\')'), 'file content preview rendered')
    await js('document.querySelector("dialog[open] > header > button").click()')
    await until(() => js('!document.querySelector("dialog[open]")'), 'file preview dialog closed')

    // Goal -> Plan -> Skill prefix actions
    await clickEl(owner, '.pix-add-trigger')
    await until(() => js('Boolean(document.querySelector(".pix-add-popup"))'), 'popup open for goal')
    await js('Array.from(document.querySelectorAll(".pix-add-item")).find(b => b.querySelector(".pix-add-item-title")?.textContent === "目标 (Goal)").click()')
    assert.equal(await js('document.getElementById("prompt").value'), '$goal ')

    await clickEl(owner, '.pix-add-trigger')
    await until(() => js('Boolean(document.querySelector(".pix-add-popup"))'), 'popup open for plan')
    await js('Array.from(document.querySelectorAll(".pix-add-item")).find(b => b.querySelector(".pix-add-item-title")?.textContent === "规划模式 (Plan mode)").click()')
    assert.equal(await js('document.getElementById("prompt").value'), '$plan ')

    await clickEl(owner, '.pix-add-trigger')
    await until(() => js('Boolean(document.querySelector(".pix-add-popup"))'), 'popup open for skill')
    await js('Array.from(document.querySelectorAll(".pix-add-item")).find(b => b.querySelector(".pix-add-item-title")?.textContent === "PDF").click()')
    assert.equal(await js('document.getElementById("prompt").value'), '/pdf $plan ')
  } finally {
    dispose()
    if (!owner.isDestroyed()) owner.destroy()
  }
}

const timeout = setTimeout(() => { console.error('ComposerAdd fixture timed out'); app.exit(1) }, 22_000)
run().then(() => { clearTimeout(timeout); console.log('ComposerAdd fixture passed'); server.close(() => app.exit(0)) }, err => { clearTimeout(timeout); console.error(err); app.exit(1) })
