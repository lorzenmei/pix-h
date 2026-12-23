const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const fs = require('node:fs')
const path = require('node:path')
const { test } = require('node:test')
const { compileFunction } = require('node:vm')

const dir = path.join(__dirname, '..')
const origin = 'http://127.0.0.1:8234'
const channel = 'pix:notify-completion'
const completion = { id: 'turn-1', project: '__projectless__', sessionFile: 'C:\\private\\会话.jsonl' }

async function boot({ platform = 'win32', trayAvailable = true, packaged = false } = {}) {
  const resourcesPath = path.join(dir, 'test-resources')
  const backendDir = path.join(resourcesPath, 'backend')
  const windows = []
  const balloons = []
  const calls = []
  const trayCalls = []
  const toastUpdates = []
  const ipcMain = Object.assign(new EventEmitter(), { handle() {}, removeHandler() {} })
  const app = Object.assign(new EventEmitter(), {
    commandLine: { appendSwitch() {} }, requestSingleInstanceLock: () => true,
    whenReady: async () => {}, quit() { calls.push('quit') },
    setAppUserModelId(id) { calls.push(['aumid', id]) },
    setName(name) { calls.push(['app-name', name]) },
    getVersion: () => '0.0.0', getAppPath: () => dir, setBadgeCount(n) { calls.push(['badge', n]) },
    getPath: name => path.join(dir, name === 'exe' ? 'Pix-H.exe' : name),
    isPackaged: packaged,
  })
  const nativeImage = {
    createFromPath: p => ({
      path: p, isEmpty: () => false, getSize: () => ({ width: 256, height: 256 }),
      resize: ({ width, height }) => ({ isEmpty: () => false, getSize: () => ({ width, height }), toBitmap: () => Buffer.alloc(width * height * 4, 255) }),
      toBitmap: () => Buffer.alloc(256 * 256 * 4, 255),
    }),
    createFromBitmap: (bmp, size) => ({ isEmpty: () => false, getSize: () => size, toBitmap: () => bmp }),
  }
  const screen = {
    getPrimaryDisplay: () => ({ workArea: { x: 0, y: 0, width: 1920, height: 1040 } }),
  }
  class BrowserWindow extends EventEmitter {
    constructor(opts = {}) {
      super()
      this.opts = opts
      windows.push(this)
      this.webContents = Object.assign(new EventEmitter(), {
        mainFrame: { url: '' }, setWindowOpenHandler() {}, isDestroyed: () => !!this.destroyed,
        send: (...args) => {
          if (args[0] === 'pix:toast-data') toastUpdates.push(args[1])
          else calls.push(args)
        },
      })
    }
    setMenu() {}
    setMenuBarVisibility() {}
    setAlwaysOnTop() {}
    setPosition(x, y) { this.pos = [x, y] }
    setTitleBarOverlay() {}
    setIcon(img) { calls.push(['win-icon', img]) }
    setOverlayIcon(img, desc) { calls.push(['overlay-icon', img, desc]) }
    async loadFile(filePath) {
      this.loadedFile = filePath
      if (path.basename(filePath) === 'completion-toast.html') {
        queueMicrotask(() => ipcMain.emit('pix:toast-ready', { sender: this.webContents }))
      }
    }
    async loadURL(url) { this.webContents.mainFrame.url = `${url}/` }
    isDestroyed() { return !!this.destroyed }
    isVisible() { return !!this.visible }
    isFocused() { return !!this.focused }
    isMinimized() { return !!this.minimized }
    show() { this.visible = true; calls.push('show') }
    showInactive() { this.visible = true; calls.push('toast-show') }
    hide() { this.visible = this.focused = false }
    restore() { this.minimized = false; calls.push('restore') }
    focus() { this.focused = true; calls.push('focus') }
    destroy() { this.destroyed = true; this.emit('closed') }
  }
  let tray
  class Tray extends EventEmitter {
    constructor() {
      super()
      if (!trayAvailable) throw new Error('No tray')
      tray = this
    }
    displayBalloon(options) { balloons.push(options) }
    removeBalloon() { calls.push('removeBalloon') }
    setToolTip(text) { trayCalls.push(['tooltip', text]) }
    setImage(img) { trayCalls.push(['tray-image', img]) }
    setContextMenu(items) { trayCalls.push(['tray-menu', items.map(item => item.label)]) }
  }
  const mocks = {
    electron: {
      app, BrowserWindow, screen, Menu: { setApplicationMenu() {}, buildFromTemplate: x => x }, Tray, ipcMain, nativeImage,
      nativeTheme: {}, powerMonitor: new EventEmitter(), shell: { openPath() { assert.fail('Completion must never invoke the shell') } },
      dialog: { showErrorBox(...args) { assert.fail(args.join(' ')) } },
    },
    './screenshot.cjs': { installScreenshotCapture() {} },
    'node:fs': {
      ...fs,
      existsSync: p => packaged && p === backendDir || fs.existsSync(p),
      readdirSync: p => packaged && p === backendDir ? ['pix_web_Vtest.exe'] : fs.readdirSync(p),
    },
    'node:child_process': {
      spawn() {
        const stdout = new EventEmitter()
        queueMicrotask(() => stdout.emit('data', `PIX_WEB_URL=${origin}\n`))
        return Object.assign(new EventEmitter(), { stdout, stderr: new EventEmitter() })
      },
    },
  }
  const load = compileFunction(fs.readFileSync(path.join(dir, 'main.cjs'), 'utf8'),
    ['require', 'process', '__dirname', 'setTimeout', 'clearTimeout'], { filename: 'main.cjs' })
  load(id => mocks[id] ?? require(id.startsWith('.') ? path.join(dir, id) : id),
    { platform, env: {}, resourcesPath }, dir, () => 1, () => {})
  await new Promise(setImmediate)
  const win = windows[1]
  const event = { sender: win.webContents, senderFrame: win.webContents.mainFrame }
  const notify = (payload = completion, sender = event) => ipcMain.emit(channel, sender, payload)
  const toastWindow = () => windows.find(w => w.loadedFile?.endsWith('completion-toast.html'))
  return { app, balloons, calls, event, ipcMain, notify, resourcesPath, toastUpdates, toastWindow, tray, trayCalls, win, windows }
}

