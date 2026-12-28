const { contextBridge, ipcRenderer, webUtils } = require('electron')

let captureGesture
if (process.platform === 'win32') {
  window.addEventListener('click', event => {
    if (event.isTrusted && event.composedPath().some(node =>
      node instanceof Element && node.hasAttribute('data-pix-screenshot-trigger'))) captureGesture = event
  }, true)
  window.addEventListener('keydown', event => {
    if (event.isTrusted && !event.repeat && !event.isComposing && event.ctrlKey && event.altKey &&
        !event.shiftKey && !event.metaKey && !event.getModifierState('AltGraph') &&
        (event.code === 'KeyS' || event.key.toLowerCase() === 's')) captureGesture = event
  }, true)
}

contextBridge.exposeInMainWorld('pixDesktop', {
  ...(process.platform === 'win32' ? {
    workstation(action, options) { return ipcRenderer.invoke('pix:workstation', action, options) },
    onWorkstationProgress(fn) {
      const listener = (_event, data) => fn(data)
      ipcRenderer.on('pix:workstation:progress', listener)
      return () => ipcRenderer.removeListener('pix:workstation:progress', listener)
    },
    captureScreenshot(language, theme) {
      // Only allow a synchronous request from the actual click or shortcut dispatch.
      if (!captureGesture?.eventPhase) return Promise.resolve(null)
      captureGesture = null
      return ipcRenderer.invoke('pix:screenshot:open', language === 'en' ? 'en' : 'zh', theme === 'light' ? 'light' : 'dark')
    },
    notifyCompletion(completion) { ipcRenderer.send('pix:notify-completion', completion) },
  } : {}),
  setLanguage(lang) { if (lang === 'zh' || lang === 'en') ipcRenderer.send('pix:language', lang) },
  setTheme(theme) { if (theme === 'dark' || theme === 'light') ipcRenderer.send('pix:appearance', theme) },
  setUnreadCount(count) { if (Number.isInteger(count) && count >= 0 && count <= 999) ipcRenderer.send('pix:unread-count', count) },
  chooseFolder() { return ipcRenderer.invoke('pix:choose-folder') },
  chooseFiles() { return ipcRenderer.invoke('pix:choose-files') },
  saveSummary(file) { return ipcRenderer.invoke('pix:summary:save', file) },
  readClipboard() { return ipcRenderer.invoke('pix:read-clipboard') },
  readClipboardText() { return ipcRenderer.invoke('pix:read-clipboard-text') },
  writeClipboardText(text) { return ipcRenderer.invoke('pix:write-clipboard-text', text) },
  openPath(filePath) { return ipcRenderer.invoke('pix:open-path', filePath) },
  startMigrationDownload() { return ipcRenderer.invoke('pix:migration:start') },
  revealMigrationDownload() { return ipcRenderer.invoke('pix:migration:reveal') },
  onMigrationProgress(fn) {
    const listener = (_event, progress) => fn(progress)
    ipcRenderer.on('pix:migration:progress', listener)
    return () => ipcRenderer.removeListener('pix:migration:progress', listener)
  },
  openGitWindow(project) { return ipcRenderer.invoke('pix:open-git-window', project) },
  openExternal(url) { return ipcRenderer.invoke('pix:open-external', url) },
  getPathForFile(file) { try { return webUtils?.getPathForFile ? webUtils.getPathForFile(file) : '' } catch { return '' } },
  notifyReady() { ipcRenderer.send('pix:app-ready') },
  quit() { ipcRenderer.send('pix:window-action', 'quit') },
  onCommand(fn) {
    const listener = (_event, command, value) => fn(command, value)
    ipcRenderer.on('pix:command', listener)
    return () => ipcRenderer.removeListener('pix:command', listener)
  },
})
