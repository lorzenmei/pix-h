import assert from 'node:assert/strict'
import {spawnSync} from 'node:child_process'
import {mkdtempSync, rmSync} from 'node:fs'
import {createRequire} from 'node:module'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {test} from 'node:test'
import {fileURLToPath} from 'node:url'

let electron
try {
  electron = createRequire(new URL('../../desktop-electron/package.json', import.meta.url))('electron')
} catch { /* Web-only installation */ }

test('Credentials: responsive dialog, filtered visibility, new key, catalog and default model', {
  skip: !electron || process.platform !== 'win32',
}, () => {
  const profile = mkdtempSync(join(tmpdir(), 'pix-credentials-'))
  try {
    const env = {...process.env, PIX_CREDENTIAL_PROFILE: profile}
    delete env.ELECTRON_RUN_AS_NODE
    const runner = fileURLToPath(new URL('./credentials-electron.cjs', import.meta.url))
    const result = spawnSync(electron, [runner], {env, timeout: 25000, encoding: 'utf8'})
    assert.ifError(result.error)
    assert.equal(result.status, 0, result.stdout + result.stderr)
    assert.match(result.stdout, /Credentials UI passed/)
  } finally {
    rmSync(profile, {recursive: true, force: true, maxRetries: 5, retryDelay: 200})
  }
})
