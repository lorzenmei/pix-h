import test from 'node:test'
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { build } from 'esbuild'
import { fileURLToPath } from 'node:url'

const { outputFiles } = await build({
  stdin: { contents: `
    import { renderToStaticMarkup } from 'react-dom/server'
    import { WorkSteps, formatLiveActivity } from '../components/WorkSteps'
    export { liveMessages, extractStreamingToolName, formatToolCallBytes } from './live'
    export { normalizeHistoryMessages } from './chat'
    export { conversationTimeline, activeToolName, formatTokens } from './turns'
    export { formatLiveActivity }
    export const renderWorkSteps = (turn, busy, finishing = false) =>
      renderToStaticMarkup(<WorkSteps turn={turn} busy={busy} finishing={finishing} follow={true} expandByDefault={false}/>)
    `,
    loader: 'tsx',
    resolveDir: fileURLToPath(new URL('../src/api/', import.meta.url)) },
  bundle: true, packages: 'external', jsx: 'automatic', write: false, format: 'cjs', platform: 'node',
})
const mod = { exports: {} }
const nodeRequire = createRequire(import.meta.url)
const testRequire = id => (id === 'dompurify' ? { default: { sanitize: s => s }, sanitize: s => s } : nodeRequire(id))
new Function('require', 'module', 'exports', outputFiles[0].text)(testRequire, mod, mod.exports)
const {
  liveMessages, extractStreamingToolName, formatToolCallBytes,
  normalizeHistoryMessages, conversationTimeline, activeToolName, formatTokens,
  formatLiveActivity, renderWorkSteps,
} = mod.exports

const text = text => ({ type: 'text', text })
const think = thinking => ({ type: 'thinking', thinking })
const tool = (id, name, args) => ({ type: 'toolCall', id, name, arguments: args })
const assistant = (content, stopReason, timestamp) => ({ role: 'assistant', content, stopReason, timestamp })
const firstPhase = [think('Plan'), text('Inspect the file'), tool('read-1', 'read', { path: 'README.md' })]
const result = { content: [text('Result')], details: { diff: '-old\n+new' } }
const start = 1732340000000
const user = { role: 'user', id: 'u0', text: 'Task one', at: start }

test('the latest AI plan controls Blueprint suggestions without executing a task', () => {
  const steps = [{title: 'Prepare data', status: 'pending'}, {title: 'Test', status: 'pending'}]
  let messages = [user]
  for (const suggestBlueprint of [true, false, undefined]) {
    const toolName = 'pix_update_plan', toolCallId = 'plan-' + String(suggestBlueprint)
    messages = liveMessages(messages, { type: 'message_end', message: assistant([tool(toolCallId, toolName, {})], 'toolUse') }, start + 1)
    messages = liveMessages(messages, { type: 'tool_execution_start', toolName, toolCallId }, start + 2)
    messages = liveMessages(messages, { type: 'tool_execution_end', toolName, toolCallId,
      result: { details: { pixTaskPlan: { version: 1, steps, suggestBlueprint } } } }, start + 3)
    const [turn] = conversationTimeline(messages)
    assert.deepEqual(turn.plan, steps)
    assert.equal(turn.suggestBlueprint, suggestBlueprint)
  }
})

test('live model/tool phases become one turn; only final text is the reply', () => {
  let messages = [user]
  const apply = (rec, ms = 1000) => { messages = liveMessages(messages, rec, start + ms) }
  const current = () => conversationTimeline(messages)[0]
  apply({ type: 'agent_start' })
  apply({ type: 'message_update', assistantMessageEvent: { type: 'thinking_delta', contentIndex: 0, delta: 'Plan' } })
  assert.equal(current().steps[0].reasoningLive, true)
  apply({ type: 'message_end', message: assistant(firstPhase, 'toolUse') })
  assert.equal(current().reply, '')
  const id = { toolCallId: 'read-1' }
  apply({ type: 'tool_execution_start', ...id, toolName: 'read' })
  apply({ type: 'tool_execution_update', ...id, partialResult: { content: [text('progress')] } })
  assert.equal(current().steps[2].part.output, 'progress')
  assert.equal(activeToolName(messages), 'read')
  apply({ type: 'tool_execution_end', ...id, result })
  apply({ type: 'agent_end' })
  apply({ type: 'message_end', message: assistant([think('Check'), text('Summary')], 'stop') }, 3000)
  apply({ type: 'agent_settled' }, 4100)
  const turn = current()
  assert.equal(conversationTimeline(messages).length, 1)
  assert.equal(turn.reply, 'Summary')
  assert.deepEqual(turn.steps.map(s => s.part.kind), ['thinking', 'text', 'tool', 'thinking'])
  assert.equal(turn.steps[2].part.output, 'Result')
  assert.equal(turn.steps[2].part.done, true)
  assert.equal(turn.startedAt, start)
  assert.equal(turn.endedAt, start + 4100)
  assert.equal(activeToolName(messages), undefined)
})

