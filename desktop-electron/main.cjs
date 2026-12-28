const { app, BrowserWindow, clipboard, shell, dialog, Menu, Tray, ipcMain, nativeTheme, nativeImage, powerMonitor, screen } = require('electron')
const { execFileSync, spawn } = require('node:child_process')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { fileURLToPath } = require('node:url')
const { installScreenshotCapture } = require('./screenshot.cjs')
const { readClipboardAttachment } = require('./clipboard_paste.cjs')
const { badgedNativeImage } = require('./tray_badge.cjs')
const { createCompletionToast } = require('./completion_toast.cjs')
const { installMigrationDownload } = require('./migration_download.cjs')
const { installSummaryExport, summaryExportDirectory } = require('./summary_export.cjs')

const APP_NAME = 'Pix-H'

// Keep the package name and app ID stable; change only the displayed name.
app.setName(APP_NAME)

if (process.platform === 'win32' && typeof app.setAppUserModelId === 'function') {
  app.setAppUserModelId('com.pix.desktop')
}

let backendProc = null
let backendOrigin = ''
let backendHomeUrl = ''
let mainWin = null
let gitWin = null

async function openExternalUrl(rawUrl) {
  if (typeof rawUrl !== 'string') return false
  const clean = rawUrl.trim()
  if (!clean || /[\x00-\x1f\x7f]/.test(clean) || !/^(?:https?:\/\/|mailto:)/i.test(clean)) return false
  try {
    await shell.openExternal(clean)
    return true
  } catch {
    if (process.platform === 'win32') {
      try {
        const child = spawn('rundll32.exe', ['url.dll,FileProtocolHandler', clean], { windowsHide: true, detached: true, stdio: 'ignore' })
        child.unref()
        return true
      } catch { /* ignore */ }
    }
    return false
  }
}

function localPathFromUrl(rawUrl) {
  if (typeof rawUrl !== 'string') return ''
  const clean = rawUrl.trim()
  if (!clean) return ''
  if (/^file:\/\//i.test(clean)) {
    try { return fileURLToPath(clean.split('#', 1)[0]) } catch { return '' }
  }
  if (/^[A-Za-z]:[\\/]/.test(clean) || /^\\\\/.test(clean)) return clean
  return ''
}

/** Reveal a local path instead of letting the renderer navigate to file:// (or launch an exe). */
async function revealLocalUrl(rawUrl) {
  const target = localPathFromUrl(rawUrl)
  if (!target) return false
  try {
    if (!fs.existsSync(target)) return false
    if (fs.statSync(target).isDirectory()) {
      const err = await shell.openPath(target)
      return err === ''
    }
    shell.showItemInFolder(target)
    return true
  } catch {
    return false
  }
}

function isAllowedAppUrl(targetUrl, origin = backendOrigin) {
  if (typeof targetUrl !== 'string' || !targetUrl) return true
  if (/^(?:about:|data:|blob:)/i.test(targetUrl)) return true
  if (!origin) return /^http:\/\/(?:127\.0\.0\.1|localhost)(?::\d+)?(?:\/|$)/i.test(targetUrl)
  return targetUrl === origin || targetUrl.startsWith(origin + '/')
}
let splashWin = null
let tray = null
let quitting = false
let PIX_VERSION = ''
let unreadCount = 0
let currentTheme = 'dark'
let baseIconImage
let badgedIcon = null     // { bySize } for the current unreadCount

function getBaseIconImage() {
  if (baseIconImage !== undefined) return baseIconImage
  // Electron owns its window/tray branding. A onefile backend has no _internal/assets folder.
  const png = app.isPackaged
    ? path.join(process.resourcesPath, 'branding', 'pix.png')
    : path.resolve(__dirname, '..', 'assets', 'pix.png')
  const image = nativeImage.createFromPath(png)
  return (baseIconImage = image.isEmpty() ? null : image)
}

/** Port of Pix `_sync_taskbar_badge`: window icon and tray icon carry only the unread count badge (no extra overlay icon). */
function applyUnreadBadge() {
  const base = getBaseIconImage()
  if (!base || base.isEmpty()) return
  badgedIcon = badgedNativeImage(nativeImage, base, unreadCount).bySize
  const pick = sz => (badgedIcon && badgedIcon[sz]) || base
  if (mainWin && !mainWin.isDestroyed()) {
    try { mainWin.setIcon(pick(256)) } catch { /* window may be closing */ }
    try { mainWin.setOverlayIcon?.(null, '') } catch { /* overlay is optional */ }
  }
  try { app.setBadgeCount(unreadCount) } catch { /* macOS/Linux only; no-op on Windows */ }
  setTray()
}