test('packaged onefile app uses Pix-H branding in Windows metadata, the main window and the tray', async () => {
  const { calls, resourcesPath, trayCalls, windows } = await boot({ packaged: true })
  const { build } = require('../package.json')
  assert.equal(build.productName, 'Pix-H')
  assert.ok(calls.some(call => call[0] === 'app-name' && call[1] === build.productName))
  assert.match(windows[1].opts.title, /^Pix-H(?: V|$)/)
  assert.match(trayCalls.filter(call => call[0] === 'tooltip').at(-1)[1], /^Pix-H(?: V|$)/)
  assert.ok(trayCalls.find(call => call[0] === 'tray-menu')?.[1].includes('彻底退出 Pix-H'))
  const icon = path.join(resourcesPath, 'branding', 'pix.png')
  assert.equal(windows[0].opts.icon.path, icon)
  assert.equal(windows[1].opts.icon.path, icon)
  assert.equal(trayCalls.find(call => call[0] === 'tray-image')?.[1].path, icon)
})

test('completion requires the Pix main frame, exact bounded payload and uses Pix borderless toast (never Electron balloon)', async () => {
  const { notify, event, balloons, calls, toastUpdates, toastWindow } = await boot()
  assert.ok(calls.some(c => Array.isArray(c) && c[0] === 'aumid' && c[1] === 'com.pix.desktop'), 'sets Windows AppUserModelId')

  notify(completion, { ...event, sender: {} })
  notify(completion, { ...event, senderFrame: { url: origin + '/' } })
  event.senderFrame.url = origin + '0/'
  notify()
  event.senderFrame.url = origin + '/'
  for (const payload of [null, [completion], Object.assign(Object.create({}), completion),
    { ...completion, answer: 'must not cross the boundary' }, { ...completion, id: 1 },
    { project: completion.project, sessionFile: completion.sessionFile },
    { ...completion, get id() { assert.fail('IPC validation must not invoke accessors') } },
    { ...completion, id: 'x'.repeat(513) }, { ...completion, project: 'x'.repeat(4097) },
    { ...completion, project: '  ' }, { ...completion, project: 'a\0b' },
    { ...completion, title: 'bad\nline' }, { ...completion, elapsedMs: -5 },
    ...['temp.jsonl', 'C:temp.jsonl', '\\drive-relative.jsonl', 'C:\\temp.txt', 'C:\\temp.jsonl\0',
      'C:\\temp.jsonl#fragment', `C:\\${'x'.repeat(4096)}.jsonl`].map(sessionFile => ({ ...completion, sessionFile })),
  ]) notify(payload)
  await new Promise(setImmediate)
  assert.equal(toastUpdates.length, 0)
  assert.equal(balloons.length, 0)

  notify({ ...completion, projectName: 'pix-h', title: '优化通知弹窗', elapsedMs: 12400 })
  await new Promise(setImmediate)
  assert.equal(balloons.length, 0, 'must never invoke Windows generic Electron balloon')
  assert.equal(toastUpdates.length, 1)
  assert.equal(toastUpdates[0].heading, '任务已完成 · pix-h')
  assert.equal(toastUpdates[0].sub, '优化通知弹窗')
  assert.equal(toastUpdates[0].meta, '用时 12 秒')
  assert.equal(toastUpdates[0].theme, 'dark')
  assert.equal(toastWindow().opts.focusable, false)
  assert.equal(toastWindow().opts.frame, false)
  assert.equal(toastWindow().opts.skipTaskbar, true)
})