test('settle uses the server clock and later events do not extend the final elapsed time', () => {
  let messages = [user]
  const apply = (rec, ms) => { messages = liveMessages(messages, rec, start + ms) }
  // The browser catches up with events already buffered by the time the run settled.
  apply({ type: 'message_end', message: assistant(firstPhase, 'toolUse') }, 5000)
  apply({ type: 'message_end', message: assistant('Done', 'stop') }, 5100)
  const settle = { type: 'agent_settled', outcome: 'success', settledAt: start + 4100 }
  apply(settle, 5200)
  assert.equal(messages.at(-1).ended, settle.settledAt)
  assert.equal(messages.at(-1).streaming, false)
  assert.equal(conversationTimeline(messages)[0].endedAt, settle.settledAt)

  const settledMessages = messages
  apply({ type: 'agent_settled' }, 6000)
  assert.equal(messages, settledMessages)
  apply({ type: 'tool_execution_end', toolCallId: 'read-1', result }, 6100)
  apply({ type: 'tool_execution_end', toolCallId: 'event-only', result }, 6200)
  assert.equal(conversationTimeline(messages)[0].endedAt, settle.settledAt)
})

test('missing, malformed and implausible settle timestamps fall back to receipt time', () => {
  const now = start + 5000
  const messages = liveMessages([user], { type: 'agent_start' }, start)
  for (const settledAt of [undefined, null, 0, -1, NaN, Infinity, now - 0.5, String(now),
    new Date(now).toISOString(), start / 1000, now + 1, 8.64e15 + 1]) {
    const [turn] = conversationTimeline(liveMessages(messages, { type: 'agent_settled', settledAt }, now))
    assert.equal(turn.endedAt, now, `invalid settledAt: ${settledAt}`)
  }
})

test('restored turns keep the same step order, metadata and tool results', () => {
  const messages = normalizeHistoryMessages([
    { role: 'user', content: user.text, timestamp: new Date(start).toISOString() },
    assistant(firstPhase, 'toolUse', start / 1000 + 1),
    { role: 'toolResult', toolCallId: 'read-1', ...result, timestamp: start + 2000 },
    assistant([think('Check'), text('Summary')], 'stop', start + 4100),
    { role: 'user', content: 'Next task' },
    assistant([tool('read-1', 'edit')], 'toolUse'),
    { role: 'toolResult', toolCallId: 'read-1', content: 'edit error', isError: true },
    assistant('Done', 'stop'),
  ])
  const [first, second] = conversationTimeline(messages)
  assert.equal(first.endedAt - first.startedAt, 4100)
  assert.equal(first.reply, 'Summary')
  assert.deepEqual(first.steps.map(s => s.part.kind), ['thinking', 'text', 'tool', 'thinking'])
  assert.equal(first.steps[2].part.diff, result.details.diff)
  assert.equal(first.steps[2].part.output, 'Result')
  assert.equal(second.steps[0].part.output, 'edit error')
  assert.equal(second.steps[0].part.isError, true)
  assert.equal(second.reply, 'Done')
})