function restoreWindow() {
  if (!mainWin) {
    if (splashWin && !splashWin.isDestroyed()) {
      splashWin.show()
      splashWin.focus()
    }
    return
  }
  if (mainWin.isMinimized()) mainWin.restore()
  mainWin.show()
  mainWin.focus()
}

function closeSplash() {
  if (splashWin && !splashWin.isDestroyed()) {
    splashWin.destroy()
  }
  splashWin = null
}

function createSplashWindow() {
  const win = new BrowserWindow({
    width: 420,
    height: 250,
    frame: false,
    transparent: false,
    resizable: false,
    movable: true,
    center: true,
    show: false,
    backgroundColor: '#15181e',
    icon: getBaseIconImage() || undefined,
    webPreferences: {
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
      devTools: false,
    },
  })
  win.setMenu(null)
  win.once('ready-to-show', () => {
    if (!win.isDestroyed() && !mainWin?.isVisible()) win.show()
  })
  win.on('closed', () => {
    if (splashWin === win) splashWin = null
  })
  splashWin = win
  void win.loadFile(path.join(__dirname, 'splash.html')).catch(() => {})
  return win
}

const WINDOW_CHROME = {
  dark: { color: '#15181e', symbolColor: '#eceff4', height: 36 },
  light: { color: '#f7f8fa', symbolColor: '#101828', height: 36 },
}

const COMPLETION_ALLOWED_KEYS = new Set(['id', 'project', 'sessionFile', 'projectName', 'title', 'elapsedMs'])

function parseTaskCompletion(value) {
  if (!value || typeof value !== 'object' || Object.getPrototypeOf(value) !== Object.prototype) return null
  const fields = Object.getOwnPropertyDescriptors(value)
  const keys = Reflect.ownKeys(fields)
  if (keys.length < 3 || keys.length > COMPLETION_ALLOWED_KEYS.size) return null
  for (const k of keys) {
    if (typeof k !== 'string' || !COMPLETION_ALLOWED_KEYS.has(k) || !('value' in fields[k])) return null
  }
  const id = fields.id?.value
  const project = fields.project?.value
  const sessionFile = fields.sessionFile?.value
  const validText = (text, max) => typeof text === 'string' && text.length <= max &&
    text.trim().length > 0 && !/[\x00-\x1f\x7f]/.test(text)
  if (!validText(id, 512) || !validText(project, 4096) || !validText(sessionFile, 4096)) return null
  const file = path.win32.parse(sessionFile)
  if (!path.win32.isAbsolute(sessionFile) || file.root.length < 2 || file.ext.toLowerCase() !== '.jsonl') return null
  const out = { id, project, sessionFile }
  if ('projectName' in fields) {
    const pn = fields.projectName.value
    if (typeof pn !== 'string' || pn.length > 160 || /[\x00-\x1f\x7f]/.test(pn)) return null
    out.projectName = pn
  }
  if ('title' in fields) {
    const t = fields.title.value
    if (typeof t !== 'string' || t.length > 200 || /[\x00-\x1f\x7f]/.test(t)) return null
    out.title = t
  }
  if ('elapsedMs' in fields) {
    const ms = fields.elapsedMs.value
    if (typeof ms !== 'number' || !Number.isFinite(ms) || ms < 0) return null
    out.elapsedMs = ms
  }
  return out
}

