import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const root = fileURLToPath(new URL('../', import.meta.url))

async function loadTs(entry) {
  const { outputFiles: [out] } = await build({
    absWorkingDir: root,
    entryPoints: [entry],
    bundle: true,
    platform: 'node',
    format: 'cjs',
    loader: { '.css': 'empty' },
    write: false,
  })
  const mod = { exports: {} }
  new Function('module', 'exports', out.text)(mod, mod.exports)
  return mod.exports
}

const { parseMarkdownRaw } = await loadTs('src/components/markdown.ts')
const { currentSlashContext, filterSlashItems } = await loadTs('src/components/SlashPopup.tsx')

test('markdown renders closed UML fences and bare @startuml blocks, leaving unclosed streams as raw code', () => {
  const closedMermaid = '```mermaid\nsequenceDiagram\n  Alice->>Bob: Hi\n```'
  const closedHtml = parseMarkdownRaw(closedMermaid)
  assert.match(closedHtml, /class="pix-uml-block"/)
  assert.match(closedHtml, /data-uml-lang="mermaid"/)

  const unclosedMermaid = '```mermaid\nsequenceDiagram\n  Alice->>Bob: streaming'
  const unclosedHtml = parseMarkdownRaw(unclosedMermaid)
  assert.doesNotMatch(unclosedHtml, /class="pix-uml-block"/)
  assert.match(unclosedHtml, /language-mermaid/)

  const barePuml = 'Intro\n\n@startuml\nA --> B\n@enduml\n\nOutro'
  const bareHtml = parseMarkdownRaw(barePuml)
  assert.match(bareHtml, /class="pix-uml-block"/)
  assert.match(bareHtml, /data-uml-lang="plantuml"/)

  const unclosedPuml = 'Intro\n\n@startuml\nA --> B'
  assert.doesNotMatch(parseMarkdownRaw(unclosedPuml), /class="pix-uml-block"/)
})

test('SlashPopup context extraction and filtering handle commands, aliases, and /skill: mode', () => {
  const catalog = [
    { name: 'computer-use', display: '/computer-use', insert: '/computer-use ', description: 'Desktop GUI', kind: 'skill', immediate: false, aliases: ['computer-use', 'cua'] },
    { name: 'new', display: '/new', insert: '/new', description: 'New chat', kind: 'command', immediate: true, aliases: ['new', 'clear'] },
    { name: 'archived', display: '/archived', insert: '/archived', description: 'Archived chats', kind: 'command', immediate: true, aliases: ['archived'] },
  ]

  const c1 = currentSlashContext('/cua', 4)
  assert.deepEqual(c1, { start: 0, end: 4, token: 'cua', skillsOnly: false })
  assert.equal(filterSlashItems(catalog, c1)[0].name, 'computer-use')

  const c2 = currentSlashContext('hello /skill:comp', 17)
  assert.deepEqual(c2, { start: 6, end: 17, token: 'comp', skillsOnly: true })
  const m2 = filterSlashItems(catalog, c2)
  assert.equal(m2.length, 1)
  assert.equal(m2[0].kind, 'skill')

  assert.equal(currentSlashContext('path/to/file', 12), null)
})

let electron
try {
  electron = createRequire(new URL('../../desktop-electron/package.json', import.meta.url))('electron')
} catch { /* Web-only installs */ }

test('Electron UI exercises offline UML card, SlashPopup, Ctrl+F find bar, and ported dialogs', {
  skip: process.platform !== 'win32' || !electron,
}, async () => {
  const profile = mkdtempSync(joinCompat('pix-ported-ui-'))
  try {
    const env = { ...process.env, PIX_PORTED_PROFILE: profile }
    delete env.ELECTRON_RUN_AS_NODE
    const runner = fileURLToPath(new URL('./ported-features-electron.cjs', import.meta.url))
    let output = ''
    const child = spawn(electron, [runner], { env, stdio: ['ignore', 'pipe', 'pipe'] })
    child.stdout.on('data', chunk => { output += chunk })
    child.stderr.on('data', chunk => { output += chunk })
    const code = await new Promise((resolve, reject) => {
      child.once('error', reject)
      child.once('close', resolve)
    })
    assert.equal(code, 0, output)
    assert.match(output, /PortedFeaturesElectron passed/)
  } finally {
    rmSync(profile, { recursive: true, force: true, maxRetries: 4, retryDelay: 200 })
  }
})

function joinCompat(prefix) {
  return `${tmpdir()}/${prefix}`
}
