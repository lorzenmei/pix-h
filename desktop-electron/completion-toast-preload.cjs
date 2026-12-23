const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('pixToast', {
  onUpdate(handler) {
    if (typeof handler !== 'function') return () => {}
    const listener = (_event, payload) => handler(payload)
    ipcRenderer.on('pix:toast-data', listener)
    return () => ipcRenderer.removeListener('pix:toast-data', listener)
  },
  ready() { ipcRenderer.send('pix:toast-ready') },
  view() { ipcRenderer.send('pix:toast-action', 'view') },
  dismiss() { ipcRenderer.send('pix:toast-action', 'dismiss') },
  hover(active) { ipcRenderer.send('pix:toast-hover', Boolean(active)) },
})
