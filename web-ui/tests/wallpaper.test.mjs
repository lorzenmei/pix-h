import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

let electron
try { electron = createRequire(new URL('../../desktop-electron/package.json', import.meta.url))('electron') }
catch { /* Web-only install. */ }

test('wallpaper plugin paints without its tab, saves an upload, and cleans up when disabled', {
  skip: process.platform !== 'win32' || !electron,
}, async () => {
  const profile = mkdtempSync(join(tmpdir(), 'pix-wallpaper-'))
  try {
    const env = { ...process.env, PIX_TEST_WALLPAPER_PROFILE: profile }
    delete env.ELECTRON_RUN_AS_NODE
    const child = spawn(electron, [fileURLToPath(new URL('./wallpaper-electron.cjs', import.meta.url))],
      { env, stdio: ['ignore', 'pipe', 'pipe'] })
    let output = ''
    child.stdout.on('data', buf => { output += buf })
    child.stderr.on('data', buf => { output += buf })
    const code = await new Promise((resolve, reject) => { child.once('error', reject); child.once('close', resolve) })
    assert.equal(code, 0, output)
    assert.match(output, /Wallpaper fixture passed/)
  } finally {
    rmSync(profile, { recursive: true, force: true, maxRetries: 4, retryDelay: 200 })
  }
})
