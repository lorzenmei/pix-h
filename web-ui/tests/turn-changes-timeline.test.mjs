import test from 'node:test'
import assert from 'node:assert/strict'
import { build } from 'esbuild'
import { fileURLToPath } from 'node:url'

// The "查看变更" card vanished for a still-running chat after switching away and back: the
// `turn_changes` entry is appended when a turn *finishes*, which can land after the user already
// sent the next prompt, so it must attach to the completed turn — not the streaming one.
const { outputFiles } = await build({
  stdin: {
    contents: `export { conversationTimeline, formatTokens } from './turns';`,
    resolveDir: fileURLToPath(new URL('../src/api/', import.meta.url)),
  },
  bundle: true,
  write: false,
  format: 'cjs',
  platform: 'node',
})
const mod = { exports: {} }
new Function('module', 'exports', 'require', outputFiles[0].text)(mod, mod.exports, (await import('node:module')).createRequire(import.meta.url))
const { conversationTimeline } = mod.exports

const user = (id, text) => ({ id, role: 'user', text, at: 1 })
const assistant = (id, text, extra = {}) => ({
  id, role: 'assistant', at: 2, streaming: false, parts: [{ kind: 'text', id: `${id}-t`, text }], ...extra,
})
const changes = (id, changeIds) => ({ id, role: 'turn_changes', at: 3, changeIds })

test('turn_changes attach to the turn that produced them', () => {
  const timeline = conversationTimeline([
    user('u1', 'do A'),
    assistant('a1', 'done A'),
    changes('c1', ['id-1']),
  ])
  assert.equal(timeline.length, 1)
  assert.deepEqual(timeline[0].changeIds, ['id-1'])
})

test('a finished turn keeps its changes after the next prompt starts streaming', () => {
  // Live order while A is running: previous answer, then the new user prompt, then (late) the
  // change entry of the finished turn.
  const timeline = conversationTimeline([
    user('u1', 'do A'),
    assistant('a1', 'done A'),
    user('u2', 'do B'),
    changes('c1', ['id-1']),
  ])
  assert.equal(timeline.length, 2)
  assert.deepEqual(timeline[0].changeIds, ['id-1'], 'card stays on the finished turn')
  assert.deepEqual(timeline[1].changeIds, [], 'the streaming turn must not inherit it')
  assert.equal(timeline[1].hasAssistant, false)
})

test('changes for the still-running turn stay off earlier turns', () => {
  const timeline = conversationTimeline([
    user('u1', 'do A'),
    assistant('a1', 'done A'),
    changes('c1', ['id-1']),
    user('u2', 'do B'),
    assistant('a2', 'B phase one tool result', { intermediate: true }),
    changes('c2', ['id-2']),
  ])
  assert.deepEqual(timeline[0].changeIds, ['id-1'])
  // `c2` belongs to the newest turn that has an assistant message (turn two here).
  assert.deepEqual(timeline[1].changeIds, ['id-2'])
})

test('changes arriving before any assistant message still land somewhere visible', () => {
  const timeline = conversationTimeline([user('u1', 'do A'), changes('c1', ['id-1'])])
  assert.deepEqual(timeline[0].changeIds, ['id-1'])
})

test('duplicate ids are not repeated on the same turn', () => {
  const timeline = conversationTimeline([
    user('u1', 'A'), assistant('a1', 'ok'), changes('c1', ['id-1']), changes('c2', ['id-1', 'id-2']),
  ])
  assert.deepEqual(timeline[0].changeIds, ['id-1', 'id-2'])
})
