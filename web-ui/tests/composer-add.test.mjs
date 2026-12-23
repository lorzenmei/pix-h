import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const root = fileURLToPath(new URL('../', import.meta.url))
const { outputFiles: [dataScript] } = await build({
  absWorkingDir: root,
  entryPoints: ['src/components/composerAddData.ts'],
  bundle: true,
  platform: 'node',
  format: 'cjs',
  write: false,
})
const mod = { exports: {} }
new Function('module', 'exports', dataScript.text)(mod, mod.exports)
const { insertModePrefix, insertSkillPrefix, appendFolderPath, defaultComposerAddContext } = mod.exports

test('composerAddData helpers handle prefixes, folders, and default capabilities', () => {
  assert.equal(insertModePrefix('', 'goal'), '$goal ')
  assert.equal(insertModePrefix('fix bug', 'goal'), '$goal fix bug')
  assert.equal(insertModePrefix('$plan fix bug', 'goal'), '$goal fix bug')
  assert.equal(insertModePrefix('  $goal fix bug', 'plan'), '$plan fix bug')

  assert.equal(insertSkillPrefix('', 'pdf'), '/pdf ')
  assert.equal(insertSkillPrefix('  summarize', 'pdf'), '/pdf summarize')
  assert.equal(insertSkillPrefix('/pdf summarize', 'pdf'), '/pdf summarize')

  assert.equal(appendFolderPath('', 'C:\\repo'), '`C:\\repo`\n')
  assert.equal(appendFolderPath('inspect', 'C:\\repo'), 'inspect\n`C:\\repo`\n')
  assert.equal(appendFolderPath('inspect\n', 'C:\\repo'), 'inspect\n`C:\\repo`\n')

  const ctx = defaultComposerAddContext()
  assert.equal(ctx.supports_image, true)
  assert.equal(ctx.featured_skills.length, 7)
  assert.equal(ctx.featured_skills[0].name, 'computer-use')
})

let electron
try {
  electron = createRequire(new URL('../../desktop-electron/package.json', import.meta.url))('electron')
} catch { /* Web-only installs */ }

test('Electron + menu renders all ported items and triggers screenshot, sketch, goal, plan, and skills', {
  skip: process.platform !== 'win32' || !electron,
}, async () => {
  const profile = mkdtempSync(join(tmpdir(), 'pix-add-test-'))
  try {
    const env = { ...process.env, PIX_ADD_FIXTURE_PROFILE: profile }
    delete env.ELECTRON_RUN_AS_NODE
    const runner = fileURLToPath(new URL('./composer-add-electron.cjs', import.meta.url))
    let output = ''
    const child = spawn(electron, [runner], { env, stdio: ['ignore', 'pipe', 'pipe'] })
    child.stdout.on('data', chunk => { output += chunk })
    child.stderr.on('data', chunk => { output += chunk })
    const code = await new Promise((resolve, reject) => {
      child.once('error', reject)
      child.once('close', resolve)
    })
    assert.equal(code, 0, output)
    assert.match(output, /ComposerAdd fixture passed/)
  } finally {
    rmSync(profile, { recursive: true, force: true, maxRetries: 4, retryDelay: 200 })
  }
})
