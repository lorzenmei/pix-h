const fs = require('node:fs/promises')
const path = require('node:path')

const CHANNEL = 'pix:summary:save'
const MAX_BYTES = 32 * 1024 * 1024

function summaryExportDirectory({ isPackaged, portableDir, exePath }) {
  if (!isPackaged) return path.resolve(__dirname, '..')
  // The portable app runs from an extracted temp directory, not where the user keeps the EXE.
  return portableDir && path.isAbsolute(portableDir) ? portableDir : path.dirname(exePath)
}

function installSummaryExport({ window, ipcMain, dialog, fromPix, directory, language }) {
  let pending = false
  ipcMain.handle(CHANNEL, async (event, file) => {
    if (!fromPix(event) || !window.isFocused() || pending) return null
    const { format, content } = file || {}
    if ((format !== 'md' && format !== 'html') || typeof content !== 'string' || !content.length ||
        Buffer.byteLength(content, 'utf8') > MAX_BYTES) throw new Error('Invalid summary file')
    pending = true
    try {
      const result = await dialog.showSaveDialog(window, {
        title: language() === 'en' ? 'Save summary' : '保存总结',
        defaultPath: path.join(directory, `Pix-H-summary.${format}`),
        filters: [{ name: format === 'md' ? 'Markdown' : 'HTML', extensions: [format] }],
      })
      if (result.canceled || !result.filePath || window.isDestroyed() || !fromPix(event)) return null
      // Only write the path the system dialog confirmed; never take a renderer-supplied path.
      if (path.extname(result.filePath).toLowerCase() !== `.${format}`) throw new Error('Unexpected summary extension')
      await fs.writeFile(result.filePath, content, 'utf8')
      return { filename: path.basename(result.filePath) }
    } finally {
      pending = false
    }
  })
  window.once('closed', () => ipcMain.removeHandler(CHANNEL))
}

module.exports = { installSummaryExport, summaryExportDirectory }
