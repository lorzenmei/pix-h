import assert from 'node:assert/strict'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const { outputFiles } = await build({
  stdin: { contents: `export * from './components/turnRailData'; export * from './api/turns'`,
    resolveDir: fileURLToPath(new URL('../src/', import.meta.url)) },
  bundle: true, format: 'esm', write: false,
})
const { conversationTimeline, turnRailEntries, sameRailEntries, railExcerpt, turnAtReadingLine } =
  await import(`data:text/javascript,${encodeURIComponent(outputFiles[0].text)}`)

const text = (id, value) => ({ kind: 'text', id, text: value })
const message = (id, value, extra) => ({ id, role: 'assistant', parts: [text(id, value)], streaming: false, ...extra })
const history = [message('orphan', 'assistant without a prompt'),
  { role: 'user', id: 'one', text: 'First question' },
  message('work', 'not the final answer', { intermediate: true }),
  { role: 'notice', id: 'notice', text: 'out-of-band notification' },
  message('final', 'Final answer'),
  { role: 'user', id: 'two', text: '', imagePreviews: ['screenshot'] }]

test('rail uses user-backed turns and exclusively previews final answers', () => {
  const entries = turnRailEntries(conversationTimeline(history), 'two')
  assert.deepEqual(entries, [
    { id: 'one', prompt: 'First question', answer: 'Final answer', busy: false, attachment: false },
    { id: 'two', prompt: '', answer: '', busy: true, attachment: true },
  ])
  const pending = conversationTimeline([...history, message('live', 'partial', { streaming: true })])
  assert.ok(sameRailEntries(entries, turnRailEntries(pending, 'two')))
  const settled = turnRailEntries(conversationTimeline([...history, message('live', 'Final answer 2')]))
  assert.ok(!sameRailEntries(entries, settled))
  assert.equal(settled[1].answer, 'Final answer 2')
})

test('excerpt strips common formatting, normalizes and truncates without breaking emoji', () => {
  assert.equal(railExcerpt('  ## Summary\n> **Fixed** [the issue](https://example.org).', 100), 'Summary Fixed the issue.')
  assert.equal(railExcerpt('a😀b', 2), 'a😀…')
})

test('reading line resolves the active anchor with logarithmic layout reads', () => {
  let reads = 0
  const topAt = i => { reads++; return i * 110 }
  assert.equal(turnAtReadingLine(0, 20, topAt), -1)
  assert.equal(turnAtReadingLine(4096, -10, topAt), 0)
  assert.equal(turnAtReadingLine(4096, 297000, topAt), 2700)
  assert.equal(turnAtReadingLine(4096, 9e6, topAt), 4095)
  assert.ok(reads <= 39)
})
