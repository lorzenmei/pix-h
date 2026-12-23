import test from 'node:test'
import assert from 'node:assert/strict'
import { build } from 'esbuild'
import { fileURLToPath } from 'node:url'

const { outputFiles } = await build({
  stdin: { contents: `export * from './history'; export * from './chat'; export * from './turns'; export * from './live';`,
    resolveDir: fileURLToPath(new URL('../src/api/', import.meta.url)) },
  bundle: true, write: false, format: 'esm', platform: 'node',
})
const api = await import(`data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString('base64')}`)
const start = 1797235000000
const user = (id, t, extra) => ({ role: 'user', entry_id: id, checkpoint_id: id, timestamp: t, content: id, ...extra })
const reply = (id, t, extra) => ({ role: 'assistant', entry_id: id, checkpoint_id: id, timestamp: t, content: id, ...extra })

test('a persisted tail upgrades live bubbles in place and keeps earlier pages and pending output', () => {
  const [older, issued, answer] = api.normalizeHistoryMessages([user('u0', start), user('u1', start + 2000), reply('a1', start + 4000)])
  const live = [{ ...issued, entryId: undefined, checkpointId: undefined, id: 'render-user' },
    { ...answer, entryId: undefined, checkpointId: undefined, id: 'render-answer', elapsedMs: 5100, settled: true },
    { id: 'pending', role: 'assistant', parts: [], streaming: true }]
  const merged = api.mergeHistoryTail([older, ...live], [issued, answer])
  assert.deepEqual(merged.map(m => m.id), ['hist-u0', 'render-user', 'render-answer', 'pending'])
  assert.equal(merged[2].checkpointId, 'a1')
  assert.equal(merged[2].elapsedMs, 5100)
  assert.equal(merged[3], live[2])
  assert.equal(api.prependHistoryPage(merged, [issued])[0], older)
})

test('journal refresh neither promotes a retry attempt nor overrides an explicit settlement', () => {
  const rawUser = user('u1', start)
  const rawAttempt = reply('a1', start + 1500, { content: [], stopReason: 'error', errorMessage: 'attempt error' })
  const [question] = api.normalizeHistoryMessages([rawUser])
  let live = api.liveMessages([question], { type: 'message_end', message: rawAttempt }, start + 1500)
  live = api.liveMessages(live, { type: 'auto_retry_start', attempt: 1, maxAttempts: 3 }, start + 1600)
  const journal = api.normalizeHistoryMessages([rawUser, rawAttempt])
  const active = api.mergeHistoryTail(live, journal)
  const current = messages => api.conversationTimeline(messages)[0]
  assert.equal(current(active).error, undefined)
  assert.equal(current(active).liveActivity.kind, 'retrying')
  for (const [outcome, finalError] of [['error', 'authoritative terminal error'], ['aborted', undefined]]) {
    const settled = api.liveMessages(active, { type: 'agent_settled', outcome, finalError }, start + 2200)
    assert.equal(current(api.mergeHistoryTail(settled, journal)).error, finalError)
  }

  // Pi can omit a retried attempt from the projection. Its remaining live row must not
  // mask the final outcome even when upgrading the journal moves that row to the tail.
  const rawFinal = reply('a2', start + 3500, { content: [], stopReason: 'error', errorMessage: 'final attempt' })
  live = api.liveMessages(live, { type: 'message_end', message: rawFinal }, start + 3500)
  live = api.liveMessages(live, { type: 'agent_settled', outcome: 'error', finalError: 'confirmed final error' }, start + 4000)
  const merged = api.mergeHistoryTail(live, api.normalizeHistoryMessages([rawUser, rawFinal]))
  assert.equal(current(merged).error, 'confirmed final error')
  assert.equal(current(merged).liveActivity, undefined)
  assert.equal(merged.length, 2)
})

