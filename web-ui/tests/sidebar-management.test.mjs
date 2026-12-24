import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'
import mockHost from './task-completion-mock.cjs'

const here = fileURLToPath(import.meta.url)
if (process.versions.electron) {
  const { app, BrowserWindow, protocol } = createRequire(import.meta.url)('electron')
  for (const key of ['userData', 'sessionData', 'crashDumps']) app.setPath(key, process.env.PIX_SIDEBAR_PROFILE)
  protocol.registerSchemesAsPrivileged([{ scheme: 'pix-sidebar', privileges: { standard: true, secure: true } }])
  app.whenReady().then(async () => {
    const { outputFiles } = await build({
      absWorkingDir: fileURLToPath(new URL('../', import.meta.url)), entryPoints: ['src/main.tsx'],
      bundle: true, format: 'esm', outdir: process.env.PIX_SIDEBAR_PROFILE, write: false,
    })
    protocol.handle('pix-sidebar', req => {
      const name = new URL(req.url).pathname
      if (name === '/') return new Response(`<!doctype html><meta charset="utf-8"><div id="root"></div>
        <link rel="stylesheet" href="/main.css"><script>(${setup})(${mockHost})</script><script type="module" src="/main.js"></script>`,
        { headers: { 'Content-Type': 'text/html; charset=utf-8' } })
      const file = outputFiles.find(f => f.path.endsWith(name.slice(1)))
      return file ? new Response(file.contents, { headers: { 'Content-Type': name.endsWith('.css') ? 'text/css' : 'text/javascript' } })
        : new Response('', { status: 404 })
    })
    const win = new BrowserWindow({ show: false, webPreferences: { sandbox: true, backgroundThrottling: false } })
    await win.loadURL('pix-sidebar://fixture/')
    const result = await win.webContents.executeJavaScript(`(${exercise})()`)
    assert.deepEqual(result.calls, ['pin', 'favorite', 'unpin', 'unfavorite', 'purgeProject', 'archive', 'purge'])
    assert.deepEqual(result.target, { project: '__projectless__', sessionFile: '', startEmpty: true })
    assert.equal(result.resaved, false)
    console.log('Sidebar integration passed')
    app.exit(0)
  }).catch(err => { console.error(err); app.exit(1) })
} else {
  const { test } = await import('node:test')
  let electron
  try { electron = createRequire(new URL('../../desktop-electron/package.json', import.meta.url))('electron') } catch { /* Web-only */ }
  test('sidebar opens scoped managers, updates flags in both views and detaches a purged project without resaving its draft', {
    skip: process.platform !== 'win32' || !electron,
  }, () => {
    const profile = mkdtempSync(join(tmpdir(), 'pix-sidebar-'))
    try {
      const env = { ...process.env, PIX_SIDEBAR_PROFILE: profile }
      delete env.ELECTRON_RUN_AS_NODE
      const run = spawnSync(electron, [here], { env, timeout: 25000, encoding: 'utf8' })
      assert.equal(run.status, 0, run.stdout + run.stderr)
      assert.match(run.stdout, /Sidebar integration passed/)
    } finally { rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }) }
  })
}

