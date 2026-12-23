import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const root = fileURLToPath(new URL('../', import.meta.url))
const { outputFiles: [groupsScript] } = await build({
  absWorkingDir: root, entryPoints: ['src/components/composerModelPickerData.ts'], bundle: true,
  platform: 'node', format: 'cjs', write: false,
})
const module = { exports: {} }
new Function('module', 'exports', groupsScript.text)(module, module.exports)
const { pickerModelGroups, sameModel } = module.exports

test('model search uses name, provider and exact composite identity without inventing options', () => {
  const models = [{ provider: 'b', id: 'multi/path', name: 'Friendly Name' }, { provider: 'a', id: 'multi/path' },
    { provider: 'a', id: 'multi/path', name: 'Same row' }, { provider: '', id: 'invalid' }]
  const current = { provider: 'a', id: 'hidden-current' }
  assert.deepEqual(pickerModelGroups(models, current, ''), [['a', [models[2], current]], ['b', [models[0]]]])
  assert.deepEqual(pickerModelGroups(models, current, '  FRIENDLY   path  '), [['b', [models[0]]]])
  assert.deepEqual(pickerModelGroups(models, current, 'b/multi/path'), [['b', [models[0]]]])
  assert.deepEqual(pickerModelGroups(models, current, 'current a'), [['a', [current]]])
  assert.deepEqual(pickerModelGroups(models, current, 'invalid'), [])
  assert.equal(sameModel(models[0], models[1]), false)
  assert.equal(sameModel(models[1], models[2]), true)
})

let electron
try { electron = createRequire(new URL('../../desktop-electron/package.json', import.meta.url))('electron') } catch { /* Web-only installs. */ }

test('unified picker keeps draft and search fixed and supports keyboard, defaults and capability-gated controls', {
  skip: process.platform !== 'win32' || !electron,
}, async () => {
  const profile = mkdtempSync(join(tmpdir(), 'pix-composer-test-'))
  try {
    await build({ absWorkingDir: root, entryPoints: ['tests/composer-picker-fixture.tsx'], bundle: true,
      outdir: profile, jsx: 'automatic', define: { 'process.env.NODE_ENV': '"production"' } })
    writeFileSync(join(profile, 'index.html'), '<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="composer-picker-fixture.css">' +
      '<div id="root"></div><script src="composer-picker-fixture.js" defer></script>')
    const env = { ...process.env, PIX_PICKER_FIXTURE: profile }
    delete env.ELECTRON_RUN_AS_NODE
    const runner = fileURLToPath(new URL('./composer-picker-electron.cjs', import.meta.url))
    let output = ''
    const child = spawn(electron, [runner], { env, stdio: ['ignore', 'pipe', 'pipe'] })
    child.stdout.on('data', text => { output += text })
    child.stderr.on('data', text => { output += text })
    const code = await new Promise((resolve, reject) => { child.once('error', reject); child.once('close', resolve) })
    assert.equal(code, 0, output)
    assert.match(output, /Picker fixture passed/)
  } finally {
    rmSync(profile, { recursive: true, force: true, maxRetries: 4, retryDelay: 200 })
  }
})
