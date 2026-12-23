/** Pix-styled borderless desktop completion toast (replaces Windows native Electron balloon).
 *  Mirrors Pix desktop's `TaskToastBanner` (src/ui/main_window.py): brand icon + green check,
 *  project/title summary, View button to focus & jump to the session, and auto-dismiss timer.
 */
const path = require('node:path')

const TOAST_WIDTH = 384
const TOAST_HEIGHT = 104
const TOAST_MARGIN = 16
const AUTO_HIDE_MS = 6500

function formatElapsed(elapsedMs, en) {
  if (typeof elapsedMs !== 'number' || !Number.isFinite(elapsedMs) || elapsedMs < 0) return ''
  const secs = elapsedMs / 1000
  const whole = Math.floor(secs)
  if (whole < 60) {
    const val = secs < 10 ? secs.toFixed(1).replace(/\.0$/, '') : String(whole)
    return en ? `Elapsed ${val}s` : `用时 ${val} 秒`
  }
  const m = Math.floor(whole / 60)
  const s = whole % 60
  return en ? `Elapsed ${m}m ${s}s` : `用时 ${m} 分 ${s} 秒`
}

function formatToastCopy(completion, lang) {
  const en = lang === 'en'
  const proj = typeof completion.projectName === 'string' ? completion.projectName.trim() : ''
  const title = typeof completion.title === 'string' ? completion.title.trim() : ''
  const heading = proj
    ? (en ? `Task completed · ${proj}` : `任务已完成 · ${proj}`)
    : (en ? 'Pix-H · Task completed' : 'Pix-H · 任务已完成')
  const sub = title || (en ? 'Click to open the conversation in Pix-H' : '点击在 Pix-H 中打开对话')
  const meta = formatElapsed(completion.elapsedMs, en)
  return {
    heading,
    sub,
    meta,
    viewLabel: en ? 'View' : '查看',
    closeLabel: en ? 'Dismiss' : '关闭',
    lang: en ? 'en' : 'zh',
  }
}

function createCompletionToast({ BrowserWindow, ipcMain, screen, onView, setTimeoutFn = setTimeout, clearTimeoutFn = clearTimeout }) {
  let toastWin = null
  let currentTarget = null
  let currentData = null
  let hideTimer = null
  let hovered = false
  let ready = false
  let disposed = false

  const clearTimer = () => {
    if (hideTimer !== null) {
      clearTimeoutFn(hideTimer)
      hideTimer = null
    }
  }

  const scheduleHide = () => {
    clearTimer()
    if (hovered || disposed) return
    hideTimer = setTimeoutFn(() => {
      hideTimer = null
      hide()
    }, AUTO_HIDE_MS)
    if (hideTimer && typeof hideTimer.unref === 'function') hideTimer.unref()
  }

  const hide = () => {
    clearTimer()
    currentTarget = null
    hovered = false
    if (toastWin && !toastWin.isDestroyed()) {
      try { toastWin.hide() } catch { /* ignore */ }
    }
  }

  const positionBottomRight = win => {
    try {
      const display = screen?.getPrimaryDisplay?.()
      const area = display?.workArea || { x: 0, y: 0, width: 1280, height: 720 }
      const x = Math.max(area.x, area.x + area.width - TOAST_WIDTH - TOAST_MARGIN)
      const y = Math.max(area.y, area.y + area.height - TOAST_HEIGHT - TOAST_MARGIN)
      if (typeof win.setPosition === 'function') win.setPosition(x, y, false)
    } catch { /* ignore positioning errors on headless displays */ }
  }

  const pushPayload = () => {
    if (!toastWin || toastWin.isDestroyed() || !currentData) return
    try { toastWin.webContents.send('pix:toast-data', currentData) } catch { /* ignore */ }
  }

  const fromToast = event => !!toastWin && !toastWin.isDestroyed() && event.sender === toastWin.webContents

  const onReady = event => {
    if (!fromToast(event)) return
    ready = true
    pushPayload()
    if (currentTarget && !disposed) {
      positionBottomRight(toastWin)
      try {
        if (typeof toastWin.showInactive === 'function') toastWin.showInactive()
        else toastWin.show()
      } catch { /* ignore */ }
      scheduleHide()
    }
  }

  const onAction = (event, act) => {
    if (!fromToast(event)) return
    const target = currentTarget
    hide()
    if (act === 'view' && target && typeof onView === 'function') {
      onView(target)
    }
  }

  const onHover = (event, active) => {
    if (!fromToast(event)) return
    hovered = Boolean(active)
    if (hovered) clearTimer()
    else if (currentTarget) scheduleHide()
  }

  ipcMain.on('pix:toast-ready', onReady)
  ipcMain.on('pix:toast-action', onAction)
  ipcMain.on('pix:toast-hover', onHover)

  function ensureWindow() {
    if (toastWin && !toastWin.isDestroyed()) return toastWin
    ready = false
    const win = new BrowserWindow({
      width: TOAST_WIDTH,
      height: TOAST_HEIGHT,
      frame: false,
      transparent: true,
      resizable: false,
      movable: false,
      minimizable: false,
      maximizable: false,
      fullscreenable: false,
      skipTaskbar: true,
      alwaysOnTop: true,
      focusable: false,
      show: false,
      hasShadow: false,
      webPreferences: {
        preload: path.join(__dirname, 'completion-toast-preload.cjs'),
        sandbox: true,
        contextIsolation: true,
        nodeIntegration: false,
        devTools: false,
      },
    })
    try { win.setMenu?.(null) } catch { /* ignore */ }
    try { win.setAlwaysOnTop?.(true, 'screen-saver') } catch { /* ignore */ }
    win.on('closed', () => {
      if (toastWin === win) {
        toastWin = null
        ready = false
      }
    })
    toastWin = win
    void win.loadFile(path.join(__dirname, 'completion-toast.html')).catch(() => {})
    return win
  }

  function show(completion, { lang = 'zh', theme = 'dark' } = {}) {
    if (disposed) return false
    currentTarget = { project: completion.project, sessionFile: completion.sessionFile }
    currentData = { ...formatToastCopy(completion, lang), theme: theme === 'light' ? 'light' : 'dark' }
    hovered = false
    const win = ensureWindow()
    if (ready) {
      pushPayload()
      positionBottomRight(win)
      try {
        if (typeof win.showInactive === 'function') win.showInactive()
        else win.show()
      } catch { /* ignore */ }
      scheduleHide()
    }
    return true
  }

  function setAppearance(theme) {
    if (!currentData) return
    currentData = { ...currentData, theme: theme === 'light' ? 'light' : 'dark' }
    if (ready) pushPayload()
  }

  function destroy() {
    if (disposed) return
    disposed = true
    clearTimer()
    currentTarget = null
    currentData = null
    ipcMain.removeListener('pix:toast-ready', onReady)
    ipcMain.removeListener('pix:toast-action', onAction)
    ipcMain.removeListener('pix:toast-hover', onHover)
    if (toastWin && !toastWin.isDestroyed()) {
      try { toastWin.destroy() } catch { /* ignore */ }
    }
    toastWin = null
  }

  return { show, hide, setAppearance, destroy }
}

module.exports = { createCompletionToast, formatToastCopy, formatElapsed }
