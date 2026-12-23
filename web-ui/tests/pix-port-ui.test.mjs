import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { existsSync, mkdtempSync, rmSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const root = fileURLToPath(new URL('../', import.meta.url))
const { outputFiles: [saScript] } = await build({
  absWorkingDir: root,
  stdin: { resolveDir: root, contents: `
    export * from './src/components/subagentStepData.ts'
    export * from './src/components/composerPathData.ts'
  ` },
  bundle: true,
  platform: 'node',
  format: 'cjs',
  write: false,
})
const mod = { exports: {} }
new Function('module', 'exports', saScript.text)(mod, mod.exports)
const { isSubagentTool, extractSubagentCandidateIds, formatSubagentStepTitle, pastedComposerPaths } = mod.exports

test('path chips recognize drive paths, quoted paths, UNC and POSIX without swallowing prose or commands', () => {
  const quoted = '"C:\\work tree\\report.txt"'
  const unc = '\\\\server\\share\\documents\\'
  const posix = '/home/user/project'
  const text = `  ${quoted}\n${unc}\n${posix}\n`
  const paths = pastedComposerPaths(text)
  assert.deepEqual(paths.map(p => p.name), ['report.txt', 'documents', 'project'])
  assert.deepEqual(paths.map(p => text.slice(p.from, p.to)), [quoted, unc, posix])
  assert.equal(paths[0].path, 'C:\\work tree\\report.txt')
  for (const plain of ['/new', '/skill:pdf', 'https://example.com/src/app.ts', 'See C:/repo', 'C:/repo\nnext step']) {
    assert.deepEqual(pastedComposerPaths(plain), [])
  }
})

test('subagentStepData identifies subagent calls, candidate IDs, and localized headers', () => {
  const tool = {
    name: 'subagent_wait',
    args: { agent_ids: ['sub_2_k4bsa'] },
    output: 'sub_2_k4bsa finished',
    done: true,
  }
  assert.equal(isSubagentTool(tool), true)
  assert.deepEqual(extractSubagentCandidateIds(tool), ['sub_2_k4bsa'])
  assert.equal(formatSubagentStepTitle(tool, false, zh => zh), '已收集子智能体结果')
  assert.equal(isSubagentTool({ name: 'codemode', args: { code: 'await tools.subagent_run({})' }, done: false }), true)
  assert.equal(isSubagentTool({ name: 'bash', args: { command: 'ls' }, done: true }), false)
})

test('splash assets exist for packaged portable extraction and Electron shell startup', () => {
  assert.equal(existsSync(fileURLToPath(new URL('../../assets/splash.bmp', import.meta.url))), true)
  assert.equal(existsSync(fileURLToPath(new URL('../../desktop-electron/splash.html', import.meta.url))), true)
  assert.equal(existsSync(fileURLToPath(new URL('../../desktop-electron/splash-logo.png', import.meta.url))), true)
})

let electron
try {
  electron = createRequire(new URL('../../desktop-electron/package.json', import.meta.url))('electron')
} catch { /* Web-only installs */ }

test('Electron UI covers composer path chips, context menu, queued tasks, and ported chat controls', {
  skip: process.platform !== 'win32' || !electron,
}, async () => {
  const profile = mkdtempSync(join(tmpdir(), 'pix-port-ui-'))
  try {
    const env = { ...process.env, PIX_PORT_UI_PROFILE: profile }
    delete env.ELECTRON_RUN_AS_NODE
    const runner = fileURLToPath(new URL('./pix-port-ui-electron.cjs', import.meta.url))
    let output = ''
    const child = spawn(electron, [runner], { env, stdio: ['ignore', 'pipe', 'pipe'] })
    child.stdout.on('data', chunk => { output += chunk })
    child.stderr.on('data', chunk => { output += chunk })
    const code = await new Promise((resolve, reject) => {
      child.once('error', reject)
      child.once('close', resolve)
    })
    assert.equal(code, 0, output)
    assert.match(output, /PixPortUI fixture passed/)
  } finally {
    rmSync(profile, { recursive: true, force: true, maxRetries: 4, retryDelay: 200 })
  }
})