test('standalone manual compression never extends a finished turn or adds usage', () => {
  const rows = [{ role: 'user', content: 'task', timestamp: start },
    { ...assistant([text('Done')], 'stop', start + 10000), usage: { totalTokens: 10 } },
    { ...assistant([think(JSON.stringify({ pix_step: 'compaction', title: 'Context compacted', body: 'Summary' }))], 'toolUse'),
      standalone_compaction: true, compaction_elapsed_ms: 3200, entry_timestamp: start + 610000, usage: { totalTokens: 300 } }]
  const [turn, notice] = conversationTimeline(normalizeHistoryMessages(rows))
  assert.equal(turn.endedAt - turn.startedAt, 10000)
  assert.equal(turn.usage.total, 10)
  assert.equal(turn.steps.length, 0)
  assert.equal(notice.kind, 'notice')
  assert.deepEqual(notice.compaction, { summary: 'Summary', elapsedMs: 3200 })
})

test('final-only adapters, failure, and legacy Pix compaction cards', () => {
  let messages = [user]
  const apply = rec => { messages = liveMessages(messages, rec) }
  apply({ type: 'message_update', assistantMessageEvent: { type: 'thinking_delta', delta: 'Plan' } })
  apply({ type: 'message_end', message: assistant('Summary', 'stop') })
  assert.equal(conversationTimeline(messages)[0].steps[0].part.text, 'Plan')
  assert.equal(conversationTimeline(messages)[0].reply, 'Summary')
  messages.push({ ...user, id: 'u1' })
  apply({ type: 'message_end', message: { ...assistant([], 'error'), errorMessage: 'model unavailable' } })
  assert.equal(conversationTimeline(messages)[1].error, undefined)
  apply({ type: 'agent_settled' }) // Legacy servers do not supply finalError/outcome.
  assert.equal(conversationTimeline(messages)[1].error, 'model unavailable')
  const raw = [assistant([think(JSON.stringify({ pix_step: 'compaction', title: 'Compacted', body: 'Summary' }))], 'toolUse')]
  assert.equal(conversationTimeline(normalizeHistoryMessages(raw))[0].steps[0].part.kind, 'info')
})

test('Pi retry attempts stay provisional and a recovered tool phase continues the same turn', () => {
  let messages = [user]
  const apply = (type, fields = {}) => { messages = liveMessages(messages, { type, ...fields }) }
  const current = () => conversationTimeline(messages)[0]
  apply('agent_start')
  apply('message_end', { message: { ...assistant('Truncated draft', 'error'), errorMessage: 'gateway timeout' } })
  assert.equal(current().error, undefined)
  assert.equal(current().reply, '')
  apply('agent_end', { willRetry: true })
  apply('auto_retry_start', { attempt: 1, maxAttempts: 3, delayMs: 300, errorMessage: 'gateway timeout' })
  assert.equal(formatLiveActivity(current().liveActivity, true), '自动重试 1/3 · 退避 0.3s')

  apply('agent_start')
  apply('message_start', { message: assistant([]) })
  assert.equal(formatLiveActivity(current().liveActivity), '等待模型响应')
  apply('message_update', { assistantMessageEvent: { type: 'thinking_start' } })
  assert.equal(formatLiveActivity(current().liveActivity), '思考中')
  apply('message_end', { message: assistant(firstPhase, 'toolUse') })
  apply('auto_retry_end', { success: true, attempt: 1 })
  apply('tool_execution_start', { toolCallId: 'read-1', toolName: 'read' })
  assert.equal(formatLiveActivity(current().liveActivity), '执行工具 read')
  apply('tool_execution_end', { toolCallId: 'read-1', result })
  apply('message_end', { message: assistant('Recovered', 'stop') })
  apply('agent_end', { willRetry: false })
  apply('agent_settled', { outcome: 'success' })
  assert.equal(conversationTimeline(messages).length, 1)
  assert.equal(current().error, undefined)
  assert.equal(current().liveActivity, undefined)
  assert.equal(current().reply, 'Recovered')
})

