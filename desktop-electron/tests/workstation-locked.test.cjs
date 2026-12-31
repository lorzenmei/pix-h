const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')
const { spawn } = require('node:child_process')
const { once } = require('node:events')
const { run } = require('../workstation.cjs')

const root = path.resolve(__dirname, '../..')
const exe = process.env.PIX_WORKSTATION_TEST_EXE
const python = path.join(root, '.venv/Scripts/python.exe')

test('Windows exclusive lock: skip the inaccessible temp file, verify and restore its siblings', {
  skip: process.platform !== 'win32' || (!exe && !fs.existsSync(python)), timeout: 35000,
}, async t => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'pix-lock-'))
  const home = path.join(tmp, 'home')
  const src = path.join(tmp, 'project')
  const temp = path.join(src, '.tmp/ci-fix/temp')
  fs.mkdirSync(temp, { recursive: true })
  fs.mkdirSync(home)
  const file = path.join(temp, 'busy.tmp')
  fs.writeFileSync(file, '')
  fs.writeFileSync(path.join(temp, 'keep.tmp'), 'fixture')
  fs.writeFileSync(path.join(src, 'source.py'), 'pass')
  const old = { ...process.env }
  const env = { HOME: home, USERPROFILE: home, APPDATA: home, PI_CODING_AGENT_DIR: path.join(home, '.pi/agent'),
    PIX_TEST_MODE: '1', PIX_ALLOW_REAL_ENV: '0' }
  Object.assign(process.env, env)
  const lock = spawn('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command',
    '$h = [IO.File]::Open($env:FIXTURE, "Open", "ReadWrite", "None"); try { [Console]::WriteLine("ready"); [void][Console]::ReadLine() } finally { $h.Dispose() }'],
  { env: { ...process.env, FIXTURE: file }, windowsHide: true, timeout: 28000 })
  const closed = once(lock, 'close')
  t.after(async () => {
    lock.stdin.end()
    await closed
    for (const key of Object.keys(env)) {
      if (old[key] === undefined) delete process.env[key]
      else process.env[key] = old[key]
    }
    fs.rmSync(tmp, { recursive: true, force: true })
  })
  await Promise.race([once(lock.stdout, 'data'), closed.then(() => { throw new Error('lock failed') })])
  assert.throws(() => fs.readFileSync(file), /EBUSY|EACCES|EPERM/)
  const args = exe ? [] : [path.join(root, 'pix_web_main.py')]
  const spec = { cmd: exe || python, args: [...args, '--port', '0'], cwd: root }
  const call = req => run(spec, req, () => {}, new AbortController().signal, { pull: async () => [] })
  const kit = await call({ action: 'pack', roots: [src], out: tmp, liveRoots: true, pix: false, fast: false })
  assert.equal(kit.unavailable, 1)
  assert.equal(kit.files, 2)
  const entry = JSON.parse(fs.readFileSync(path.join(kit.path, 'excluded.jsonl'), 'utf8'))
  assert.match(entry[0], /^unavailable:PermissionError:/)
  assert.equal(entry[1], 'data/01-project/.tmp/ci-fix/temp/busy.tmp')
  const restored = await call({ action: 'restore', folder: kit.path, out: tmp })
  assert.equal(restored.sha256, kit.sha256)
  assert.equal(restored.unavailable, 1)
  assert.deepEqual(restored.unavailableExamples, [entry[1]])
  assert.equal(fs.existsSync(path.join(restored.path, entry[1])), false)
  assert.equal(fs.readFileSync(path.join(restored.path, 'data/01-project/.tmp/ci-fix/temp/keep.tmp'), 'utf8'), 'fixture')
})