test('restored turns use the last model result, not a prior error or an advisor card', () => {
  const failed = reply('a1', start + 1000, { content: [], stopReason: 'error', errorMessage: 'provider error' })
  const adopted = reply('advisor', start + 2000, { stopReason: 'toolUse', content: [{
    type: 'thinking', thinking: '{"pix_step":"advisor","body":"Advice"}',
  }] })
  const result = (...rows) => api.conversationTimeline(api.normalizeHistoryMessages([user('u1', start), ...rows]))[0]
  assert.equal(result(failed, adopted).error, 'provider error')
  assert.equal(result(failed, adopted, reply('a2', start + 3500)).error, undefined)
  assert.equal(result(failed, reply('a2', start + 3500, { content: [], stopReason: 'aborted', errorMessage: 'Request cancelled' })).error, undefined)
})

test('restored timings prefer journal completion or provider duration, and steer is part of the same turn', () => {
  const [turn, separate] = api.conversationTimeline(api.normalizeHistoryMessages([
    user('u1', start), user('u2', start + 3000, { steering: true }),
    reply('a2', start + 7000, { entry_timestamp: new Date(start + 12_000).toISOString(), model: 'real-model', provider: 'p', thinkingLevel: 'high' }),
    user('u3', start + 18_000), reply('a3', start + 19_000, { durationMs: 4000 }),
  ]))
  assert.equal(turn.steers[0].checkpointId, 'u2')
  assert.equal(turn.replyCheckpoint, 'a2')
  assert.equal(api.turnElapsed(turn), 12_000)
  assert.equal(api.turnModelLabel(turn), 'real-model · p')
  assert.equal(api.turnElapsed(separate), 5000)
  assert.equal(api.turnModelLabel(separate), '')
})

test('adopted active partial replaces a delta already delivered to the same view', () => {
  const rec = type => ({ type, assistantMessageEvent: { type: 'text_delta', contentIndex: 0, delta: 'world' } })
  const first = api.liveMessages([], rec('message_update'), start + 3000)
  const snapshot = api.liveMessages(first, { type: 'assistant_snapshot', runStartedAt: start,
    parts: [{ kind: 'text', id: 'block-0', text: 'Hello world' }] }, start + 3100)
  assert.equal(snapshot[0].id, first[0].id)
  assert.equal(api.conversationTimeline(snapshot)[0].reply, 'Hello world')
  assert.equal(api.conversationTimeline(snapshot)[0].startedAt, start)
})

test('journal reconciliation does not double count already displayed advisor usage', () => {
  const usage = { type: 'entry_appended', entry: { id: 'ad1', customType: 'pix-advisor-usage', data: { model: 'reviewer', tokens: 40 } } }
  const [question] = api.normalizeHistoryMessages([user('u1', start)])
  const current = api.liveMessages([question], usage, start + 1500)
  const journal = api.normalizeHistoryMessages([user('u1', start), {
    role: 'advisor_usage', entry_id: 'synthetic:ad1#0', model: 'reviewer', tokens: 40, timestamp: start + 1500,
  }])
  const merged = api.mergeHistoryTail(current, journal)
  assert.equal(api.conversationTimeline(merged)[0].advisorUsage[0].tokens, 40)
  assert.strictEqual(api.liveMessages(merged, usage, start + 1600), merged)
})

test('remote prompt acknowledgement and native echo produce one user bubble', () => {
  const raw = { role: 'user', timestamp: start, content: 'do the thing' }
  const echoed = api.liveMessages([], { type: 'message_end', message: raw }, start)
  const announced = api.announceLiveUser(echoed, { role: 'user', id: 'remote', text: 'do the thing', at: start + 10 })
  assert.equal(announced.length, 1)
  assert.equal(announced[0].nativeAt, start)
  const back = api.liveMessages(api.announceLiveUser([], { role: 'user', id: 'remote', text: 'do the thing', at: start }),
    { type: 'message_end', message: raw }, start + 10)
  assert.equal(back.length, 1)
  assert.equal(back[0].id, 'remote')
})
