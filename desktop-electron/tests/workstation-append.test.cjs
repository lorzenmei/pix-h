const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')
const { installWorkstation } = require('../workstation.cjs')

const root = path.resolve(__dirname, '../..')
const exe = process.env.PIX_WORKSTATION_TEST_EXE
const python = path.join(root, '.venv/Scripts/python.exe')

test('append during packing and verification shares one ZIP; final seal waits for picker', {
  skip: process.platform !== 'win32' || (!exe && !fs.existsSync(python)), timeout: 40000,
}, async t => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'pix-live-kit-'))
  const [base, extra, late, out, home] = ['初始', '资料', '遗漏', 'out', 'home'].map(name => {
    const dir = path.join(tmp, name)
    fs.mkdirSync(dir)
    return dir
  })
  const saved = { ...process.env }
  const env = { HOME: home, USERPROFILE: home, APPDATA: home, PI_CODING_AGENT_DIR: path.join(home, '.pi/agent'),
    PIX_TEST_MODE: '1', PIX_ALLOW_REAL_ENV: '0' }
  Object.assign(process.env, env)
  t.after(() => {
    for (const key of Object.keys(env)) {
      if (saved[key] === undefined) delete process.env[key]
      else process.env[key] = saved[key]
    }
    fs.rmSync(tmp, { recursive: true, force: true })
  })
  for (const dir of [base, extra, late]) fs.writeFileSync(path.join(dir, 'file.txt'), path.basename(dir))
  fs.mkdirSync(path.join(extra, 'node_modules'))
  fs.writeFileSync(path.join(late, '.env'), 'fixture')
  const choices = [[base], [out], [base.toUpperCase(), path.join(base, 'child'), tmp, out, extra], [late]]
  let handle, duringPack, duringVerify, launches = 0
  const stages = []
  const event = { local: true, sender: { send(_name, p) {
    stages.push(p.stage)
    if (p.stage === 'pack' && !duringPack) duringPack = handle(event, 'append', { roots: [home] })
    if (p.stage === 'verify' && !duringVerify) duringVerify = handle(event, 'append')
  } } }
  const ipcMain = { handle(_, fn) { handle = fn } }
  installWorkstation({ ipcMain, window: { isFocused: () => true, isDestroyed: () => false, once() {} },
    fromPix: e => e.local,
    dialog: { async showOpenDialog() {
      const filePaths = choices.shift()
      if (filePaths.includes(late)) await new Promise(resolve => setTimeout(resolve, 200))
      return { filePaths }
    } },
    findBackendCommand() {
      launches++
      const args = exe ? [] : [path.join(root, 'pix_web_main.py')]
      return { cmd: exe || python, args: [...args, '--port', '0'], cwd: root }
    },
  })
  await assert.rejects(handle({}, 'append'), /Local window/)
  await assert.rejects(handle(event, 'append'), /No active export/)
  const { paths } = await handle(event, 'choose')
  const kit = await handle(event, 'pack', { roots: paths, fast: true, pix: true })
  assert.equal(launches, 1)
  assert.deepEqual((await duringPack).paths, [extra])
  assert.equal((await duringPack).ignored.length, 4)
  assert.deepEqual((await duringVerify).paths, [late])
  assert.ok(stages.includes('seal'))
  assert.equal(fs.readdirSync(out).length, 1)
  assert.equal(kit.skipped, 2)
  assert.equal(kit.files, 4)
  choices.push([kit.path], [out])
  const restored = await handle(event, 'restore')
  assert.equal(restored.sha256, kit.sha256)
  const recipe = JSON.parse(fs.readFileSync(path.join(restored.path, 'recipe.json')))
  assert.deepEqual(Object.values(recipe.roots), [base, extra, late])
  for (const [key, dir] of Object.entries(recipe.roots)) {
    assert.equal(fs.readFileSync(path.join(restored.path, key, 'file.txt'), 'utf8'), path.basename(dir))
  }
})