test('focused window suppresses popup; clicking View restores and opens the latest completion once', async () => {
  const { app, calls, event, ipcMain, notify, toastUpdates, toastWindow, win } = await boot()
  ipcMain.emit('pix:language', event, 'en')
  ipcMain.emit('pix:appearance', event, 'light')
  app.emit('second-instance')
  calls.length = 0

  // Focused window suppresses completion popup.
  notify()
  await new Promise(setImmediate)
  assert.equal(toastUpdates.length, 0)

  let prevented = false
  win.emit('close', { preventDefault() { prevented = true } })
  assert.ok(prevented && !win.isVisible())
  notify() // Replays of a foreground completion are still duplicates.
  await new Promise(setImmediate)
  assert.equal(toastUpdates.length, 0)

  notify({ ...completion, id: 'turn-2', projectName: 'pix-h', title: 'First task', elapsedMs: 3200 })
  await new Promise(setImmediate)
  assert.equal(toastUpdates.length, 1)
  assert.equal(toastUpdates[0].heading, 'Task completed · pix-h')
  assert.equal(toastUpdates[0].theme, 'light')

  const last = { project: 'D:\\private-project', sessionFile: 'D:\\private\\recent.JSONL' }
  win.visible = true
  win.minimized = true
  notify({ id: 'turn-3', ...last })
  notify({ id: 'turn-3', ...last })
  assert.equal(toastUpdates.length, 2)
  assert.equal(toastUpdates[1].heading, 'Pix-H · Task completed')
  assert.equal(toastUpdates[1].sub, 'Click to open the conversation in Pix-H')

  calls.length = 0
  const tw = toastWindow()
  ipcMain.emit('pix:toast-action', { sender: tw.webContents }, 'view')
  ipcMain.emit('pix:toast-action', { sender: tw.webContents }, 'view')
  assert.deepEqual(calls, ['restore', 'show', 'focus', ['pix:command', 'open-task-completion', last]])
})

test('dismissed and foreign-page clicks are inert; closing main window disposes toast listeners', async () => {
  const { calls, event, ipcMain, notify, toastWindow, win } = await boot()
  win.visible = true
  notify()
  await new Promise(setImmediate)
  const tw = toastWindow()
  calls.length = 0

  ipcMain.emit('pix:toast-action', { sender: tw.webContents }, 'dismiss')
  ipcMain.emit('pix:toast-action', { sender: tw.webContents }, 'view')
  assert.deepEqual(calls, [])

  notify({ ...completion, id: 'turn-2' })
  calls.length = 0
  event.senderFrame.url = 'https://another.example/'
  ipcMain.emit('pix:toast-action', { sender: tw.webContents }, 'view')
  assert.deepEqual(calls, [])

  win.destroy()
  assert.equal(ipcMain.listenerCount(channel), 0)
  assert.equal(ipcMain.listenerCount('pix:toast-action'), 0)
  assert.equal(tw.isDestroyed(), true)
})

