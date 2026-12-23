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

test('main renderer scopes navigation and remains busy until settled; completion cards are independent', {
  skip: process.platform !== 'win32' || !electron,
  timeout: 30000,
}, async () => {
  const profile = mkdtempSync(join(tmpdir(), 'pix-task-fixture-'))
  try {
    const runner = fileURLToPath(new URL('./task-completion-electron.cjs', import.meta.url))
    const env = { ...process.env, PIX_TASK_FIXTURE: profile }
    delete env.ELECTRON_RUN_AS_NODE
    const child = spawn(electron, [runner], { env, stdio: ['ignore', 'pipe', 'pipe'], timeout: 25000 })
    let output = ''
    child.stdout.on('data', chunk => { output += chunk })
    child.stderr.on('data', chunk => { output += chunk })
    const code = await new Promise((resolve, reject) => {
      child.once('error', reject)
      child.once('close', resolve)
    })
    assert.equal(code, 0, output)
    assert.match(output, /Task completion fixture passed/)
  } finally {
    rmSync(profile, { recursive: true, force: true, maxRetries: 4, retryDelay: 200 })
  }
})