test('exhausted retries, non-retryable errors and cancellation use the settlement outcome', () => {
  const event = (messages, type, fields) => liveMessages(messages, { type, ...fields })
  const error = messages => conversationTimeline(messages)[0].error
  const first = event([user], 'message_end', { message: { ...assistant([], 'error'), errorMessage: 'first attempt' } })
  const retrying = event(first, 'auto_retry_start', { attempt: 1, maxAttempts: 1 })
  const restarted = event(retrying, 'agent_start')
  const failed = event(restarted, 'message_end', { message: { ...assistant([], 'error'), errorMessage: 'last recorded attempt' } })
  const exhausted = event(failed, 'auto_retry_end', { success: false, attempt: 1, finalError: 'Pi retry result' })
  assert.equal(error(exhausted), undefined)
  assert.equal(error(event(exhausted, 'agent_settled', { outcome: 'error', finalError: 'Server final error' })), 'Server final error')
  assert.equal(error(event(exhausted, 'agent_settled', { outcome: 'error' })), 'Pi retry result')
  assert.equal(error(event(failed, 'agent_settled', { outcome: 'error' })), 'last recorded attempt')
  assert.equal(error(event([user], 'agent_settled', { outcome: 'error', finalError: 'No message event' })), 'No message event')
  assert.equal(error(event([user], 'agent_settled', { outcome: 'error' })), '')
  const cancelled = event(failed, 'auto_retry_end', { success: false, attempt: 1, finalError: 'Retry cancelled' })
  assert.equal(error(event(cancelled, 'agent_settled', { outcome: 'aborted' })), undefined)
  assert.equal(error(event(cancelled, 'agent_settled', { aborted: true })), undefined)
  assert.equal(error(event(failed, 'agent_settled', { outcome: 'success' })), undefined)
})

test('live entry_appended and history pix_turn_changes populate deduplicated ChatTurn.changeIds', () => {
  const idA = '11111111-1111-4111-8111-111111111111'
  const idB = '22222222-2222-4222-8222-222222222222'
  const idC = '33333333-3333-4333-8333-333333333333'

  let messages = [user]
  const apply = (rec, ms = 1000) => { messages = liveMessages(messages, rec, start + ms) }
  apply({ type: 'agent_start' })
  apply({ type: 'message_end', message: assistant([tool('edit-1', 'edit', { path: 'a.ts' })], 'toolUse') })
  apply({ type: 'tool_execution_start', toolCallId: 'edit-1', toolName: 'edit' })
  assert.equal(activeToolName(messages), 'edit')
  apply({ type: 'tool_execution_end', toolCallId: 'edit-1', result })
  apply({ type: 'message_end', message: assistant([text('Updated a.ts')], 'stop') }, 2000)
  // Unrelated custom entry is ignored
  apply({ type: 'entry_appended', entry: { id: 'e0', customType: 'other', data: { changeId: idC } } }, 2100)
  // Live pix-turn-changes arrives before agent_settled
  apply({ type: 'entry_appended', entry: { id: 'e1', customType: 'pix-turn-changes', data: { changeId: idA } } }, 2200)
  apply({ type: 'agent_settled' }, 2500)
  // Duplicate + additional changeIds arriving after agent_settled still attach to the same turn
  apply({ type: 'entry_appended', entry: { id: 'e2', customType: 'pix-turn-changes', data: { changeIds: [idA, idB] } } }, 2600)

  const [liveTurn] = conversationTimeline(messages)
  assert.equal(liveTurn.reply, 'Updated a.ts')
  assert.equal(liveTurn.endedAt, start + 2500)
  assert.equal(activeToolName(messages), undefined)
  assert.deepEqual(liveTurn.changeIds, [idA, idB])

  // History normalization supports both change_id and change_ids
  const restored = normalizeHistoryMessages([
    { role: 'user', content: 'First', timestamp: start },
    assistant([text('Done first')], 'stop', start + 1000),
    { role: 'pix_turn_changes', change_id: idA },
    { role: 'pix_turn_changes', change_ids: [idA, idB] },
    { role: 'user', content: 'Second', timestamp: start + 2000 },
    assistant([text('Done second')], 'stop', start + 3000),
    { role: 'pix_turn_changes', change_id: idC },
  ])
  const [t1, t2] = conversationTimeline(restored)
  assert.equal(t1.reply, 'Done first')
  assert.deepEqual(t1.changeIds, [idA, idB])
  assert.equal(t2.reply, 'Done second')
  assert.deepEqual(t2.changeIds, [idC])
})

