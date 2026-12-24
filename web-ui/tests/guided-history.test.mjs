import test from 'node:test'
import assert from 'node:assert/strict'
import { build } from 'esbuild'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'

const { outputFiles } = await build({
  stdin: {
    contents: `
      import React from 'react'; import { renderToStaticMarkup } from 'react-dom/server';
      import { WorkSteps } from './components/WorkSteps';
      export * from './api/history'; export * from './api/chat'; export * from './api/turns'; export * from './api/live';
      export const render = turn => renderToStaticMarkup(React.createElement(WorkSteps, { turn, busy: false, expandByDefault: true }));
    `,
    resolveDir: fileURLToPath(new URL('../src/', import.meta.url)),
  },
  bundle: true, write: false, format: 'cjs', platform: 'node', loader: { '.css': 'empty' },
  define: { 'import.meta.url': JSON.stringify('file:///C:/pix-test/App.tsx') },
})
const mod = { exports: {} }
new Function('module', 'exports', 'require', outputFiles[0].text)(mod, mod.exports, createRequire(import.meta.url))
const { conversationTimeline, normalizeHistoryMessages, liveMessages, mergeHistoryTail, render } = mod.exports
const question = { role: 'user', entry_id: 'u', content: 'task', timestamp: 1740000000000 }
const guided = { taskId: 'T', executorId: 'primary', status: 'investigate', calls: 1, maxCalls: 8,
  tokens: 26, maxTokens: 8000, corrections: 0, steps: [{ id: 'M1', title: 'Inspect', status: 'in_progress' }] }
const advice = { guided, kind: 'guided_investigate', text: '先检查。', model: 'strong' }
const updated = { ...advice, quiet: true, guided: { ...guided, status: 'paused', calls: 2, corrections: 1,
  tokens: 52, steps: [{ ...guided.steps[0], status: 'blocked' }] } }
const usage = { model: 'strong', tokens: 26, input: 11, output: 3, cacheRead: 10, cacheWrite: 2, cost: 0.002 }
const events = [advice, usage, updated, usage].map((data, i) => ({ type: 'entry_appended', entry: {
  customType: data.guided ? 'pix-advisor' : 'pix-advisor-usage', id: `e${i}`, data,
} }))
const history = events.map(({ entry }) => ({ entry_id: `synthetic:${entry.id}#0`,
  role: entry.data.guided ? 'advisor_intervention' : 'advisor_usage', ...entry.data }))
const reply = { role: 'assistant', entry_id: 'a', timestamp: question.timestamp + 2000, model: 'main',
  content: [{ type: 'text', text: 'done' }], usage: { input: 20, output: 6, cost: { total: 0.01 } } }

test('one shared plan across streaming, quiet status update, journal refresh and replay', () => {
  let live = liveMessages(normalizeHistoryMessages([question]), { type: 'agent_start' })
  live = liveMessages(live, events[0])
  assert.deepEqual(conversationTimeline(live)[0].plan, guided.steps)
  for (const event of events.slice(1)) live = liveMessages(live, event)
  live = liveMessages(live, { type: 'message_end', message: reply })
  const saved = normalizeHistoryMessages([question, ...history, reply])
  const merged = mergeHistoryTail(live, saved)
  for (const messages of [live, saved, merged, mergeHistoryTail(merged, saved)]) {
    for (const event of events) assert.strictEqual(liveMessages(messages, event), messages)
    const [turn] = conversationTimeline(messages)
    assert.equal(turn.reply, 'done')
    assert.equal(turn.model, 'main')
    assert.deepEqual(turn.guided, updated.guided)
    assert.deepEqual(turn.plan, updated.guided.steps)
    assert.deepEqual(turn.steps.map(s => s.part.text), [advice.text])
    assert.equal(turn.usage.total, 26)
    assert.equal(turn.usage.cost, 0.01)
    assert.deepEqual(turn.advisorUsage, [{ model: 'strong', tokens: 52, input: 22, output: 6, cacheRead: 20, cacheWrite: 4, cost: 0.004 }])
    const html = render(turn)
    assert.equal(html.match(/计划清单/g)?.length, 1)
    for (const label of ['已暂停', '指导调用 2/8', '纠错 1', '预算用量 52/', '主模型：26 tok · $0.01', '顾问：strong · 52 tok · $0.004']) {
      assert.ok(html.includes(label), label)
    }
  }
})

