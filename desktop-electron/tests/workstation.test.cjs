const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')
const { execFileSync } = require('node:child_process')
const { installWorkstation, run } = require('../workstation.cjs')

test('only the trusted desktop frame and natively picked roots can start a job', async () => {
  let handle
  const ipcMain = { handle(_, fn) { handle = fn } }
  installWorkstation({ ipcMain, window: { isFocused: () => true, once() {} }, fromPix: e => e.local,
    dialog: { showOpenDialog: async () => ({ filePaths: ['chosen'] }) } })
  await assert.rejects(handle({}, 'choose'), /Local window/)
  assert.deepEqual(await handle({ local: true }, 'choose'), { paths: ['chosen'] })
  await assert.rejects(handle({ local: true }, 'pack', { roots: ['not-chosen'] }), /Select folders/)
})

const root = path.resolve(__dirname, '../..')
const python = path.join(root, '.venv/Scripts/python.exe')
const exe = process.env.PIX_WORKSTATION_TEST_EXE

test('Windows sidecar round trip, Pix attachment and PowerShell preview', {
  skip: process.platform !== 'win32' || (!exe && !fs.existsSync(python)), timeout: 45000,
}, async t => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'pix-kit-'))
  const base = path.join(tmp, '测试项目')
  const home = path.join(tmp, 'home')
  fs.mkdirSync(base); fs.mkdirSync(home)
  fs.writeFileSync(path.join(base, 'test.txt'), 'hello')
  fs.mkdirSync(path.join(base, '.venv'))
  fs.writeFileSync(path.join(base, '.venv/pyvenv.cfg'), 'version = 3.11.9')
  const env = { HOME: home, USERPROFILE: home, APPDATA: home, PI_CODING_AGENT_DIR: path.join(home, '.pi/agent'),
    PIX_TEST_MODE: '1', PIX_ALLOW_REAL_ENV: '0' }
  const old = { ...process.env }
  Object.assign(process.env, env)
  t.after(() => {
    for (const key of Object.keys(env)) {
      if (old[key] === undefined) delete process.env[key]
      else process.env[key] = old[key]
    }
    fs.rmSync(tmp, { recursive: true, force: true })
  })
  const args = exe ? [] : [path.join(root, 'pix_web_main.py')]
  const spec = { cmd: exe || python, args: [...args, '--port', '0', '--no-open'], cwd: root }
  const stages = []
  const call = req => run(spec, req, p => stages.push(p.stage), new AbortController().signal)
  const kit = await call({ action: 'pack', roots: [base], out: tmp, fast: true, pix: true })
  const restored = await call({ action: 'restore', folder: kit.path, out: tmp })
  assert.equal(kit.sha256, restored.sha256)
  assert.ok(['pack', 'pix', 'verify', 'restore'].every(s => stages.includes(s)))
  assert.ok(fs.existsSync(path.join(restored.path, 'pix-data.zip')))
  assert.equal(fs.readFileSync(path.join(restored.path, 'data/01-测试项目/test.txt'), 'utf8'), 'hello')
  const preview = execFileSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-File',
    path.join(restored.path, 'Rebuild.ps1')], { timeout: 15000, encoding: 'utf8' })
  assert.match(preview, /Python\.Python\.3\.11/)
})