test('streaming toolcall byte progress, live activity transitions, and dual-ring WorkSteps layout', () => {
  assert.equal(formatToolCallBytes(256), '256 B')
  assert.equal(formatToolCallBytes(8192), '8.0 KB')
  assert.equal(
    extractStreamingToolName({ contentIndex: 1, partial: { content: [{ type: 'thinking' }, { type: 'toolCall', name: 'bash' }] } }),
    'bash',
  )

  let messages = [user]
  const apply = (rec, ms = 1000) => { messages = liveMessages(messages, rec, start + ms) }
  const current = () => conversationTimeline(messages)[0]

  apply({ type: 'agent_start' }, 100)
  assert.equal(formatLiveActivity(current().liveActivity), '等待模型响应')

  apply({ type: 'message_update', assistantMessageEvent: { type: 'thinking_delta', contentIndex: 0, delta: 'Analyzing…' } }, 200)
  assert.equal(formatLiveActivity(current().liveActivity), '思考中')

  // toolcall_start + toolcall_delta accumulate byte count like native Pix
  apply({
    type: 'message_update',
    assistantMessageEvent: { type: 'toolcall_start', contentIndex: 1, partial: { content: [{ type: 'thinking' }, { type: 'toolCall', name: 'write' }] } },
  }, 300)
  assert.equal(formatLiveActivity(current().liveActivity), '准备工具: write')

  apply({
    type: 'message_update',
    assistantMessageEvent: { type: 'toolcall_delta', contentIndex: 1, delta: 'x'.repeat(256) },
  }, 400)
  assert.equal(formatLiveActivity(current().liveActivity), '准备工具: write (256 B)')

  apply({
    type: 'message_update',
    assistantMessageEvent: { type: 'toolcall_delta', contentIndex: 1, delta: 'y'.repeat(7936) },
  }, 500)
  assert.equal(formatLiveActivity(current().liveActivity), '准备工具: write (8.0 KB)')

  // Verify WorkSteps renders head ring -> trace -> tail ring -> live status -> quip below tail ring
  const liveHtml = renderWorkSteps(current(), true, false)
  const headIdx = liveHtml.indexOf('work-head-ring')
  const traceIdx = liveHtml.indexOf('work-trace')
  const tailIdx = liveHtml.indexOf('work-tail-ring')
  const statusIdx = liveHtml.indexOf('准备工具: write (8.0 KB)')
  const quipIdx = liveHtml.indexOf('work-quip')
  assert.ok(headIdx >= 0 && traceIdx > headIdx && tailIdx > traceIdx && statusIdx > tailIdx && quipIdx > statusIdx,
    `Unexpected order in WorkSteps HTML: head=${headIdx} trace=${traceIdx} tail=${tailIdx} status=${statusIdx} quip=${quipIdx}`)

  // tool execution & compaction transitions
  apply({ type: 'tool_execution_start', toolCallId: 't1', toolName: 'bash' }, 600)
  assert.equal(formatLiveActivity(current().liveActivity), '执行工具 bash')
  apply({ type: 'tool_execution_end', toolCallId: 't1', result }, 700)
  assert.equal(formatLiveActivity(current().liveActivity), '等待模型响应')
  apply({ type: 'auto_compaction_start' }, 800)
  assert.equal(formatLiveActivity(current().liveActivity), '上下文压缩中')
  apply({ type: 'auto_retry_start', attempt: 1, maxAttempts: 3, delayMs: 2000, errorMessage: 'rate limit' }, 900)
  assert.equal(formatLiveActivity(current().liveActivity), '自动重试 1/3 · 退避 2s')
  const retryHtml = renderWorkSteps(current(), true, true)
  assert.match(retryHtml, /work-summary.*自动重试.*work-live-status[^>]*>自动重试 1\/3 · 退避 2s/)
  assert.doesNotMatch(retryHtml, /正在收尾|rate limit/)
  apply({ type: 'auto_retry_start', attempt: '2', maxAttempts: -3, delayMs: Infinity }, 1000)
  assert.equal(formatLiveActivity(current().liveActivity), '自动重试')

  // Settle clears live activity and hides both rings + quip
  apply({ type: 'agent_settled' }, 1200)
  assert.equal(current().liveActivity, undefined)
  const doneHtml = renderWorkSteps(current(), false, false)
  assert.doesNotMatch(doneHtml, /work-head-ring|work-tail-ring|work-quip|work-live-bar/)

  // StepCard uses check/cross icons instead of verbose "已完成"/"失败" text columns
  let stepMsgs = [
    user,
    ...normalizeHistoryMessages([
      assistant([tool('ok-1', 'read', { path: 'a.py' }), tool('err-1', 'bash', { command: 'false' })], 'toolUse'),
      { role: 'toolResult', toolCallId: 'ok-1', content: 'ok', isError: false },
      { role: 'toolResult', toolCallId: 'err-1', content: 'boom', isError: true },
    ]),
  ]
  const stepTurn = conversationTimeline(stepMsgs)[0]
  const stepsHtml = renderWorkSteps(stepTurn, false, false)
  // expandByDefault=false hides trace; verify with busy=true or expanded helper — test directly via expandByDefault
  assert.ok(stepTurn.steps.length === 2)
  assert.match(renderWorkSteps(stepTurn, true, false), /step-status-ok[^>]*title="已完成"/)
  assert.match(renderWorkSteps(stepTurn, true, false), /step-status-err[^>]*title="失败"/)
  assert.doesNotMatch(renderWorkSteps(stepTurn, true, false), />已完成</)
  assert.doesNotMatch(renderWorkSteps(stepTurn, true, false), />失败</)
})

