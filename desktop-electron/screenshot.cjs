const path = require('node:path')
const { pathToFileURL } = require('node:url')

// Keep in sync with ScreenshotButton.tsx and prompt_attachments.py.
// Capture at native physical display pixels with lossless PNG up to 15 MiB.
const MAX_EDGE = 8192
const MAX_PNG_BYTES = 15 * 1024 * 1024
const PREVIEW_BYTES = 24 * 1024 * 1024
const PICKER_TIMEOUT_MS = 120_000
const PICKER_FILE = path.join(__dirname, 'screenshot-picker.html')
const PICKER_URL = pathToFileURL(PICKER_FILE).href
const OPEN = 'pix:screenshot:open'
const INFO = 'pix:screenshot:info'
const FRAME = 'pix:screenshot:frame'
const COMMIT = 'pix:screenshot:commit'
const CANCEL = 'pix:screenshot:cancel'

function cropRectangle(rect, size) {
  if (!Array.isArray(rect) || rect.length !== 4 ||
      rect.some(n => !Number.isFinite(n) || n < 0 || n > 1)) return null
  const [left, top, right, bottom] = rect
  if (!(right > left && bottom > top)) return null
  const x = Math.floor(left * size.width)
  const y = Math.floor(top * size.height)
  return { x, y, width: Math.ceil(right * size.width) - x, height: Math.ceil(bottom * size.height) - y }
}

function boundedPng(image, maxBytes = MAX_PNG_BYTES) {
  if (image.isEmpty()) throw new Error('Empty screenshot')
  const original = image.getSize()
  const resize = factor => image.resize({
    width: Math.max(1, Math.floor(original.width * factor)),
    height: Math.max(1, Math.floor(original.height * factor)),
    quality: 'best',
  })
  let factor = Math.min(1, MAX_EDGE / Math.max(original.width, original.height))
  for (let attempt = 0; attempt < 8; attempt++) {
    const sample = factor < 1 ? resize(factor) : image
    const png = sample.toPNG()
    if (png.length && png.length <= maxBytes) return { png, ...sample.getSize() }
    factor *= Math.min(0.75, 0.93 * Math.sqrt(maxBytes / png.length))
  }
  throw new Error('Screenshot exceeded encoding budget')
}

function fromTopFrame(event, window) {
  if (!window || window.isDestroyed() || event.sender !== window.webContents) return false
  return Boolean(event.senderFrame && event.senderFrame === window.webContents.mainFrame)
}