// The fixture shares the existing fake socket. No real backend or project files are involved.
function setup(host) {
  const initial = { project: '__projectless__', sessionFile: 'C:\\sessions\\one.jsonl' }
  const other = { project: 'D:\\project', sessionFile: 'D:\\sessions\\two.jsonl' }
  host({ initial, other, startedAt: Date.now() })
  const fallback = window.fetch
  const state = window.sidebarTest = { calls: [], writes: [] }
  const first = { file: initial.sessionFile, project: initial.project, title: 'Initial chat', revision: 'r0', size: 1, turns: 1, updated_at: 1 }
  const row = { file: other.sessionFile, project: other.project, title: 'Other chat', revision: 'r1', size: 1, turns: 1, updated_at: 1 }
  window.fetch = async (url, init) => {
    if (url === '/api/drafts') {
      if (init?.body) state.writes.push(JSON.parse(init.body))
      return Response.json({ drafts: {
        [row.file]: { text: 'other draft' },
        [`__new_proj__:${initial.project}`]: { text: 'unsent general draft' },
        [`__new_proj__:${other.project}`]: { text: 'unsent project draft' },
      } })
    }
    if (url === '/api/sessions/archived') {
      return Response.json({ sessions: first.archived && !state.deleted ? [{ ...first, cwd: '', mtime: 1 }] : [] })
    }
    if (url === `/api/session?file=${encodeURIComponent(first.file)}` && init?.method === 'DELETE') {
      await new Promise(resolve => { state.releaseDelete = resolve })
      state.deleted = true
      return Response.json({ ok: true })
    }
    if (url === '/api/projects' || url === '/api/sessions/manage') {
      const { projects } = await (await fallback('/api/projects')).json()
      projects[0].sessions = first.archived ? [] : [first]
      projects[1].sessions = state.purged ? [] : [row]
      if (state.purged && !state.readded) projects.pop()
      const trash = { ...first, file: `${first.file}.1234567890000000000.pix-trash`, trashed_at: 1234567890 }
      const sessions = state.emptied ? [] : state.deleted ? [trash] : state.purged ? [first] : [row, first]
      if (!init?.body) return Response.json({ projects, sessions })
      const { action, items, project } = JSON.parse(init.body)
      const target = action === 'purge' ? trash : action === 'archive' ? first : row
      if (items.length !== 1 || items[0].file !== target.file) throw Error('wrong target')
      if (action === 'archive') first.archived = true
      state.calls.push(action)
      if (action === 'purgeProject' && project === other.project) state.purged = true
      if (action.endsWith('pin')) row.pinned = action === 'pin'
      if (action.endsWith('favorite')) row.favorite = action === 'favorite'
      if (action === 'purge') state.emptied = true
      return Response.json({ ok: true, files: [target === trash ? first.file : target.file], skipped: 0, removedProject: project })
    }
    return fallback(url)
  }
}

