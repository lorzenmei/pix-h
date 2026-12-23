import assert from 'node:assert/strict'
import { once } from 'node:events'
import { createServer } from 'node:http'
import test from 'node:test'
import coordinator from '../assets/extensions/request_coordinator.mjs'

test('compaction metadata follows the active journal leaf, never a previous summary or a failed run', async () => {
  const events = new Map(), saved = []
  coordinator({ on: (name, handler) => events.set(name, handler), appendEntry: (name, data) => saved.push({ name, data }) })
  const before = () => events.get('session_before_compact')({ signal: new AbortController().signal })
  before()
  await events.get('session_compact_failed')({})
  assert.equal(saved.length, 0)
  for (const reason of ['manual', 'threshold']) {
    before()
    await events.get('session_compact')({ reason, compactionEntry: { id: 'old' } }, {
      sessionManager: { getLeafEntry: () => ({ id: reason, type: 'compaction' }) },
    })
    const { name, data } = saved.at(-1)
    assert.equal(name, 'pix-compaction-time')
    assert.equal(data.id, reason)
    assert.equal(data.manual, reason === 'manual')
    assert.ok(Number.isInteger(data.elapsedMs) && data.elapsedMs >= 0)
  }
  assert.equal(saved.length, 2)
})

for (const physical of [false, true]) test(`manual compaction phases follow actual admission (${physical ? 'runtime' : 'legacy hook'})`, { timeout: 5000 }, async () => {
  let attempts = 0
  const broker = createServer((req, res) => {
    req.resume()
    const reply = req.url === '/acquire' ? (++attempts === 1 ? { state: 'queued' }
      : { state: 'granted', lease_id: 'fixture' }) : {}
    res.end(JSON.stringify(reply))
  })
  broker.listen(0, '127.0.0.1')
  await once(broker, 'listening')
  const env = { PIX_REQUEST_COORDINATOR_URL: `http://127.0.0.1:${broker.address().port}`,
    PIX_REQUEST_COORDINATOR_TOKEN: 'fixture' }
  const prior = Object.keys(env).map(key => [key, process.env[key]])
  Object.assign(process.env, env)
  const handlers = new Map(), phases = []
  coordinator({ on: (name, handler) => handlers.set(name, handler) })
  const model = { baseUrl: 'https://example.test/v1', id: 'fixture' }
  const getApiKeyAndHeaders = async () => ({ apiKey: 'fixture' })
  const stream = (_model, _context, options) => {
    const result = options.transformHeaders({}).then(() => ({ stopReason: 'stop' }))
    return { result: () => result }
  }
  const registry = physical ? { getAuth: async () => ({ auth: await getApiKeyAndHeaders() }),
    stream, streamSimple: stream } : { getApiKeyAndHeaders }
  const ctx = { model, modelRegistry: registry, ui: { setStatus: (key, phase) => phases.push([key, phase]) } }
  const signal = new AbortController().signal
  try {
    handlers.get('session_start')({}, ctx)
    handlers.get('session_before_compact')({ signal, reason: 'manual' }, ctx)
    const send = () => physical ? registry.streamSimple(model, {}, { signal }).result()
      : handlers.get('before_provider_headers')({ headers: {} }, ctx)
    await send()
    await handlers.get('session_compact')({ reason: 'manual' }, ctx)
    assert.deepEqual(phases, ['queued', 'summarizing', 'saving'].map(phase => ['pix-manual-compact', phase]))
    await send() // a later, unrelated request using the old signal cannot update the card
    assert.equal(phases.length, 3)
  } finally {
    await handlers.get('session_shutdown')({}, ctx)
    for (const [key, value] of prior) {
      if (value === undefined) delete process.env[key]
      else process.env[key] = value
    }
    broker.closeAllConnections()
    await new Promise(resolve => broker.close(resolve))
  }
})