function installWindowControls(window, backendUrl) {
  const origin = new URL(backendUrl).origin
  const isPixUrl = url => typeof url === 'string' && (url === origin || url.startsWith(origin + '/'))
  function fromPix(event) {
    return event.sender === window.webContents && event.senderFrame === window.webContents.mainFrame &&
      isPixUrl(event.senderFrame?.url)
  }
  if (process.platform === 'win32') {
    require('./workstation.cjs').installWorkstation({ window, ipcMain, dialog, fromPix, findBackendCommand })
  }
  installMigrationDownload({
    window, ipcMain, fromPix, isPixUrl, origin,
    downloadsPath: () => {
      try { return app.getPath('downloads') } catch { return path.join(os.homedir(), 'Downloads') }
    },
    reveal: file => shell.showItemInFolder(file),
  })
  installSummaryExport({
    window, ipcMain, dialog, fromPix, language: () => trayLanguage,
    directory: summaryExportDirectory({
      isPackaged: app.isPackaged, portableDir: process.env.PORTABLE_EXECUTABLE_DIR, exePath: app.getPath('exe'),
    }),
  })
  const icon = getBaseIconImage()
  if (!tray && icon) {
    try { tray = new Tray(icon); tray.on('click', restoreWindow) } catch { /* Tray is optional. */ }
  }
  setTray()
  const language = (event, lang) => {
    if (fromPix(event) && (lang === 'en' || lang === 'zh')) setTray(lang)
  }

  // Pix-styled borderless desktop toast (replaces Windows generic "Electron" balloon popup).
  const completionToast = process.platform === 'win32'
    ? createCompletionToast({
      BrowserWindow,
      ipcMain,
      screen,
      onView(target) {
        if (quitting || mainWin !== window || window.isDestroyed()) return
        const contents = window.webContents
        if (contents.isDestroyed() || !isPixUrl(contents.mainFrame?.url)) return
        restoreWindow()
        contents.send('pix:command', 'open-task-completion', target)
      },
    })
    : null
  const seenCompletions = new Set()
  const notifyCompletion = (event, payload) => {
    if (quitting || !completionToast || !fromPix(event)) return
    const completion = parseTaskCompletion(payload)
    if (!completion || seenCompletions.has(completion.id)) return
    seenCompletions.add(completion.id)
    if (seenCompletions.size > 512) seenCompletions.delete(seenCompletions.values().next().value)
    if (window.isVisible() && !window.isMinimized() && window.isFocused()) return
    try {
      completionToast.show(completion, { lang: trayLanguage, theme: currentTheme })
    } catch {
      // The renderer's in-app completion card remains available.
    }
  }
  if (completionToast) {
    ipcMain.on('pix:notify-completion', notifyCompletion)
  }
  const theme = (event, name) => {
    if (!fromPix(event) || (name !== 'dark' && name !== 'light')) return
    currentTheme = name
    nativeTheme.themeSource = name
    completionToast?.setAppearance(name)
    if (process.platform !== 'darwin') window.setTitleBarOverlay(WINDOW_CHROME[name])
  }
  const action = (event, name) => {
    if (fromPix(event) && name === 'quit') app.quit()
  }
  ipcMain.on('pix:language', language)
  ipcMain.on('pix:appearance', theme)
  ipcMain.on('pix:window-action', action)
  // Unread sessions badge (Pix `_sync_taskbar_badge`): the renderer owns the filtered count.
  const unread = (event, count) => {
    if (!fromPix(event) || !Number.isInteger(count) || count < 0 || count > 999 || count === unreadCount) return
    unreadCount = count
    applyUnreadBadge()
  }
  ipcMain.on('pix:unread-count', unread)
  ipcMain.handle('pix:choose-folder', async event => {
    if (!fromPix(event) || !window.isFocused()) return null
    const result = await dialog.showOpenDialog(window, { properties: ['openDirectory'] })
    return result.canceled ? null : (result.filePaths[0] || null)
  })
  ipcMain.handle('pix:choose-files', async event => {
    if (!fromPix(event) || !window.isFocused()) return []
    const result = await dialog.showOpenDialog(window, { properties: ['openFile', 'multiSelections'] })
    return result.canceled ? [] : (result.filePaths || [])
  })
  ipcMain.handle('pix:read-clipboard', event => {
    if (!fromPix(event) || !window.isFocused()) return null
    return readClipboardAttachment()
  })
  ipcMain.handle('pix:read-clipboard-text', event => {
    if (!fromPix(event) || !window.isFocused()) return ''
    return clipboard.readText()
  })
  ipcMain.handle('pix:write-clipboard-text', (event, text) => {
    if (!fromPix(event) || !window.isFocused() || typeof text !== 'string') return false
    clipboard.writeText(text)
    return true
  })
  ipcMain.handle('pix:open-external', async (event, targetUrl) => {
    if (!fromPix(event) || typeof targetUrl !== 'string') return false
    return openExternalUrl(targetUrl)
  })
  ipcMain.handle('pix:open-git-window', async (event, project) => {
    if (!fromPix(event) || typeof project !== 'string' || project.length > 4096) return false
    return openGitWorkspaceWindow(project)
  })
  ipcMain.handle('pix:open-path', async (event, rawPath) => {
    if (!fromPix(event) || !window.isFocused() || typeof rawPath !== 'string') return false
    let clean = rawPath.trim()
    if (!clean || clean.includes('\0')) return false
    clean = clean.split('#', 1)[0].replace(/:(\d+)(?:[:\-]\d+)?$/, '')
    if (!path.isAbsolute(clean) || !fs.existsSync(clean)) return false
    const err = await shell.openPath(clean)
    return err === ''
  })
  window.once('closed', () => {
    if (completionToast) {
      ipcMain.removeListener('pix:notify-completion', notifyCompletion)
      completionToast.destroy()
    }
    ipcMain.removeListener('pix:language', language)
    ipcMain.removeListener('pix:appearance', theme)
    ipcMain.removeListener('pix:window-action', action)
    ipcMain.removeListener('pix:unread-count', unread)
    // A closed/reloading renderer must not leave a stale badge on the tray.
    if (unreadCount !== 0) { unreadCount = 0; badgedIcon = null; applyUnreadBadge() }
    ipcMain.removeHandler('pix:choose-folder')
    ipcMain.removeHandler('pix:choose-files')
    ipcMain.removeHandler('pix:read-clipboard')
    ipcMain.removeHandler('pix:read-clipboard-text')
    ipcMain.removeHandler('pix:write-clipboard-text')
    ipcMain.removeHandler('pix:open-path')
    ipcMain.removeHandler('pix:open-external')
    ipcMain.removeHandler('pix:open-git-window')
  })
}

