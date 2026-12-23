import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

// The real SDK modules, bundled once; React comes from web-ui's own node_modules.
const { outputFiles } = await build({
  stdin: {
    contents: `export * from './dshStore'; export * from './dshForms'; export * from './dshSessions';
               export { globalSlots, isDynamicSlot } from './slots';
               export * from './dshModuleLoader'`,
    resolveDir: fileURLToPath(new URL('../src/kernel/', import.meta.url)),
  },
  bundle: true, write: false, platform: 'node', packages: 'external', format: 'cjs',
})
const loader = {}
new Function('module', 'require', outputFiles[0].text)(loader, createRequire(import.meta.url))
const sdk = loader.exports
const React = createRequire(import.meta.url)('react')

test('snapshot stores notify synchronously, dedupe by identity and batch notifications', () => {
  const { createSnapshotStore } = sdk
  const store = createSnapshotStore({ count: 0 })
  let calls = 0
  const unsubscribe = store.subscribe(() => { calls++ })
  // Identity semantics, like useSyncExternalStore: a new object is a change even if equal.
  const one = { count: 1 }
  store.set(one); store.set(one)
  assert.equal(calls, 1)
  store.update(s => ({ count: s.count + 1 }))
  assert.equal(store.getSnapshot().count, 2)
  assert.equal(calls, 2)
  store.batch(() => { store.set({ count: 3 }); store.set({ count: 4 }) })
  assert.equal(calls, 3)
  assert.equal(store.getSnapshot().count, 4)
  unsubscribe()
  store.set({ count: 5 })
  assert.equal(calls, 3)
  assert.ok(store.getVersion() > 0)
})

test('bound React hooks return stable selections and re-render on change', () => {
  const { createStoreModule } = sdk
  const { useStore } = createStoreModule(React)
  const store = sdk.createSnapshotStore({ a: 1, b: 'x' })
  const seen = []
  function Probe() { seen.push(useStore(store, s => s.a)); return null }
  const { renderToStaticMarkup } = createRequire(import.meta.url)('react-dom/server')
  renderToStaticMarkup(React.createElement(Probe))
  store.set({ a: 1, b: 'y' })
  renderToStaticMarkup(React.createElement(Probe))
  assert.deepEqual(seen, [1, 1])
})

test('SettingsFormModel tracks drafts, validation, save and reset against a configForms scope', async () => {
  const { ConfigFormRegistry, SettingsFormModel, settingsTextField, settingsNumberField } = sdk
  const writes = []
  let server = { name: 'demo', schema: { type: 'object', dict: {
    vault: { type: 'string', default: '' }, retries: { type: 'number', default: 2 } } }, value: { vault: '/v', retries: 2 } }
  const registry = new ConfigFormRegistry({ useStore: sdk.createStoreModule(React).useStore })
  const scope = registry.declare('demo-host', {
    load: async () => ({ ...server, loaded: true }),
    write: async ops => { writes.push(ops); for (const op of ops) if (op.op === 'set') server = { ...server, value: { ...server.value, [op.path[0]]: op.value } } },
  })
  await scope.refresh()
  assert.equal(registry.get('missing'), undefined)
  assert.throws(() => registry.model('missing'), /Undeclared/)
  const form = registry.model('demo-host', [settingsTextField('vault'), settingsNumberField('retries', 0, 5)])
  assert.deepEqual(form.shell(), { writable: true, dirty: false, invalid: false, saving: false, failed: false, error: '' })
  assert.deepEqual(form.field('vault'), { text: '/v', overridden: true, valid: true, type: 'string' })
  form.edit('vault', '/new')
  assert.equal(form.shell().dirty, true)
  form.edit('retries', '9')
  assert.equal(form.shell().invalid, true)
  assert.equal(await form.save(), false, 'invalid forms do not write')
  assert.deepEqual(writes, [])
  form.reset('retries')
  assert.equal(await form.save(), true)
  assert.deepEqual(writes, [[{ op: 'set', path: ['vault'], value: '/new' }]])
  assert.equal(form.field('vault').text, '/new')
  assert.equal(form.shell().dirty, false)
  form.edit('retries', '')
  assert.equal(await form.save(), true)
  assert.deepEqual(writes.at(-1), [{ op: 'delete', path: ['retries'] }])
  // A host rejection is reported on the shell, never thrown into the plugin's component tree.
  registry.declare('demo-host', { load: async () => ({ ...server, loaded: true }), write: async () => { throw Error('denied') } })
  form.edit('vault', '/x')
  const failing = new SettingsFormModel({ ...scope, save: async () => { throw Error('denied') } }, [settingsTextField('vault')], { useStore: sdk.createStoreModule(React).useStore })
  failing.edit('vault', '/y')
  assert.equal(await failing.save(), false)
  assert.equal(failing.shell().failed, true)
  failing.dispose()
})

