// Opt in: PIX_TEST_AGENTERO_UPSTREAM=1 node --test web-ui/tests/agentero-upstream.test.mjs
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { homedir, tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const name = 'agentero-dsh', version = '0.2.0'
const pins = {
  host: '94b343b7d85d783393f1d9df48545fc2bc8861094ec7690f3eb4ec83d8b16684',
  library: 'c10437d54a4875a1eed82553527ba8c739a353d3972982055bc6c6c9659b19d3',
  notes: '643867c6be51147d26a4f0b56bb60510eecb4018e8359aeee6fd0c6c3d65f30c',
  pdf: 'd71e4051c859089a3ce95ce1353b074507a2484152f1237ee29e1a19ffa27080',
}
const sha256 = data => createHash('sha256').update(data).digest('hex')

function stage(dir) {
  const modules = join(homedir(), '.pi', 'pix', 'dsh-runtime', 'node_modules')
  function manifest(pkg) {
    const meta = JSON.parse(readFileSync(join(modules, pkg, 'package.json'), 'utf8'))
    assert.equal(meta.name, pkg)
    assert.equal(meta.version, version, pkg)
    return meta
  }
  const parent = manifest(name)
  // Pin the patch defining the four entry IDs and their order; never resolve arbitrary paths.
  assert.equal(parent.dsh.bundle.patch, './cordis.patch.yml')
  assert.equal(sha256(readFileSync(join(modules, name, 'cordis.patch.yml'))),
    '005d668f1425805b2cd21b36407ff4619c921bedc269613bd55cf9910c9ec7c2')
  const bundle_entries = Object.entries(pins).map(([part, client_revision]) => {
    const entry_id = `agentero-${part}`, npm_name = `${name}-${part}`
    assert.ok(Object.hasOwn(parent.dependencies, npm_name))
    const meta = manifest(npm_name)
    assert.equal(meta.exports['./client'].default, './lib/client.js')
    const data = readFileSync(join(modules, npm_name, 'lib', 'client.js'))
    assert.equal(sha256(data), client_revision, npm_name)
    writeFileSync(join(dir, `${part}.js`), data)
    return {
      id: `bundle-${sha256(`${name}:${entry_id}`).slice(0, 32)}`, entry_id, npm_name, version,
      enabled: true, has_client: true, client_url: `/${part}.js`, client_revision,
      client_inject: meta.dsh.client.inject ?? [],
    }
  })
  return { id: name, npm_name: name, version, enabled: true, bundle_entries }
}

test('offline Agentero 0.2.0 upstream client diagnostics', {
  skip: process.env.PIX_TEST_AGENTERO_UPSTREAM !== '1',
}, async () => {
  const dir = mkdtempSync(join(tmpdir(), 'pix-agentero-'))
  try {
    const bundle = stage(dir)
    const { build } = await import('esbuild')
    await build({
      entryPoints: [fileURLToPath(new URL('./agentero-fixture.js', import.meta.url))],
      bundle: true, outfile: join(dir, 'fixture.js'), define: { AGENTERO_BUNDLE: JSON.stringify(bundle) },
    })
    const electron = createRequire(new URL('../../desktop-electron/package.json', import.meta.url))('electron')
    const runner = fileURLToPath(new URL('./agentero-electron.cjs', import.meta.url))
    const env = { ...process.env, PIX_AGENTERO_TEMP: dir }
    delete env.ELECTRON_RUN_AS_NODE
    const child = spawnSync(electron, [`--user-data-dir=${join(dir, 'profile')}`, runner], {
      env, encoding: 'utf8', timeout: 60000, windowsHide: true,
    })
    if (child.error) throw child.error
    assert.equal(child.status, 0, child.stdout + child.stderr)
    const result = JSON.parse(readFileSync(join(dir, 'result.json'), 'utf8'))
    console.log(JSON.stringify(result, null, 2))
    for (const [mode, { reports, loaded, errors, blocked, remaining }] of Object.entries(result)) {
      assert.deepEqual(errors, [])
      // The SDK reads each client entry's form schema on the plugin's behalf; offline that is
      // refused like every other request, but it is expected and must not count as a leak.
      // The upstream host client prewarms its vault on apply; offline it is refused, not leaked.
      const expected = url => url.startsWith('/api/dsh-runtime/client-config/') || url === '/agentero/api/vault'
      assert.deepEqual(blocked.filter(url => !expected(url)), [])
      assert.deepEqual(remaining, [])
      assert.equal(reports.length, bundle.bundle_entries.length)
      for (const entry of bundle.bundle_entries) {
        const report = reports.find(r => r.npm_name === entry.npm_name)
        assert.equal(report.client_revision, entry.client_revision)
        assert.ok(['failed', 'partial', 'mounted'].includes(report.status))
        assert.ok(Array.isArray(report.missing_capabilities))
        if (report.status !== 'mounted') assert.ok(report.error)
        assert.doesNotMatch(report.error, /Failed to load DSH client bundle|activation timed out/)
        if (mode === 'factoryProbe' || report.status !== 'failed') assert.ok(loaded.includes(entry.client_url))
      }
    }
    assert.ok(result.bundle && result.factoryProbe)
  } finally {
    rmSync(dir, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 })
  }
})