test('unknown, partial and explicitly free prices are distinct even on a quiet review without steps', () => {
  const unpriced = { role: 'advisor_usage', model: 'strong', tokens: 4 }
  const rows = [question, { ...reply, usage: { totalTokens: 20 } }, unpriced]
  const [unknown] = conversationTimeline(normalizeHistoryMessages(rows))
  assert.equal(unknown.usage.cost, undefined)
  assert.equal(render(unknown).match(/费用未知/g)?.length, 2)
  const [partial] = conversationTimeline(normalizeHistoryMessages([...rows, reply, history[1], { ...unpriced, model: 'free', cost: 0 }]))
  assert.equal(partial.usage.partialCost, true)
  assert.equal(partial.advisorUsage[0].partialCost, true)
  assert.match(render(partial), /已知费用 \$0\.002/)
  assert.match(render(partial), /free · 4 tok · \$0/)
})

test('overages and unverified results stay visible without carrying a timeout into the next reply', () => {
  let live = normalizeHistoryMessages([question, reply])
  live = liveMessages(live, { type: 'agent_settled', outcome: 'error', finalError: '顾问审阅超时' })
  live = liveMessages(live, { type: 'message_end', message: { ...question, timestamp: question.timestamp + 5000, content: 'new prompt' } })
  live = liveMessages(live, { type: 'agent_start' })
  const data = { ...advice, guided: { ...guided, calls: 9, status: 'unverified' } }
  live = liveMessages(live, { type: 'entry_appended', entry: { id: 'next', customType: 'pix-advisor', data } })
  live = liveMessages(live, { type: 'message_end', message: reply })
  live = liveMessages(live, { type: 'agent_settled', outcome: 'unknown' })
  const [old, fresh] = conversationTimeline(live)
  assert.match(old.error, /超时/)
  assert.equal(fresh.error, undefined)
  assert.equal(fresh.reply, 'done')
  assert.match(render(fresh), /未核验/)
  assert.match(render(fresh), /已超出提醒阈值/)
})

test('handoff is displayed as independent and never as advisor approval', () => {
  const data = { ...advice, guided: { ...guided, status: 'independent', style: 'autonomous', redirects: 1, checkpoints: 2, calls: 4 } }
  const recorded = normalizeHistoryMessages([question, { role: 'advisor_intervention', ...data }, reply])
  const [turn] = conversationTimeline(recorded)
  assert.equal(turn.guided.checkpoints, 2)
  assert.match(render(turn), /主模型独立答复，未经顾问验收/)
  assert.match(render(turn), /自主协作/)
  assert.match(render(turn), /调整方案/)
  assert.doesNotMatch(render(turn), /已通过/)
})

test('a rejected draft placeholder remains a work step, never part of the delivered reply', () => {
  const interim = { ...reply, entry_id: 'pending', pixGuidedInterim: true, content: [{ type: 'text', text: 'Review requested' }] }
  let live = normalizeHistoryMessages([question])
  for (const message of [interim, reply]) live = liveMessages(live, { type: 'message_end', message })
  for (const messages of [live, normalizeHistoryMessages([question, interim, reply])]) {
    const [turn] = conversationTimeline(messages)
    assert.equal(turn.reply, 'done')
    assert.equal(turn.steps[0].part.text, 'Review requested')
  }
})

test('executor plan cannot override guided snapshots but remains available on a new ordinary turn', () => {
  const manual = [{ title: 'Manual', status: 'pending' }]
  const plan = [{ role: 'assistant', content: [{ type: 'toolCall', id: 'p', name: 'pix_update_plan' }] },
    { role: 'toolResult', toolCallId: 'p', details: { pixTaskPlan: { version: 1, steps: manual } } }]
  const [a, b] = conversationTimeline(normalizeHistoryMessages([question, history[0], ...plan,
    { ...question, entry_id: 'u2' }, ...plan]))
  assert.deepEqual(a.plan, guided.steps)
  assert.deepEqual(b.plan, manual)
  assert.equal(b.guided, undefined)
})