test('turn summary accumulates total consumed tokens across phases and renders ⇅ tok only after completion', () => {
  assert.equal(formatTokens(856), '856 tok')
  assert.equal(formatTokens(40812), '40.8K tok')
  assert.equal(formatTokens(1_240_000), '1.24M tok')
  assert.equal(formatTokens(12_300_000), '12.3M tok')

  let messages = [user]
  const apply = (rec, ms = 1000) => { messages = liveMessages(messages, rec, start + ms) }
  apply({ type: 'agent_start' }, 0)
  apply({
    type: 'message_end',
    message: {
      ...assistant(firstPhase, 'toolUse'),
      usage: { input: 11500, output: 300, cacheRead: 10000, cacheWrite: 0, totalTokens: 21800 },
    },
  }, 2000)
  apply({ type: 'tool_execution_end', toolCallId: 'read-1', result }, 3000)
  apply({
    type: 'message_end',
    message: {
      ...assistant([think('Check'), text('Done')], 'stop'),
      usage: { input: 2500, output: 500, cacheRead: 16000, cacheWrite: 0 }, // sum = 19000
    },
  }, 5000)
  apply({ type: 'agent_settled' }, 6000)

  const [liveTurn] = conversationTimeline(messages)
  assert.equal(liveTurn.usage.total, 40800)
  assert.equal(liveTurn.usage.input, 14000)
  assert.equal(liveTurn.usage.output, 800)
  assert.equal(liveTurn.usage.cacheRead, 26000)

  // While busy, summary header does NOT append final ⇅ tok yet; after completion it shows "· ⇅ 40.8K tok"
  assert.doesNotMatch(renderWorkSteps(liveTurn, true, false), /⇅ 40\.8K[\s\u00A0]tok/)
  const settledHtml = renderWorkSteps(liveTurn, false, false)
  assert.match(settledHtml, /已思考并执行.*· 6s · ⇅ 40\.8K[\s\u00A0]tok/)

  // Restored history also accumulates per-turn token usage identically
  const restored = normalizeHistoryMessages([
    { role: 'user', content: 'Hist', timestamp: start },
    { ...assistant(firstPhase, 'toolUse', start + 1000), usage: { totalTokens: 15000, input: 10000, output: 5000 } },
    { role: 'toolResult', toolCallId: 'read-1', ...result, timestamp: start + 2000 },
    { ...assistant([text('Final')], 'stop', start + 3000), usage: { totalTokens: 25800, input: 20000, output: 5800 } },
  ])
  const [histTurn] = conversationTimeline(restored)
  assert.equal(histTurn.usage.total, 40800)
  assert.match(renderWorkSteps(histTurn, false, false), /⇅ 40\.8K[\s\u00A0]tok/)
})