function findBackendCommand() {
  if (app.isPackaged) {
    const backendDir = path.join(process.resourcesPath, 'backend')
    if (fs.existsSync(backendDir)) {
      const exe = fs.readdirSync(backendDir).find((f) => /^pix_web.*\.exe$/i.test(f))
      if (exe) {
        return { cmd: path.join(backendDir, exe), args: ['--port', '0', '--no-open'], cwd: backendDir }
      }
    }
    throw new Error(`Bundled Pix backend not found in ${backendDir}`)
  }

  const repoRoot = path.resolve(__dirname, '..')
  const venvPy = path.join(repoRoot, '.venv', 'Scripts', 'python.exe')
  const py = fs.existsSync(venvPy) ? venvPy : 'python'
  return {
    cmd: py,
    args: [path.join(repoRoot, 'pix_web_main.py'), '--port', '0', '--no-open'],
    cwd: repoRoot,
  }
}

function startBackend() {
  return new Promise((resolve, reject) => {
    const spec = findBackendCommand()
    const proc = spawn(spec.cmd, spec.args, {
      cwd: spec.cwd,
      windowsHide: true,
      stdio: ['ignore', 'pipe', 'pipe'],
      env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
    })
    backendProc = proc

    let settled = false
    let buf = ''
    const timer = setTimeout(() => {
      if (!settled) {
        settled = true
        reject(new Error('Pix Web Host 启动超时 (15s)'))
      }
    }, 15000)

    proc.once('error', err => { clearTimeout(timer); reject(err) })
    proc.stdout.on('data', (chunk) => {
      if (settled) return
      buf = (buf + chunk.toString('utf8')).slice(-4096)
      const ver = buf.match(/PIX_WEB_VERSION=([0-9A-Za-z.\-+]+)/)
      if (ver && ver[1] !== PIX_VERSION) {
        // The bundled sidecar is authoritative for what the user is actually running.
        PIX_VERSION = ver[1]
        setTray(trayLanguage)
      }
      const m = buf.match(/PIX_WEB_URL=(http:\/\/127\.0\.0\.1:\d+)/)
      if (m && !settled) {
        settled = true
        clearTimeout(timer)
        resolve(m[1])
      }
    })

    let stderrTail = ''
    proc.stderr.on('data', (chunk) => {
      stderrTail = (stderrTail + chunk.toString('utf8')).slice(-2000)
    })

    proc.on('exit', (code) => {
      if (!settled) {
        settled = true
        clearTimeout(timer)
        reject(new Error(`Pix Web Host 提前退出 (code=${code})\n${stderrTail}`))
      }
    })
  })
}