test('native completion popup is optional in preload on non-Windows platforms', async () => {
  const loadPreload = platform => {
    let exposed
    const sent = []
    compileFunction(fs.readFileSync(path.join(dir, 'preload.cjs'), 'utf8'), ['require', 'process', 'window'])(
      () => ({
        contextBridge: { exposeInMainWorld(_name, api) { exposed = api } },
        ipcRenderer: { send: (...args) => sent.push(args) },
      }), { platform }, { addEventListener() {} })
    return { exposed, sent }
  }
  const windows = loadPreload('win32')
  windows.exposed.notifyCompletion(completion)
  assert.deepEqual(windows.sent, [[channel, completion]])
  assert.equal(loadPreload('linux').exposed.notifyCompletion, undefined)
  const { notify, toastUpdates, ipcMain } = await boot({ platform: 'linux' })
  notify()
  assert.equal(ipcMain.listenerCount(channel), 0)
  assert.equal(toastUpdates.length, 0)
})

test('unread count from the Pix frame badges the tray icon + tooltip with no extra overlay icon and rejects bad input', async () => {
  const { calls, event, ipcMain, trayCalls } = await boot()
  const send = (n, sender = event) => ipcMain.emit('pix:unread-count', sender, n)
  send(3, { ...event, senderFrame: { url: 'http://evil/' } })
  for (const bad of [-1, 1000, 2.5, '4', null, { valueOf() { assert.fail('must not coerce') } }]) send(bad)
  const baseImages = trayCalls.filter(c => c[0] === 'tray-image').length
  assert.ok(calls.every(c => !Array.isArray(c) || c[0] !== 'badge'), 'no setBadgeCount before a valid count')
  assert.ok(trayCalls.filter(c => c[0] === 'tooltip').every(c => !c[1].includes('未读')), 'no unread suffix before a valid count')

  send(3)
  const images = trayCalls.filter(c => c[0] === 'tray-image').slice(baseImages)
  assert.equal(images.length, 1, 'setImage called once per change')
  assert.equal(images[0][1].getSize().width, 32, 'tray uses the 32px representation')
  assert.ok(trayCalls.some(c => c[0] === 'tooltip' && c[1].endsWith(' · 3 条未读') && !c[1].includes('·  ·')), 'tooltip carries clean unread count')
  assert.ok(calls.some(c => Array.isArray(c) && c[0] === 'badge' && c[1] === 3), 'app.setBadgeCount(3)')
  assert.ok(calls.filter(c => Array.isArray(c) && c[0] === 'overlay-icon').every(c => c[1] === null), 'never sets an extra taskbar overlay icon')

  send(3)
  assert.equal(trayCalls.filter(c => c[0] === 'tray-image').length, baseImages + 1, 'unchanged count is a no-op')
  send(12)
  assert.ok(trayCalls.some(c => c[0] === 'tooltip' && c[1].endsWith(' · 12 条未读')))
  // Verify the top-right unread indicator is a pure solid red dot (#ef4444) with no digits inside.
  const { badgeGeometry } = require(path.join(dir, 'tray_badge.cjs'))
  const { cx, cy, r } = badgeGeometry(32)
  const imgDot = trayCalls.filter(c => c[0] === 'tray-image').at(-1)[1]
  const bmp = imgDot.toBitmap()
  let redPixels = 0
  let nonRedInsideDot = 0
  for (let y = 0; y < 32; y++) for (let x = 0; x < 32; x++) {
    if ((x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2 > (r - 1) ** 2) continue
    const i = (y * 32 + x) * 4
    if (bmp[i + 2] > 200 && bmp[i + 1] < 90 && bmp[i] < 90 && bmp[i + 3] === 255) redPixels++
    else nonRedInsideDot++
  }
  assert.ok(redPixels > 30, `expected solid red dot pixels, got ${redPixels}`)
  assert.equal(nonRedInsideDot, 0, 'red dot interior must be pure red with no white digits or markings')

  send(0)
  const last = trayCalls.filter(c => c[0] === 'tray-image').at(-1)
  assert.equal(last[1].getSize().width, 256, '0 unread restores the base icon')
  assert.ok(!trayCalls.filter(c => c[0] === 'tooltip').at(-1)[1].includes('未读'), 'no unread suffix at 0')
  assert.ok(!trayCalls.filter(c => c[0] === 'tooltip').at(-1)[1].trim().endsWith('·'), 'no dangling separator at 0')
})
