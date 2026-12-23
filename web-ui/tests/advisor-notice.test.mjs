import test from 'node:test'
import assert from 'node:assert/strict'
import { build } from 'esbuild'
import { fileURLToPath } from 'node:url'

const { outputFiles } = await build({
  stdin: {
    contents: `export { liveMessages } from './api/live'; export { normalizeHistoryMessages, assistantParts } from './api/chat'; export { conversationTimeline } from './api/turns'; export { isAdvisorPart, isAdvisorAdvicePart, isAdvisorAdoptedPart, isAdvisorCheckpointTool } from './components/advisorStep';`,
    resolveDir: fileURLToPath(new URL('../src/', import.meta.url)),
  },
  bundle: true,
  write: false,
  format: 'cjs',
  platform: 'node',
})
const mod = { exports: {} }
new Function('module', 'exports', outputFiles[0].text)(mod, mod.exports)
const { liveMessages, normalizeHistoryMessages, assistantParts, conversationTimeline, isAdvisorPart, isAdvisorAdvicePart, isAdvisorAdoptedPart, isAdvisorCheckpointTool } = mod.exports

test('advisor advice is a prominent work step, not a claimed main-model change', () => {
  const live = liveMessages([], {
    type: 'entry_appended',
    entry: { id: 'e1', customType: 'pix-advisor', data: { text: '先核对认证边界。', model: 'p/gpt-5' } },
  })
  assert.equal(live.length, 1)
  assert.equal(live[0].role, 'assistant')
  assert.deepEqual([live[0].parts[0].kind, live[0].parts[0].title], ['info', '顾问介入 · p/gpt-5'])
  assert.equal(live[0].parts[0].text, '先核对认证边界。')

  const quiet = liveMessages([], {
    type: 'entry_appended',
    entry: { id: 'e2', customType: 'pix-advisor', data: { text: '未发现问题', quiet: true } },
  })
  assert.equal(quiet.length, 0, 'no-concerns reviews do not add a prominent step')

  const step = { pix_step: 'advisor', title: '顾问介入 · p/gpt-5', body: '先核对认证边界。', ok: true }
  const history = normalizeHistoryMessages([
    { role: 'advisor_intervention', text: '先核对认证边界。', kind: 'initial', model: 'p/gpt-5', timestamp: 1 },
  ])
  assert.equal(history[0].role, 'assistant')
  assert.equal(history[0].parts[0].kind, 'info')
  assert.equal(history[0].parts[0].title, '顾问介入 · 任务总览 · p/gpt-5')

  const adoptedLive = liveMessages([], {
    type: 'entry_appended',
    entry: { id: 'e3', customType: 'pix-advisor-adopted', data: { text: '补上空输入边界测试' } },
  })
  assert.equal(adoptedLive[0].parts[0].title, '已采纳 · 顾问介入')
  const adoptedStep = { pix_step: 'advisor', title: '已采纳 · 顾问介入', body: '补上空输入边界测试', ok: true }
  const adoptedHistory = normalizeHistoryMessages([{
    role: 'assistant', stopReason: 'toolUse',
    content: [{ type: 'thinking', thinking: JSON.stringify(adoptedStep), pre_parsed_step: adoptedStep }],
  }])
  assert.equal(adoptedHistory[0].parts[0].title, '已采纳 · 顾问介入')

  const pending = assistantParts([{ type: 'toolCall', id: 't1', name: 'advisor_adopted', arguments: { change: '补上边界测试' } }])[0]
  assert.equal(isAdvisorPart(pending), true)
  assert.equal(isAdvisorAdvicePart(pending), false)
  assert.equal(isAdvisorAdoptedPart(pending), false, 'a pending tool call is not an adopted change')
  const refused = { ...pending, done: true, details: { adopted: false } }
  assert.equal(isAdvisorAdoptedPart(refused), false, 'a rejected adoption is not an adopted change')
  const confirmed = { ...pending, done: true, details: { adopted: true, change: '补上边界测试' } }
  assert.equal(isAdvisorAdoptedPart(confirmed), true)
  const checkpoint = assistantParts([{ type: 'toolCall', id: 'cp', name: 'advisor_checkpoint', arguments: { milestone: '登录接口完成' } }])[0]
  assert.equal(isAdvisorPart(checkpoint), true)
  assert.equal(isAdvisorCheckpointTool(checkpoint), true)
  assert.equal(isAdvisorAdoptedPart(checkpoint), false)

  // The same raw tool result must survive both live events and history reload.
  let liveState = liveMessages([], {
    type: 'tool_execution_start', toolCallId: 't1', toolName: 'advisor_adopted',
    args: { change: '补上边界测试' },
  })
  liveState = liveMessages(liveState, {
    type: 'tool_execution_end', toolCallId: 't1', toolName: 'advisor_adopted',
    result: { content: [{ type: 'text', text: '已记录采纳' }], details: { adopted: true, change: '补上边界测试' } },
    isError: false,
  })
  const livePart = liveState.find(message => message.role === 'assistant')?.parts.find(part => part.id === 't1')
  assert.equal(isAdvisorAdoptedPart(livePart), true)

  const historyTool = normalizeHistoryMessages([
    { role: 'assistant', content: [{ type: 'toolCall', id: 't1', name: 'advisor_adopted', arguments: { change: '补上边界测试' } }] },
    { role: 'toolResult', toolCallId: 't1', content: [{ type: 'text', text: '已记录采纳' }], details: { adopted: true, change: '补上边界测试' } },
  ]).find(message => message.role === 'assistant')?.parts.find(part => part.id === 't1')
  assert.equal(isAdvisorAdoptedPart(historyTool), true)

  const usageLive = liveMessages([], {
    type: 'entry_appended',
    entry: { id: 'u1', customType: 'pix-advisor-usage', data: { tokens: 8614, model: 'p/strong' } },
  })
  assert.deepEqual([usageLive[0].role, usageLive[0].tokens, usageLive[0].model], ['advisor_usage', 8614, 'p/strong'])
  const usageHistory = normalizeHistoryMessages([{ role: 'advisor_usage', tokens: 8614, model: 'p/strong', timestamp: 1 }])
  assert.deepEqual([usageHistory[0].role, usageHistory[0].tokens], ['advisor_usage', 8614])
  const usageLiveOther = liveMessages([], {
    type: 'entry_appended',
    entry: { id: 'u2', customType: 'pix-advisor-usage', data: { tokens: 1200, model: 'p/other' } },
  })
  const usageLiveSame = liveMessages([], {
    type: 'entry_appended',
    entry: { id: 'u3', customType: 'pix-advisor-usage', data: { tokens: 100, model: 'p/strong' } },
  })
  const turn = conversationTimeline([{ role: 'user', id: 'u', text: 'x' },
    usageLive[0], usageLiveOther[0], usageLiveSame[0]])[0]
  assert.deepEqual(turn.advisorUsage, [
    { model: 'p/strong', tokens: 8714 },
    { model: 'p/other', tokens: 1200 },
  ], 'usage is grouped per advisor model, not attributed to the last model')
})