function stopBackend() {
  if (!backendProc) return
  const p = backendProc
  backendProc = null
  try {
    if (process.platform === 'win32' && p.pid) {
      execFileSync('taskkill', ['/pid', String(p.pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore', timeout: 4000 })
    } else {
      p.kill('SIGTERM')
    }
  } catch {
    try { p.kill() } catch { /* ignore */ }
  }
}

let trayLanguage = 'zh'
function setTray(lang = trayLanguage) {
  trayLanguage = lang
  if (!tray) return
  const en = lang === 'en'
  const show = en ? `Show ${APP_NAME}` : '显示主窗口'
  const unreadSuffix = unreadCount > 0 ? (en ? ` · ${unreadCount} unread` : ` · ${unreadCount} 条未读`) : ''
  tray.setToolTip(`${appDisplayTitle()}${unreadSuffix}`)
  // Pix `taskbar_badged_icon`: the tray icon carries the unread count bubble.
  const base = getBaseIconImage()
  const trayIcon = unreadCount > 0 && badgedIcon && badgedIcon[32] ? badgedIcon[32] : base
  if (trayIcon && !trayIcon.isEmpty()) { try { tray.setImage(trayIcon) } catch { /* optional */ } }
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: show, click: restoreWindow }, { type: 'separator' },
    { label: en ? `Quit ${APP_NAME}` : `彻底退出 ${APP_NAME}`, click: () => app.quit() },
  ]))
}

function appDisplayTitle() {
  return PIX_VERSION ? `${APP_NAME} V${PIX_VERSION}` : APP_NAME
}

/** Pix display version (e.g. "0.9.56h"). electron-builder writes `pixVersion` into the
 *  packaged package.json (`0.9.56-h` semver is `version`); in dev read version.py. */
function getPixVersion() {
  try {
    const pkg = JSON.parse(fs.readFileSync(path.join(app.getAppPath(), 'package.json'), 'utf8'))
    if (typeof pkg.pixVersion === 'string' && pkg.pixVersion.trim()) return pkg.pixVersion.trim()
    if (pkg.version && pkg.version !== '0.0.0') return pkg.version.replace(/-h$/, 'h')
  } catch { /* fall through */ }
  try {
    const py = app.isPackaged ? null : path.resolve(__dirname, '..', '.venv', 'Scripts', 'python.exe')
    if (py && fs.existsSync(py)) {
      const out = require('node:child_process').execFileSync(py, ['-c',
        'import sys; sys.path.insert(0, "src/core"); from version import __version__; print(__version__)'],
        { cwd: path.resolve(__dirname, '..'), encoding: 'utf8', windowsHide: true, timeout: 5000 })
      if (out.trim()) return out.trim()
    }
  } catch { /* fall through */ }
  return app.getVersion().replace(/-h$/, 'h')
}

PIX_VERSION = getPixVersion()

function createMainShell() {
  const win = new BrowserWindow({
    width: 1380,
    height: 860,
    minWidth: 960,
    minHeight: 620,
    show: false,
    title: appDisplayTitle(),
    backgroundColor: '#111317',
    titleBarStyle: 'hidden',
    ...(process.platform !== 'darwin' ? { titleBarOverlay: WINDOW_CHROME.dark } : { trafficLightPosition: { x: 12, y: 10 } }),
    autoHideMenuBar: true,
    icon: getBaseIconImage() || undefined,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
    },
  })

  win.setMenuBarVisibility(false)
  win.on('close', event => {
    if (!quitting && tray) { event.preventDefault(); win.hide() }
  })
  win.webContents.setWindowOpenHandler(({ url: target }) => {
    void openExternalUrl(target)
    return { action: 'deny' }
  })
  win.on('closed', () => {
    if (mainWin === win) mainWin = null
  })
  mainWin = win
  return win
}

/** Open (or focus) the standalone Git window for one project. */
function openGitWorkspaceWindow(project) {
  if (!backendHomeUrl || typeof project !== 'string') return false
  if (gitWin && !gitWin.isDestroyed()) {
    try {
      const current = new URL(gitWin.webContents.getURL())
      if (current.searchParams.get('project') !== project) {
        current.searchParams.set('pixGit', '1')
        current.searchParams.set('project', project)
        void gitWin.loadURL(current.toString())
      }
    } catch { /* keep the open window */ }
    gitWin.focus()
    return true
  }
  const url = new URL(backendHomeUrl)
  url.searchParams.set('pixGit', '1')
  url.searchParams.set('project', project)
  gitWin = new BrowserWindow({
    width: 1240,
    height: 840,
    minWidth: 900,
    minHeight: 620,
    show: false,
    title: `Git · ${APP_NAME}`,
    backgroundColor: '#111317',
    autoHideMenuBar: true,
    icon: getBaseIconImage() || undefined,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
    },
  })
  gitWin.setMenuBarVisibility(false)
  gitWin.webContents.setWindowOpenHandler(({ url: target }) => {
    void openExternalUrl(target)
    return { action: 'deny' }
  })
  gitWin.once('ready-to-show', () => { if (gitWin && !gitWin.isDestroyed()) gitWin.show() })
  gitWin.on('closed', () => { gitWin = null })
  void gitWin.loadURL(url.toString())
  return true
}

