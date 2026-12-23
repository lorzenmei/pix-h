import test from 'node:test'
import assert from 'node:assert/strict'
import { build } from 'esbuild'
import { fileURLToPath } from 'node:url'
import { createRequire } from 'node:module'

// Chat links to local artifacts (e.g. a rebuilt Glove-Plus_V2.0.2.exe) must become revealable
// file links instead of dead/relative web anchors.
const { outputFiles } = await build({
  stdin: {
    contents: `export { renderMarkdown } from './components/markdown';`,
    resolveDir: fileURLToPath(new URL('../src/', import.meta.url)),
  },
  bundle: true,
  write: false,
  format: 'cjs',
  platform: 'node',
  external: ['dompurify'],
})
const realRequire = createRequire(import.meta.url)
const sanitizeStub = { __esModule: true, sanitize: (html) => html }
const mod = { exports: {} }
new Function('module', 'exports', 'require', outputFiles[0].text)(
  mod, mod.exports, (id) => (id === 'dompurify' ? sanitizeStub : realRequire(id)))
const { renderMarkdown } = mod.exports

test('absolute exe link becomes a data-pix-filepath anchor', () => {
  const html = renderMarkdown('[Glove-Plus_V2.0.2.exe](C:/x/dist/Glove-Plus_V2.0.2.exe)')
  assert.match(html, /data-pix-filepath="C:\/x\/dist\/Glove-Plus_V2\.0\.2\.exe"/)
  assert.doesNotMatch(html, /href="C:/)
  assert.match(html, /class="pix-filepath-link"/)
})

test('project-relative and bare artifact links are tagged too', () => {
  for (const link of ['[rel](dist/Glove-Plus_V2.0.2.exe)', '[bare](Glove-Plus_V2.0.2.exe)']) {
    assert.match(renderMarkdown(link), /data-pix-filepath=/)
  }
})

test('GPT citations, encoded Windows file URLs, and folders are marked as local links', () => {
  for (const target of ['/C:/Users/Me/Work%20Tree/a.ts#L42C8', 'file:///C:/repo/a.ts:12-20',
    'sandbox:/mnt/data/report.xlsx', 'pix-file:///src/a.py:12:3', './build/output/', 'docs/Project%20Notes/']) {
    const html = renderMarkdown(`[Open](${target})`)
    assert.ok(html.includes(`data-pix-filepath="${target}"`), html)
    assert.doesNotMatch(html, /href=/)
  }
  assert.doesNotMatch(renderMarkdown('[web](//example.com/path)'), /data-pix-filepath/)
  assert.doesNotMatch(renderMarkdown('[section](#L42)'), /data-pix-filepath/)
})

test('http links and inline path code keep their existing behaviour', () => {
  const web = renderMarkdown('[web](https://example.com)')
  assert.match(web, /href="https:\/\/example\.com"/)
  assert.match(web, /target="_blank"/)
  const code = renderMarkdown('`C:/x/a.exe`')
  assert.match(code, /data-pix-filepath="C:\/x\/a\.exe"/)
})
