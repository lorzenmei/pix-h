import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { buildSync } from 'esbuild'

let electron
try { electron = createRequire(new URL('../../desktop-electron/package.json', import.meta.url))('electron') } catch {}

test('Pi update: roll back from latest with confirmation, or cancel without installing', {
  skip: !electron || process.platform !== 'win32',
}, () => {
  const profile = mkdtempSync(join(tmpdir(), 'pix-pi-update-'))
  try {
    const root = fileURLToPath(new URL('../', import.meta.url))
    buildSync({ absWorkingDir: root, bundle: true, jsx: 'automatic', outfile: join(profile, 'ui.js'),
      stdin: { resolveDir: root, loader: 'tsx', contents: `
        import { createRoot } from 'react-dom/client'
        import { StrictMode } from 'react'
        import './src/styles/theme.css'
        import './src/styles/workspace.css'
        import { PiUpdateDialog } from './src/components/PiUpdateDialog'
        window.installs = []
        window.fetch = async (url, init) => {
          if (url.startsWith('/api/pi/update/check?')) return Response.json(window.snapshot || {local:'1.11.0', latest:'1.11.0', previous:'1.10.0', needs_update:false})
          if (url.startsWith('/api/pi/update/versions?')) return Response.json({versions:['1.12.0','1.11.0','1.10.0','1.9.0']})
          if (url !== '/api/pi/update/run') throw Error(url)
          const body = JSON.parse(init.body)
          installs.push(body)
          return Response.json({ok:true, version:body.rollback_to})
        }
        createRoot(document.querySelector('main')).render(<StrictMode><PiUpdateDialog
          onUpdated={v => window.updated = v} onClose={() => {}} onDismissed={() => {}} /></StrictMode>)
      ` } })
    writeFileSync(join(profile, 'index.html'), '<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="ui.css"><main></main><script src="ui.js"></script>')
    const env = { ...process.env, PIX_PI_PROFILE: profile }
    delete env.ELECTRON_RUN_AS_NODE
    const runner = fileURLToPath(new URL('./pi-update-electron.cjs', import.meta.url))
    const result = spawnSync(electron, [runner], { env, timeout: 25000, encoding: 'utf8' })
    assert.ifError(result.error)
    assert.equal(result.status, 0, result.stdout + result.stderr)
    assert.match(result.stdout, /Rollback UI passed/)
  } finally {
    rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 })
  }
})
