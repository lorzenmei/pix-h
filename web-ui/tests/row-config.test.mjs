import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

let electron
try {
  electron = createRequire(new URL('../../desktop-electron/package.json', import.meta.url))('electron')
} catch { /* Web-only installs */ }

test('plugins.row.config renders inline in the installed list and expands in place', {
  skip: process.platform !== 'win32' || !electron,
}, async () => {
  const profile = mkdtempSync(join(tmpdir(), 'pix-row-config-'))
  try {
    const env = { ...process.env, PIX_ROW_CONFIG_PROFILE: profile }
    delete env.ELECTRON_RUN_AS_NODE
    const runner = fileURLToPath(new URL('./row-config-electron.cjs', import.meta.url))
    let output = ''
    const child = spawn(electron, [runner], { env, stdio: ['ignore', 'pipe', 'pipe'] })
    child.stdout.on('data', chunk => { output += chunk })
    child.stderr.on('data', chunk => { output += chunk })
    const code = await new Promise((resolve, reject) => {
      child.once('error', reject)
      child.once('close', resolve)
    })
    assert.equal(code, 0, output)
  } finally {
    rmSync(profile, { recursive: true, force: true, maxRetries: 4, retryDelay: 200 })
  }
})
