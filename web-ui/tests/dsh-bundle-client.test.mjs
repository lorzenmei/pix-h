import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

// Load the real kernel, but supply all DSH modules and network responses in memory.
const { outputFiles } = await build({
  stdin: {
    contents: `export * from './dshModuleLoader'; export { globalSlots } from './slots'`,
    resolveDir: fileURLToPath(new URL('../src/kernel/', import.meta.url)),
  },
  bundle: true, write: false, platform: 'node', packages: 'external', format: 'cjs',
})

function fixture(modules) {
  const loader = {}
  new Function('module', 'require', outputFiles[0].text)(loader, createRequire(import.meta.url))
  const { globalSlots, syncDshRuntimePlugins, unloadDshRuntimePlugin } = loader.exports
  const reports = [], requests = []
  global.window = { setTimeout, clearTimeout, location: { origin: '' } }
  global.document = {
    createElement: () => ({ remove() {} }),
    head: { appendChild(script) {
      const id = script.src.slice(1).split('?')[0]
      requests.push(id)
      if (!modules[id]) return script.onerror()
      window.__ModuleLoader__.load({ id, factory: () => modules[id] })
      script.onload()
    } },
  }
  global.fetch = async (_, options) => reports.push(JSON.parse(options.body))
  return {
    sync: (...plugins) => syncDshRuntimePlugins(plugins, {}), unload: unloadDshRuntimePlugin,
    settings: () => globalSlots.entries('settings.section').map(e => e.pluginId), reports, requests,
  }
}

const child = (name, props = {}) => ({
  id: `bundle-${name}`, entry_id: name, npm_name: name, version: '1', enabled: true,
  has_client: true, client_url: `/${name}`, client_revision: 'a', ...props,
})
const bundle = (...bundle_entries) => ({ ...child('parent'), id: 'parent', bundle_entries })

test('npm and service dependencies order apply, revisions and parent unload replace the entire lifetime', async () => {
  const events = []
  let version = 1, oldCtx
  const f = fixture({
    consumer: { inject: { required: ['data', 'remote.commands'], optional: ['optional'] }, apply(ctx) {
      events.push(`consume:${ctx.get('data')}`)
      ctx.slots.register({ name: 'settings.section' }, () => null)
      return () => events.push(`dispose:${ctx.data}`)
    } },
    provider: { async apply(ctx) {
      oldCtx = ctx
      await Promise.resolve()
      events.push(`provide:${version}`)
      ctx.provide('data', version)
      return () => events.push(`remove:${ctx.data}`)
    } },
    last: { apply(ctx) { events.push(`last:${ctx.data}`) } },
  })
  const p = bundle(child('last', { client_inject: ['consumer'] }), child('consumer'),
    child('provider', { client_inject: ['@deepseek-ai/dsh-client-locale'], runtime_status: 'partial' }))
  await f.sync(p)
  await f.sync(p)
  assert.deepEqual(f.requests, ['consumer', 'provider', 'last'])
  assert.deepEqual(f.reports.map(r => r.id), ['bundle-provider', 'bundle-consumer', 'bundle-last'])
  assert.ok(f.reports.every(r => r.status === 'mounted' && r.client_revision === 'a'))
  assert.deepEqual(f.settings(), ['dsh-sidecar:bundle-consumer'])
  const previous = oldCtx
  version = 2
  p.bundle_entries[2].client_revision = 'b'
  await f.sync(p)
  assert.deepEqual(events, ['provide:1', 'consume:1', 'last:1', 'dispose:1', 'remove:1',
    'provide:2', 'consume:2', 'last:2'])
  assert.deepEqual(f.settings(), ['dsh-sidecar:bundle-consumer'])
  f.unload('parent')
  previous.provide('data', 'stale')
  previous.slots.register({ name: 'settings.section' }, () => null)
  assert.equal(oldCtx.data, undefined)
  assert.deepEqual(f.settings(), [])
  await f.sync(p)
  p.enabled = false
  await f.sync(p)
  assert.deepEqual(f.settings(), [])
  assert.equal(oldCtx.get('data'), undefined)
})

test('bad declarations, cycles, unavailable clients and missing services are isolated', async () => {
  const ok = { apply() {} }
  const f = fixture({ healthy: ok, ordinary: ok, unresolved: { inject: ['notHere'], apply() {} } })
  const depends = (name, ...client_inject) => child(name, { client_inject })
  const p = bundle(depends('a', 'b'), depends('b', 'a'), depends('repeat', 'healthy', 'healthy'),
    depends('missing', 'absent'), depends('invalid', 123), depends('ambiguous', 'duplicate'),
    child('duplicate'), child('duplicate', { id: 'bundle-other' }), child('unresolved'),
    depends('after', 'unresolved'), child('disabled', { enabled: false }), child('host', { has_client: false }),
    ...['blocked', 'error', 'unsupported'].map(runtime_status => child(runtime_status, { runtime_status })),
    child('healthy', { runtime_status: 'unknown' }))
  await f.sync({ ...p, has_client: false, client_url: null }, child('ordinary'))
  assert.deepEqual(f.requests, ['unresolved', 'healthy', 'ordinary'])
  const states = Object.fromEntries(f.reports.map(r => [r.id.slice(7), r]))
  for (const id of ['a', 'b']) assert.match(states[id].error, /cycle/i)
  for (const id of ['repeat', 'ambiguous', 'duplicate', 'other']) assert.match(states[id].error, /duplicate/i)
  assert.match(states.invalid.error, /invalid/i)
  assert.match(states.missing.error, /absent/)
  assert.match(states.after.error, /unresolved/)
  assert.deepEqual(states.unresolved.missing_capabilities, ['service:notHere'])
  assert.equal(states.unresolved.status, 'failed')
  assert.equal(states.healthy.status, 'mounted')
  assert.equal(states.ordinary.status, 'mounted')
})

test('unloading during async apply disposes immediately and prevents stale registrations and reports', async () => {
  let ready, resume, ctx, disposed = 0
  const started = new Promise(resolve => { ready = resolve })
  const wait = new Promise(resolve => { resume = resolve })
  const f = fixture({
    slow: { async apply(context) {
      ctx = context
      ctx.provide('early', 1)
      ctx.slots.register({ name: 'settings.section' }, () => null)
      ready()
      await wait
      ctx.provide('late', 2)
      ctx.slots.register({ name: 'settings.section' }, () => null)
      return () => disposed++
    } },
  })
  const run = f.sync(bundle(child('slow'), child('never')))
  await started
  f.unload('parent')
  assert.deepEqual(f.settings(), [])
  assert.equal(ctx.early, undefined)
  resume()
  await run
  assert.equal(disposed, 1)
  assert.equal(ctx.late, undefined)
  assert.deepEqual(f.settings(), [])
  assert.deepEqual(f.reports, [])
  assert.deepEqual(f.requests, ['slow'])
})
