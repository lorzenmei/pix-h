import test from 'node:test'
import assert from 'node:assert/strict'
import coordinator from '../assets/extensions/request_coordinator.mjs'

// A synthetic provider, no credentials, HTTP or model calls. Exercise both wrapped entry points.
test('forward provider response and physical model to Pi 1.10 and 1.11 callbacks', async t => {
  const old = { ...process.env }
  const env = { PIX_REQUEST_COORDINATOR_URL: 'http://127.0.0.1:1', PIX_REQUEST_COORDINATOR_TOKEN: 'fixture' }
  Object.assign(process.env, env)
  t.after(() => {
    for (const key of Object.keys(env)) {
      if (old[key] === undefined) delete process.env[key]
      else process.env[key] = old[key]
    }
  })
  const handlers = new Map()
  coordinator({ on: (name, handler) => handlers.set(name, handler) })
  const requested = { provider: 'custom', api: 'openai-completions', id: 'test' }
  const physical = { ...requested, id: 'resolved' }
  const response = { status: 200, headers: {} }
  function stream(_model, { omitModel }, options) {
    const result = (omitModel ? options.onResponse(response) : options.onResponse(response, physical))
      .then(() => ({ stopReason: 'stop' }))
    return { result: () => result }
  }
  const runtime = { getAuth() { throw Error('unexpected auth') }, stream, streamSimple: stream }
  const ctx = { modelRegistry: { runtime } }
  handlers.get('session_start')({}, ctx)
  t.after(() => handlers.get('session_shutdown')({}, ctx))
  for (const method of ['streamSimple', 'stream']) {
    let seen
    await runtime[method](requested, {}, { onResponse: r => { seen = r } }).result()
    assert.equal(seen, response)
    for (const omitModel of [false, true]) {
      seen = null
      await runtime[method](requested, { omitModel }, { onResponse: async (r, model) => {
        assert.equal(model.api, 'openai-completions')
        assert.equal(r, response)
        seen = model
      } }).result()
      assert.equal(seen, omitModel ? requested : physical)
    }
    await assert.rejects(runtime[method](requested, {}, { onResponse() { throw Error('callback failed') } }).result(), /callback failed/)
  }
})
