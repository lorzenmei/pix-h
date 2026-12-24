import assert from 'node:assert/strict'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const { outputFiles: [bundle] } = await build({
  entryPoints: [fileURLToPath(new URL('../src/components/chatManagerData.ts', import.meta.url))],
  bundle: true, write: false, format: 'esm',
})
const { defaults, preview, plan, toggleRange, bytes, formatSize, storageStats } =
  await import(`data:text/javascript,${encodeURIComponent(bundle.text)}`)

const day = 86400
const now = day * 1000
const projects = [{ path: 'a', name: 'Alpha' }, { path: 'b', name: 'Beta' }]
const row = (file, extra) => ({ file, revision: `r-${file}`, project: 'a', title: file, updated_at: now - day * 31,
  size: 512, turns: 1, archived: false, pinned: false, favorite: false, protected: '', missing: false,
  trashed_at: 0, ...extra })
const files = rows => rows.map(r => r.file)
function review(sessions, request, filters = {}) {
  const f = { ...defaults(request), ...filters }
  const view = preview({ sessions, projects }, request, f, now)
  return { ...view, change: (action, checked = files(view.rows)) => plan(action, request, f, view, new Set(checked)) }
}

test('cleanup keeps ten newest per project before filtering by age and type; not applied to normal management', () => {
  const sessions = projects.flatMap(p => Array.from({ length: 12 }, (_, i) => row(`${p.path}${i}`, {
    project: p.path, updated_at: now - day * (i + 25), turns: i < 7 ? 2 : 1, pinned: i === 11,
  })))
  const clean = review(sessions, { mode: 'clean' }, { kind: 'single' })
  assert.deepEqual(files(clean.eligible), ['a10', 'b10'])
  assert.equal(clean.locks.get('a9'), 'recent')
  assert.equal(clean.locks.get('b11'), 'marked')
  assert.equal(review(sessions, { mode: 'manage' }).eligible.length, 22)
  assert.deepEqual(files(review(sessions, { mode: 'clean', project: 'a' }, { protectMarked: false }).eligible), ['a11', 'a10'])
})

test('unknown turns, missing timestamps, archive, project search and trash membership are independent', () => {
  const sessions = [row('unknown', { turns: -1, updated_at: 0 }), row('blank', { turns: 0 }),
    row('missing', { missing: true, project: 'b', size: 2 ** 20 }), row('archive', { archived: true }),
    row('trash', { trashed_at: now - day })]
  const matches = filters => files(review(sessions, { mode: 'manage' }, filters).rows)
  assert.deepEqual(matches({ kind: 'blank' }), ['blank'])
  assert.deepEqual(matches({ kind: 'single', query: 'ALPHA' }), [])
  assert.deepEqual(matches({ days: 30, sort: 'size' }), ['missing', 'blank'])
  assert.deepEqual(matches({ kind: 'large' }), ['missing'])
  assert.deepEqual(matches({ kind: 'missing' }), ['missing'])
  assert.deepEqual(matches({ status: 'archived' }), ['archive'])
  assert.deepEqual(matches({ days: 90 }), [])
  assert.deepEqual(review(sessions, { mode: 'trash' }, { days: 7 }).rows, [])
})

test('project purge ignores any subset and search; archive opt-in; marked, running and linked block the whole action', () => {
  const request = { mode: 'purgeProject', project: 'a' }
  const sessions = [row('one'), row('two'), row('other', { project: 'b' }), row('trash', { trashed_at: now }),
    row('archive', { archived: true, favorite: true })]
  const normal = review(sessions, request, { project: 'b', query: 'absent' })
  assert.equal(formatSize(bytes(normal.rows)), '1.0 KB')
  assert.deepEqual(normal.change('purgeProject', ['one']).body, { action: 'purgeProject', project: 'a', includeArchived: false,
    protectMarked: true, items: [{ file: 'one', revision: 'r-one' }, { file: 'two', revision: 'r-two' }] })
  assert.equal(review(sessions, request, { status: 'all' }).change('purgeProject'), null)
  const optedIn = { status: 'all', protectMarked: false }
  assert.deepEqual(files(review(sessions, request, optedIn).change('purgeProject').rows), ['one', 'two', 'archive'])
  for (const reason of ['running', 'linked']) {
    assert.equal(review([...sessions, row('locked', { protected: reason })], request, optedIn).change('purgeProject'), null)
  }
  assert.equal(review([], { mode: 'purgeProject' }).change('purgeProject'), null)
  assert.deepEqual(review([], request).change('purgeProject').body.items, [])
})

test('shift selection and ordinary clear skip locks, unrelated projects and archives', () => {
  const sessions = [row('a'), row('b', { protected: 'linked' }), row('c', { pinned: true }), row('d'),
    row('e', { project: 'b' }), row('f', { archived: true })]
  const view = review(sessions, { mode: 'clear', project: 'a' })
  const range = toggleRange(view.rows, view.locks, new Set(['a']), 3, 0)
  assert.deepEqual([...range], ['a', 'd'])
  assert.equal(toggleRange(view.rows, view.locks, range, 0, 3).size, 0)
  assert.deepEqual(files(view.change('trash').rows), ['a', 'd'])
  assert.ok(!('project' in view.change('trash').body))
  assert.equal(view.change('purge'), null)
})

test('global storage totals count archived trash only once and include every project', () => {
  const rows = [row('one'), row('archive', { archived: true }), row('two', { project: 'b' }),
    row('archive.123.pix-trash', { project: 'b', archived: true, trashed_at: now })]
  assert.deepEqual(storageStats(rows), {
    active: { count: 2, size: 1024 }, archived: { count: 1, size: 512 }, trash: { count: 1, size: 512 },
  })
  const trash = review(rows, { mode: 'trash' })
  for (const action of ['restore', 'purge']) {
    assert.deepEqual(trash.change(action).body.items, [{ file: 'archive.123.pix-trash', revision: 'r-archive.123.pix-trash' }])
  }
})

test('trash supports safe restore of marked chats but purge needs opt-out', () => {
  const sessions = [row('marked', { trashed_at: now, favorite: true }), row('live', { favorite: true })]
  const trash = review(sessions, { mode: 'trash' })
  assert.deepEqual(files(trash.change('restore').rows), ['marked'])
  assert.equal(trash.change('purge'), null)
  assert.equal(trash.change('trash'), null)
  assert.deepEqual(files(review(sessions, { mode: 'trash' }, { protectMarked: false }).change('purge').rows), ['marked'])
  assert.deepEqual(files(review(sessions, { mode: 'favorites' }).rows), ['live'])
})