function attachMainWindow(win, url) {
  const origin = new URL(url).origin
  backendOrigin = origin
  backendHomeUrl = url
  installScreenshotCapture(() => win, origin)
  installWindowControls(win, url)
// Multi-layer Electron navigation guard: never let external links replace the Pix chat shell.
  const guardExternalNav = (event, targetUrl) => {
    if (isAllowedAppUrl(targetUrl, origin)) return
    event.preventDefault()
    if (localPathFromUrl(targetUrl)) void revealLocalUrl(targetUrl)
    else void openExternalUrl(targetUrl)
  }
  win.webContents.on('will-navigate', guardExternalNav)
  win.webContents.on('will-redirect', guardExternalNav)
  win.webContents.on('will-frame-navigate', details => {
    if (!details || details.isMainFrame === false) return
    if (isAllowedAppUrl(details.url, origin)) return
    details.preventDefault()
    void openExternalUrl(details.url)
  })
  win.webContents.on('did-navigate', (_event, targetUrl) => {
    if (isAllowedAppUrl(targetUrl, origin) || !backendHomeUrl || win.isDestroyed()) return
    if (localPathFromUrl(targetUrl)) void revealLocalUrl(targetUrl)
    else void openExternalUrl(targetUrl)
    void win.loadURL(backendHomeUrl)
  })
  let shown = false
  let readyToShow = false
  let appReady = false
  const revealMain = () => {
    if (shown || !win || win.isDestroyed()) return
    shown = true
    win.show()
    win.focus()
    closeSplash()
  }
  const onAppReady = event => {
    if (event.sender !== win.webContents || event.senderFrame !== win.webContents.mainFrame) return
    if (!event.senderFrame?.url.startsWith(origin + '/')) return
    appReady = true
    if (readyToShow) revealMain()
  }
  ipcMain.on('pix:app-ready', onAppReady)
  win.once('closed', () => ipcMain.removeListener('pix:app-ready', onAppReady))
  win.once('ready-to-show', () => {
    readyToShow = true
    if (appReady) revealMain()
    else setTimeout(revealMain, 450)
  })
  setTimeout(revealMain, 2200)
  void win.loadURL(url)
}

const gotLock = app.requestSingleInstanceLock()
if (!gotLock) {
  app.quit()
} else {
  app.commandLine.appendSwitch('disable-backgrounding-occluded-windows')
  const backendPromise = startBackend()

  app.on('second-instance', () => {
    restoreWindow()
  })

  app.on('web-contents-created', (_event, contents) => {
    contents.setWindowOpenHandler(({ url: target }) => {
      void openExternalUrl(target)
      return { action: 'deny' }
    })
    contents.on('will-navigate', (event, targetUrl) => {
      if (isAllowedAppUrl(targetUrl)) return
      event.preventDefault()
      void openExternalUrl(targetUrl)
    })
  })

  const notifySystemResume = () => {
    if (quitting || !mainWin || mainWin.isDestroyed()) return
    try { mainWin.webContents.send('pix:command', 'system-resume') } catch { /* ignore */ }
  }
  powerMonitor.on('resume', notifySystemResume)
  powerMonitor.on('unlock-screen', notifySystemResume)

  app.whenReady().then(async () => {
    Menu.setApplicationMenu(null)
    nativeTheme.themeSource = 'dark'
    createSplashWindow()
    const shellWin = createMainShell()
    try {
      const url = await backendPromise
      if (!shellWin.isDestroyed()) {
        attachMainWindow(shellWin, url)
      }
    } catch (err) {
      closeSplash()
      if (!shellWin.isDestroyed()) shellWin.destroy()
      dialog.showErrorBox(`${APP_NAME} 启动失败`, String(err?.message || err))
      stopBackend()
      app.quit()
    }
  })

  app.on('before-quit', () => { quitting = true; closeSplash(); tray?.destroy(); tray = null; stopBackend() })
  app.on('window-all-closed', () => {
    stopBackend()
    app.quit()
  })
}
