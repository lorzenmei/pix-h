import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { transform } from 'esbuild'
import { readFile } from 'node:fs/promises'

const source = await readFile(new URL('../src/components/blueprintLayout.ts', import.meta.url), 'utf8')
const { code } = await transform(source, { loader: 'ts', format: 'esm' })
const { layoutBlueprint, blueprintBatches } = await import('data:text/javascript,' + encodeURIComponent(code))

const worker = (id, stage, deps = []) => ({ workerId: `worker-${id}`, taskKey: id, name: `Agent ${id}`, stage, dependsOn: deps })

test('blueprint edges use real task keys, not stage order or missing dependencies', () => {
  const graph = layoutBlueprint([worker('verify', 3, ['prepare', 'missing', 'prepare']), worker('parallel', 1), worker('prepare', 1)])
  assert.deepEqual(graph.stages.map(s => s.stage), [1, 3])
  assert.equal(graph.edges.length, 1)
  assert.deepEqual(JSON.parse(graph.edges[0].id), ['worker-prepare', 'worker-verify'])
  assert.deepEqual(graph.dependencies.get('worker-verify'), ['Agent prepare', 'missing'])
  assert.equal(layoutBlueprint([worker('parallel', 1), worker('prepare', 1)]).edges.length, 0)
  assert.equal(layoutBlueprint([worker('prepare', 1), worker('verify', 1, ['prepare'])]).edges.length, 1)
})

test('blueprint includes registered project folders and excludes unrelated and projectless batches', () => {
  const rows = [{ cwd: 'c:/repo/main/' }, { cwd: 'C:\\Repo\\main-other' }, { cwd: 'E:\\Other' }, { cwd: '/work/Pix' }, { cwd: '/work/pix' }]
  assert.deepEqual(blueprintBatches(rows, { kind: 'project', path: 'D:\\Identity', folders: ['C:\\Repo\\main'] }), [rows[0]])
  assert.deepEqual(blueprintBatches(rows, { kind: 'project', path: '/work/Pix' }), [rows[3]])
  assert.deepEqual(blueprintBatches(rows, { kind: 'projectless', path: '/work/Pix' }), [])
})

let electron
try { electron = createRequire(new URL('../../desktop-electron/package.json', import.meta.url))('electron') } catch { /* Web-only install */ }
test('Electron: native Blueprint follows project and market state and reuses worker controls', {
  skip: process.platform !== 'win32' || !electron, timeout: 30_000,
}, async () => {
  const profile = mkdtempSync(join(tmpdir(), 'pix-blueprint-fixture-'))
  try {
    const runner = fileURLToPath(new URL('./blueprint-electron.cjs', import.meta.url))
    const env = { ...process.env, PIX_BLUEPRINT_FIXTURE: profile }
    delete env.ELECTRON_RUN_AS_NODE
    const child = spawn(electron, [runner], { cwd: fileURLToPath(new URL('../', import.meta.url)), env, stdio: ['ignore', 'pipe', 'pipe'], timeout: 25_000 })
    let output = ''
    child.stdout.on('data', chunk => { output += chunk })
    child.stderr.on('data', chunk => { output += chunk })
    const code = await new Promise((resolve, reject) => { child.once('error', reject); child.once('close', resolve) })
    assert.equal(code, 0, output)
    assert.match(output, /Blueprint fixture passed/)
  } finally {
    rmSync(profile, { recursive: true, force: true, maxRetries: 4, retryDelay: 200 })
  }
})
