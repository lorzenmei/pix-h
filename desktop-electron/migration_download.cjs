const fs = require('node:fs/promises')
const path = require('node:path')
const { Readable, Transform } = require('node:stream')
const { pipeline } = require('node:stream/promises')

async function reserveDownload(directory, name) {
  await fs.mkdir(directory, { recursive: true })
  const stem = path.basename(name, '.zip')
  for (let n = 0; n < 1000; n++) {
    const filePath = path.join(directory, n ? `${stem} (${n}).zip` : name)
    try {
      return { filePath, file: await fs.open(filePath, 'wx', 0o600) }
    } catch (err) {
      if (err.code !== 'EEXIST') throw err
    }
  }
  throw new Error('No unused migration package filename')
}

async function saveMigration(fetch, url, directory, signal, progress) {
  const response = await fetch(url, { credentials: 'include', redirect: 'error', signal })
  if (response.status !== 200) {
    const data = response.headers.get('content-type')?.startsWith('application/json')
      ? await response.json().catch(() => null) : null
    throw new Error(typeof data?.error === 'string' ? data.error : `HTTP ${response.status}`)
  }
  // Only accept the migration route's ZIP and a basename in its expected format.
  const name = /^attachment; filename="(pix-migration-\d{8}-\d{6}(?:-\d{6})?\.zip)"$/i
    .exec(response.headers.get('content-disposition') || '')?.[1]
  if (!name || !response.body || response.headers.get('content-type') !== 'application/zip') {
    throw new Error('Invalid migration package response')
  }
  const length = Number(response.headers.get('content-length'))
  const total = Number.isSafeInteger(length) && length > 0 ? length : null
  const { filePath, file } = await reserveDownload(directory, name)
  let received = 0
  let lastUpdate = Date.now()
  try {
    progress({ received, total })
    const meter = new Transform({
      transform(chunk, _encoding, next) {
        received += chunk.length
        if (Date.now() - lastUpdate >= 100) {
          lastUpdate = Date.now()
          progress({ received, total })
        }
        next(null, chunk)
      },
    })
    await pipeline(Readable.fromWeb(response.body), meter, file.createWriteStream(), { signal })
    if (received === 0 || (total !== null && received !== total)) throw new Error('Incomplete migration package')
    return filePath
  } catch (err) {
    await file.close().catch(() => {})
    await fs.unlink(filePath).catch(() => {})
    throw err
  }
}

function installMigrationDownload({ window, ipcMain, fromPix, isPixUrl, origin, downloadsPath, reveal }) {
  const contents = window.webContents
  let active = null
  let savedPath = null
  ipcMain.handle('pix:migration:start', async event => {
    if (!fromPix(event) || active) return null
    const controller = active = new AbortController()
    savedPath = null
    try {
      savedPath = await saveMigration(
        contents.session.fetch.bind(contents.session), `${origin}/api/migration/export`,
        downloadsPath(), controller.signal, progress => {
          if (!contents.isDestroyed() && isPixUrl(contents.mainFrame?.url)) {
            try { contents.send('pix:migration:progress', progress) } catch { /* renderer may be reloading */ }
          }
        },
      )
      return savedPath
    } finally {
      controller.abort()
      active = null
    }
  })
  ipcMain.handle('pix:migration:reveal', async event => {
    if (!fromPix(event) || !savedPath) return false
    const filePath = savedPath
    try {
      if (!(await fs.stat(filePath)).isFile()) return false
      reveal(filePath)
      return true
    } catch {
      return false
    }
  })
  window.once('closed', () => {
    active?.abort()
    ipcMain.removeHandler('pix:migration:start')
    ipcMain.removeHandler('pix:migration:reveal')
  })
}

module.exports = { installMigrationDownload }
