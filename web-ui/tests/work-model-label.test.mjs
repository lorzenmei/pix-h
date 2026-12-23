import test from 'node:test'
import assert from 'node:assert/strict'
import { build } from 'esbuild'
import { fileURLToPath } from 'node:url'

// The finished-task summary row must say which model completed the turn
// (e.g. `deepseek-v4-flash · custom` + `high`), so a reply can be traced to its model.
const { outputFiles } = await build({
  stdin: {
    contents: `
      import React from 'react';
      import { renderToStaticMarkup } from 'react-dom/server';
      export { conversationTimeline } from './api/turns';
      export { WorkSteps } from './components/WorkSteps';
      export const renderStatic = (Comp, props) => renderToStaticMarkup(React.createElement(Comp, props));
    `,
    resolveDir: fileURLToPath(new URL('../src/', import.meta.url)),
  },
  bundle: true,
  write: false,
  format: 'cjs',
  platform: 'node',
  loader: { '.css': 'empty' },
  define: { 'import.meta.url': JSON.stringify('file:///C:/pix-test/App.tsx') },
})
const mod = { exports: {} }
new Function('module', 'exports', 'require', outputFiles[0].text)(mod, mod.exports, (await import('node:module')).createRequire(import.meta.url))
const { conversationTimeline, WorkSteps, renderStatic } = mod.exports

const assistant = (extra = {}) => ({
  id: 'a1', role: 'assistant', at: Date.now(), streaming: false,
  parts: [
    { kind: 'tool', id: 'a1-tool', name: 'bash', args: { command: 'ls' }, output: 'ok', done: true, isError: false },
    { kind: 'text', id: 'a1-t', text: 'done' },
  ], ...extra,
})

test('timeline records the model that produced each turn (last assistant wins)', () => {
  const timeline = conversationTimeline([
    { id: 'u1', role: 'user', text: 'A', at: 1 },
    assistant({ model: 'glm-5.4', provider: 'custom', thinkingLevel: 'high' }),
    { id: 'u2', role: 'user', text: 'B', at: 2 },
    assistant({ id: 'a2', model: 'deepseek-v4-flash', provider: 'custom', thinkingLevel: 'medium' }),
    assistant({ id: 'a3', model: 'deepseek-v4-flash', provider: 'openrouter' }),
  ])
  assert.equal(timeline[0].model, 'glm-5.4')
  assert.equal(timeline[0].provider, 'custom')
  assert.equal(timeline[0].thinkingLevel, 'high')
  assert.equal(timeline[1].model, 'deepseek-v4-flash')
  assert.equal(timeline[1].provider, 'openrouter', 'the completing message wins')
  assert.equal(timeline[1].thinkingLevel, undefined, 'do not attribute a previous provider’s effort to this reply')
})

function summaryHtml(turn, extra = {}) {
  return renderStatic(WorkSteps, {
    turn, busy: false, finishing: false, follow: false, expandByDefault: false, ...extra,
  })
}

test('finished summary shows the model and thinking level on the right', () => {
  const turn = conversationTimeline([
    { id: 'u1', role: 'user', text: 'A', at: 1 },
    assistant({ model: 'deepseek-v4-flash', provider: 'custom', thinkingLevel: 'high' }),
  ])[0]
  const html = summaryHtml(turn)
  assert.match(html, /class="work-model"/)
  assert.match(html, /deepseek-v4-flash · custom/)
  assert.match(html, /class="work-model-tier">high</)
})

test('older turns without model metadata never claim the active session model', () => {
  const turn = conversationTimeline([
    { id: 'u1', role: 'user', text: 'A', at: 1 },
    assistant(),
  ])[0]
  assert.equal(turn.model, undefined)
  const html = summaryHtml(turn, { fallbackModel: { provider: 'custom', id: 'glm-5.4' } })
  assert.doesNotMatch(html, /glm-5.4 · custom/)
})

test('no model at all renders no label instead of an empty badge', () => {
  const turn = conversationTimeline([{ id: 'u1', role: 'user', text: 'A', at: 1 }, assistant()])[0]
  assert.doesNotMatch(summaryHtml(turn), /work-model/)
})
