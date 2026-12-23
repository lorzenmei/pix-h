const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('pixScreenshotPicker', {
  info: () => ipcRenderer.invoke('pix:screenshot:info'),
  frame: index => ipcRenderer.invoke('pix:screenshot:frame', index),
  commit: (index, rect) => ipcRenderer.send('pix:screenshot:commit', index, rect),
  cancel: () => ipcRenderer.send('pix:screenshot:cancel'),
})