function installScreenshotCapture(getWindow, expectedOrigin, electron = require('electron')) {
  if (process.platform !== 'win32') return () => {}
  const { app, BrowserWindow, desktopCapturer, ipcMain, screen } = electron
  let active = null

  function finish(state, value, restoreFocus = true) {
    if (active !== state) return
    active = null
    clearTimeout(state.timeout)
    state.owner.off('closed', state.cancel)
    state.owner.off('hide', state.cancel)
    state.owner.off('minimize', state.cancel)
    state.contents.off('did-start-loading', state.cancel)
    state.contents.off('render-process-gone', state.cancel)
    const { owner, picker } = state
    const wasFocused = picker && !picker.isDestroyed() && picker.isFocused()
    if (picker && !picker.isDestroyed()) picker.destroy()
    if (restoreFocus && wasFocused && !owner.isDestroyed() && owner.isVisible() && !owner.isMinimized()) owner.focus()
    state.sources = []
    state.resolve(value)
  }

  function pickerState(event) {
    const state = active
    return state && fromTopFrame(event, state.picker) && event.senderFrame.url === PICKER_URL ? state : null
  }

  async function openPicker(state) {
    const display = screen.getDisplayMatching(state.owner.getBounds())
    // Freeze the screen at exact physical display pixel dimensions (HiDPI/4K safe)
    // before creating the picker so screenshots keep original lossless sharpness.
    const displays = typeof screen.getAllDisplays === 'function' ? screen.getAllDisplays() : [display]
    const maxPhysW = Math.min(MAX_EDGE, Math.max(1920, ...displays.map(d =>
      Math.round(((d.size?.width || d.bounds?.width || 1920)) * (d.scaleFactor || 1)))))
    const maxPhysH = Math.min(MAX_EDGE, Math.max(1080, ...displays.map(d =>
      Math.round(((d.size?.height || d.bounds?.height || 1080)) * (d.scaleFactor || 1)))))
    const sources = await desktopCapturer.getSources({
      types: ['screen'], thumbnailSize: { width: maxPhysW, height: maxPhysH }, fetchWindowIcons: false,
    })
    if (active !== state) return
    state.sources = sources.filter(source => !source.thumbnail.isEmpty())
    if (!state.sources.length) throw new Error('No screenshots available')
    state.selected = Math.max(0, state.sources.findIndex(source => source.display_id === String(display.id)))

    const picker = new BrowserWindow({
      ...display.bounds, show: false, frame: false, movable: false, resizable: false,
      fullscreenable: false, skipTaskbar: true, alwaysOnTop: true, hasShadow: false,
      backgroundColor: '#101214', autoHideMenuBar: true,
      webPreferences: {
        preload: path.join(__dirname, 'screenshot-picker-preload.cjs'),
        sandbox: true, contextIsolation: true, nodeIntegration: false, devTools: false,
      },
    })
    state.picker = picker
    picker.setMenu(null)
    picker.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
    picker.webContents.on('will-navigate', event => event.preventDefault())
    picker.webContents.on('render-process-gone', () => finish(state, { error: 'unavailable' }))
    picker.webContents.on('before-input-event', (event, input) => {
      if (input.type === 'keyDown' && input.key === 'Escape') {
        event.preventDefault()
        finish(state, null)
      }
    })
    picker.on('closed', () => finish(state, null))
    await picker.loadFile(PICKER_FILE)
    if (active !== state) return
    // Don't surface a screenshot or steal focus after an intervening app switch.
    if (!state.owner.isFocused()) return finish(state, null)
    picker.show()
  }

  ipcMain.handle(OPEN, (event, language, theme) => {
    const owner = getWindow()
    if (active || !fromTopFrame(event, owner) || !owner.isVisible() || !owner.isFocused() ||
        !event.senderFrame.url.startsWith(`${expectedOrigin}/`)) return null
    return new Promise(resolve => {
      const state = { owner, contents: owner.webContents, language: language === 'en' ? 'en' : 'zh',
        theme: theme === 'light' ? 'light' : 'dark', sources: [], selected: 0, picker: null, resolve }
      active = state
      state.cancel = () => finish(state, null, false)
      owner.once('closed', state.cancel)
      owner.once('hide', state.cancel)
      owner.once('minimize', state.cancel)
      state.contents.once('did-start-loading', state.cancel)
      state.contents.once('render-process-gone', state.cancel)
      state.timeout = setTimeout(() => finish(state, null), PICKER_TIMEOUT_MS)
      void openPicker(state).catch(() => finish(state, { error: 'unavailable' }))
    })
  })
  ipcMain.handle(INFO, event => {
    const state = pickerState(event)
    return state ? { count: state.sources.length, selected: state.selected, language: state.language, theme: state.theme } : null
  })
  ipcMain.handle(FRAME, (event, index) => {
    const state = pickerState(event)
    if (!state || !Number.isInteger(index) || !state.sources[index]) return null
    try {
      const image = state.sources[index].thumbnail
      const { png } = boundedPng(image, PREVIEW_BYTES)
      return { url: `data:image/png;base64,${png.toString('base64')}`, ...image.getSize() }
    } catch {
      finish(state, { error: 'unavailable' })
      return null
    }
  })
  const commitPicker = (event, index, rect) => {
    const state = pickerState(event)
    if (!state || !state.picker.isFocused() || !Number.isInteger(index) || !state.sources[index]) return
    const image = state.sources[index].thumbnail
    const crop = cropRectangle(rect, image.getSize())
    if (!crop) return
    try {
      const { png, width, height } = boundedPng(image.crop(crop))
      finish(state, { mimeType: 'image/png', data: png.toString('base64'), width, height })
    } catch {
      finish(state, { error: 'unavailable' })
    }
  }
  ipcMain.on(COMMIT, commitPicker)
  const cancelPicker = event => {
    const state = pickerState(event)
    if (state) finish(state, null)
  }
  ipcMain.on(CANCEL, cancelPicker)

  let disposed = false
  function dispose() {
    if (disposed) return
    disposed = true
    app.off('will-quit', dispose)
    if (active) finish(active, null, false)
    for (const channel of [OPEN, INFO, FRAME]) ipcMain.removeHandler(channel)
    ipcMain.removeListener(COMMIT, commitPicker)
    ipcMain.removeListener(CANCEL, cancelPicker)
  }
  app.once('will-quit', dispose)
  return dispose
}

module.exports = { installScreenshotCapture, boundedPng, cropRectangle, MAX_EDGE, MAX_PNG_BYTES }