test('SessionsBridge exposes only the selected chat by hashed id and routes sends through the host', async () => {
  const { SessionsBridge } = sdk
  const bridge = new SessionsBridge()
  const sent = []
  let selected = { project: '/repo', sessionFile: 'C:/chats/a.jsonl', title: 'First', streaming: false }
  bridge.attach({ read: () => selected, subscribe: () => () => {}, send: t => { sent.push(t) } })
  await new Promise(r => setTimeout(r, 5)) // let the sha-256 id land
  let snapshot = bridge.list.getSnapshot()
  assert.equal(snapshot.all.length, 1)
  const id = snapshot.current
  assert.ok(!id.includes('a.jsonl'), 'opaque id')
  assert.equal(snapshot.byId[id].cwd, '/repo')
  assert.equal(bridge.scope('other'), undefined)
  await bridge.scope(id).get('conversation').send('question')
  assert.deepEqual(sent, ['question'])
  selected = { ...selected, sessionFile: 'C:/chats/b.jsonl' }
  bridge.refresh()
  await new Promise(r => setTimeout(r, 5))
  // The previous chat is out of scope: a stale id cannot send into the newly selected one.
  assert.equal(bridge.scope(id), undefined)
  const next = bridge.list.getSnapshot().current
  assert.notEqual(next, id)
  await bridge.scope(next).get('conversation').send('follow-up')
  assert.deepEqual(sent, ['question', 'follow-up'])
  bridge.detach()
  assert.deepEqual(bridge.list.getSnapshot(), { byId: {}, all: [], current: '' })
})

test('dynamic slots let a plugin declare, provide, consume and release its own names', () => {
  const { globalSlots, isDynamicSlot } = sdk
  assert.ok(isDynamicSlot('agentero.pdf.notes'))
  assert.ok(!isDynamicSlot('Bad Name') && !isDynamicSlot('plain'))
  let notified = 0
  const unsubscribe = globalSlots.subscribeSlot('agentero.pdf.notes', () => { notified++ })
  const undo = globalSlots.register('dsh-sidecar:notes', { name: 'agentero.pdf.notes', id: 'paper' }, () => null)
  assert.equal(globalSlots.entries('agentero.pdf.notes').length, 1)
  assert.equal(notified, 1)
  undo()
  assert.equal(globalSlots.entries('agentero.pdf.notes').length, 0)
  assert.equal(notified, 2)
  unsubscribe()
  // A single-kind title slot keeps exactly one provider; the next takes over when it leaves.
  const a = globalSlots.register('dsh-sidecar:a', { name: 'sidebar.right.pane.tab.title', id: 't', order: 10 }, () => 'a')
  globalSlots.register('dsh-sidecar:b', { name: 'sidebar.right.pane.tab.title', id: 't', order: 20 }, () => 'b')
  const title = globalSlots.entries('sidebar.right.pane.tab.title')
  assert.equal(title.length, 1)
  assert.equal(title[0].pluginId, 'dsh-sidecar:a')
  a()
  assert.equal(globalSlots.entries('sidebar.right.pane.tab.title')[0].pluginId, 'dsh-sidecar:b')
  globalSlots.disposePlugin('dsh-sidecar:b')
})

test('dshRequire hands the store module and primitives to upstream clients', () => {
  // Re-exported through the loader's own module table; the SDK must not pull a second React.
  assert.equal(typeof sdk.bindDshHost, 'function')
  assert.equal(typeof sdk.publishDshSession, 'function')
  assert.equal(typeof sdk.dshTabAddress, 'function')
  assert.equal(sdk.createSnapshotStore('').getSnapshot(), '')
})