async function exercise() {
  const one = s => document.querySelector(s)
  const wait = async (read, label) => {
    for (let i = 0; i < 150; i++) {
      const value = read()
      if (value) return value
      await new Promise(r => setTimeout(r, 20))
    }
    throw Error(`Timeout: ${label}; composer=${one('.cm-content')?.textContent}, dialog=${one('dialog[open]')?.ariaLabel}`)
  }
  const click = async s => (await wait(() => one(s), s)).click()
  const menu = async (target, text) => {
    target.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, clientY: innerHeight - 1 }))
    const item = await wait(() => [...document.querySelectorAll('.pix-ctx-item')].find(b => b.textContent.includes(text)), text)
    if (item.getBoundingClientRect().bottom > innerHeight) throw Error('menu clipped')
    return item
  }
  await wait(() => document.querySelectorAll('.proj-header').length === 2, 'projects')
  const general = one('.proj-header')
  const close = '.chat-manager [aria-label="关闭"]'
  const manage = await menu(general, '批量管理')
  if (one('.project-purge')) throw Error('projectless can be purged')
  manage.click()
  await wait(() => one('.chat-manager select')?.value === '__projectless__', 'project scope')
  await click(close)
  for (const [title, tab] of [['智能清理', '智能清理'], ['回收站', '回收站'], ['批量管理对话', '批量管理']]) {
    await click(`.side-chat-tools [title="${title}"]`)
    await wait(() => one('.chat-manager [aria-pressed=true]')?.textContent === tab, tab)
    await click(close)
  }
  const flag = async (title, icon, expected) => {
    const row = one('[title^="Other chat"].session-row')
    const button = await menu(row, title)
    button.click()
    await wait(() => !!one(`[title^="Other chat"] .lucide-${icon}`) === expected, title)
  }
  await flag('置顶对话', 'pin', true)
  await flag('收藏对话', 'star', true)
  await click('.side-tools [aria-pressed=false]')
  await wait(() => one('[data-time-group=pinned] .session-icons .lucide-star'), 'time indicators')
  await click('.side-chat-tools [title="收藏的对话"]')
  await click('.chat-manager [title="打开 · Other chat"]')
  await wait(() => one('.cm-content')?.textContent === 'other draft', 'open from favorites')
  await flag('取消置顶', 'pin', false)
  await flag('取消收藏', 'star', false)
  await click('.side-tools [aria-pressed=true]')
  await wait(() => one('.proj-header.active'), 'back to projects')
  const purge = await menu(one('.proj-header.active'), '彻底删除')
  for (const label of ['归档全部对话', '清空对话', '清理对话', '从列表移除', '保留工程目录']) {
    if (!one('.pix-ctx-menu').textContent.includes(label)) throw Error(`Missing: ${label}`)
  }
  purge.click()
  await click('.chat-manager .cm-frame .cm-danger')
  await wait(() => one('.chat-manager .cm-confirm'), 'review')
  if (sidebarTest.purged) throw Error('deleted without confirmation')
  sidebarTest.writes.length = 0
  await click('.chat-manager .cm-danger')
  await wait(() => document.querySelectorAll('.proj-header').length === 1, 'sidebar refreshed')
  await wait(() => !one('.chat-manager') && one('.cm-content')?.textContent === 'unsent general draft', 'switch to general draft')
  const { project: current, sessionFile, startEmpty } = taskFixture.sent.filter(p => p.type === 'connect').at(-1)

  // Re-adding the now empty project must not lose its independent new-chat draft.
  sidebarTest.readded = true
  taskFixture.receive({ type: 'catalog_changed' })
  const add = '.proj-group:nth-child(2) .proj-plus'
  await click(add)
  await wait(() => one('.cm-content')?.textContent === 'unsent project draft', 'project draft preserved')
  await click('.session-row')
  await wait(() => one('.session-row.active'), 'general chat selected')
  const archive = await menu(one('.proj-header.active'), '归档全部对话')
  archive.click()
  await click('.chat-manager .cm-frame footer button:last-child')
  await wait(() => one('.chat-manager .cm-confirm'), 'archive confirmation')
  await click('.chat-manager footer button:last-child')
  await wait(() => one('.archived-header') && one('.cm-content')?.textContent === 'unsent general draft', 'archived and switched')
  await click(close)
  await click('.archived-header')
  await click('.archived-session-row')
  const active = await wait(() => one('.archived-session-row.active'), 'open archived chat')
  const del = await menu(active, '删除对话')
  del.click()
  const confirm = await wait(() => one('dialog[open] [data-confirm-removal]'), 'trash confirmation')
  if (confirm.textContent !== '移入回收站') throw Error('misleading confirmation')
  confirm.click()
  await wait(() => sidebarTest.releaseDelete && one('.cm-content')?.textContent === 'unsent general draft', 'switch before DELETE')
  await click(add)
  await wait(() => one('.cm-content')?.textContent === 'unsent project draft', 'select a different project')
  sidebarTest.releaseDelete()
  await wait(() => !one('.archived-header') && !one('.pix-removal-progress'), 'trash refresh')
  if (one('.cm-content').textContent !== 'unsent project draft') throw Error('late DELETE replaced the new draft')
  await click('.side-chat-tools [title="回收站"]')
  const emptyBin = '.chat-manager .cm-protect button:enabled'
  await click(emptyBin)
  await wait(() => one('.cm-confirm [role=alert]')?.textContent.includes('无法撤销'), 'irreversible warning')
  await click('.chat-manager [aria-label="取消"]')
  if (sidebarTest.emptied) throw Error('cancel emptied the bin')
  await click(emptyBin)
  await click('.chat-manager:has(.cm-confirm) .cm-danger')
  await wait(() => sidebarTest.emptied && one('.cm-list .cm-empty'), 'bin emptied')
  return { calls: sidebarTest.calls, target: { project: current, sessionFile, startEmpty },
    resaved: sidebarTest.writes.some(w => w.text === 'other draft') }
}
