const { spawn } = require('node:child_process')
const { createInterface } = require('node:readline')

// One isolated sidecar, no new local HTTP or remote workspace file endpoints.
function run(spec, request, progress, signal) {
  return new Promise((resolve, reject) => {
    const args = [...spec.args.slice(0, spec.args.indexOf('--port')), '--workstation']
    const child = spawn(spec.cmd, args, {
      cwd: spec.cwd, windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'],
      env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
    })
    let result, error = ''
    child.stdin.on('error', () => {}) // A failed spawn or early exit is reported below.
    child.on('error', reject)
    child.stderr.on('data', chunk => { error = (error + chunk).slice(-800) })
    const lines = createInterface({ input: child.stdout })
    lines.on('line', line => {
      let message
      try { message = JSON.parse(line) } catch { return }
      if (message?.stage) progress(message)
      if (message?.error) error = message.error
      if (message?.result) result = message.result
    })
    child.on('close', code => {
      if (!code && result) resolve(result)
      else reject(new Error(error || 'Workstation migration failed: ' + code))
    })
    child.stdin.write(JSON.stringify(request) + '\n')
    signal.addEventListener('abort', () => child.stdin.end(), { once: true })
  })
}

function installWorkstation({ window, ipcMain, dialog, fromPix, findBackendCommand }) {
  let active
  const approved = new Set()
  const choose = async (title, multiple = false) => {
    const properties = multiple ? ['openDirectory', 'multiSelections'] : ['openDirectory', 'createDirectory']
    const result = await dialog.showOpenDialog(window, { title, properties })
    return result.canceled ? [] : result.filePaths
  }
  ipcMain.handle('pix:workstation', async (event, action, options) => {
    if (!fromPix(event) || !window.isFocused()) throw new Error('Local window required')
    if (action === 'cancel') { active?.abort(); return null }
    if (active) throw new Error('Busy')
    const controller = active = new AbortController()
    try {
      if (action === 'choose') {
        const paths = await choose('添加项目或资料目录 / Add source folders', true)
        for (const path of paths) approved.add(path)
        return { paths }
      }
      const request = { action }
      if (action === 'pack') {
        const { roots, fast, pix } = options || {}
        if (!Array.isArray(roots) || !roots.length || !roots.every(p => approved.has(p))) throw new Error('Select folders first')
        Object.assign(request, { roots, fast: fast === true, pix: pix === true })
      } else if (action === 'verify' || action === 'restore') {
        const [folder] = await choose('选择 Pix-Workstation-* 目录 / Select kit folder')
        if (!folder) return null
        request.folder = folder
      } else throw new Error('Unknown action')
      if (action !== 'verify') {
        const [out] = await choose(action === 'pack' ? '保存到可信加密存储 / Save to trusted encrypted storage' : '恢复到新目录 / Restore under…')
        if (!out) return null
        request.out = out
      }
      if (controller.signal.aborted || !fromPix(event)) return null
      return await run(findBackendCommand(), request, data => {
        if (!window.isDestroyed() && fromPix(event)) event.sender.send('pix:workstation:progress', data)
      }, controller.signal)
    } finally { active = null }
  })
  window.once('closed', () => {
    active?.abort()
    ipcMain.removeHandler('pix:workstation')
  })
}

module.exports = { installWorkstation, run }
