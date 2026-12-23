// Bundled by esbuild inside the live Electron window. Mounts the four upstream Agentero
// clients with the real Pix SDK, then drives the surfaces the upstream UI actually uses.
import React from 'react'
import { createRoot } from 'react-dom/client'
import { act } from 'react'
import { globalSlots } from '../src/kernel/slots'
import { bindDshHost, dshTabAddress, openDshResource, syncDshRuntimePlugins, unloadDshRuntimePlugin } from '../src/kernel/dshModuleLoader'

const backend = location.origin
const reports = []
const realFetch = window.fetch
// Client scripts and API calls go to the test backend; the page itself is served from fixture://.
const fetchLog = []
const consoleErrors = []
const origError = console.error
console.error = (...a) => { consoleErrors.push(a.map(x => String(x && x.message || x)).join(' ').slice(0, 300)); origError(...a) }
const allLogs = []
for (const level of ['log', 'info', 'warn', 'debug', 'error']) { const orig = console[level]; console[level] = (...a) => { const line = a.map(x => (typeof x === 'string' ? x : (x instanceof Error ? `Error(${x.message}) ${String(x.stack || '').split('\n').slice(0, 4).join(' | ')}` : (() => { try { return JSON.stringify(x) } catch { return String(x) } })()))).join(' ').slice(0, 600); if (/embedpdf|pdfium|render|page|worker|tile|viewport|zoom/i.test(line) && !/pix-dsh|act\(/.test(line)) allLogs.push(level + ': ' + line); orig(...a) } }
window.fetch = (input, options) => {
  const url = typeof input === 'string' ? input : input.url
  if (url === '/api/dsh-runtime/client-state') reports.push(JSON.parse(options.body))
  return realFetch(input, options).then(res => { fetchLog.push(`${res.status} ${url}`); return res }, err => { fetchFailures.push(`${url} -> ${err.message}`); throw err })
}
const fetchFailures = []

window.runLive = async () => {
  const errors = []
  window.addEventListener('error', e => errors.push(e.message))
  window.addEventListener('unhandledrejection', e => errors.push(String(e.reason)))
  const origWarn = console.warn
  const stacks = []
  console.warn = (...a) => { const s = a.map(String).join(' '); if (s.includes('[pix-dsh')) stacks.push(s); origWarn(...a) }

  try {
  bindDshHost({
    readSession: () => null, subscribeSession: () => () => {}, sendPrompt: () => {},
  })

  const status = await (await fetch('/api/dsh-runtime/status')).json()
  const parent = status.plugins.find(p => p.id === 'agentero-dsh')
  if (!parent?.bundle_entries?.length) return { fatal: 'agentero-dsh bundle missing from status', status }

  // The SDK loads client scripts from client_url; rewrite them onto the backend so CSP connect-src applies.
  for (const child of parent.bundle_entries) if (child.client_url) child.client_url = backend + child.client_url
  await syncDshRuntimePlugins([parent], { openRightTab() {}, toast() {} })
  await new Promise(r => setTimeout(r, 400))

  const entry = name => parent.bundle_entries.find(e => e.npm_name === name)
  const render = async (slotName, npmName, extra = {}) => {
    const slot = globalSlots.entries(slotName).find(e => entry(npmName) && e.pluginId === `dsh-sidecar:${entry(npmName).id}`)
    if (!slot) return { ok: false, reason: `no ${slotName} from ${npmName}` }
    const host = document.createElement('div')
    host.style.cssText = 'position:fixed;inset:0;overflow:auto'
    document.body.appendChild(host)
    const root = createRoot(host)
    await act(async () => { root.render(React.createElement(slot.Component, { sessionId: 'live', t: (k) => k, ...extra })) })
    // Upstream panels fetch on mount; wait until loading placeholders clear or the budget ends.
    for (let i = 0; i < 20; i++) {
      await act(async () => { await new Promise(r => setTimeout(r, 250)) })
      const t = host.textContent
      if (t && !/加载中|Loading|loading…/.test(t) && host.querySelector('button, li, [role=tab], input')) break
    }
    const text = host.textContent.replace(/\s+/g, ' ').trim()
    const buttons = [...host.querySelectorAll('button, [role=tab], li, a')].map(n => n.textContent.replace(/\s+/g, ' ').trim()).filter(Boolean)
    await act(async () => { root.unmount() })
    host.remove()
    return { ok: true, text: text.slice(0, 1200), buttons: buttons.slice(0, 40) }
  }

  const library = await render('sidebar.right.tab', 'agentero-dsh-library')
  const notes = await render('sidebar.right.tab', 'agentero-dsh-notes')
  const settings = await render('settings.section', 'agentero-dsh-host')
  const pdfTab = globalSlots.entries('sidebar.right.tab').find(e => e.pluginId === `dsh-sidecar:${entry('agentero-dsh-pdf').id}`)
  let pdf
  try { pdf = pdfTab ? await render('sidebar.right.tab', 'agentero-dsh-pdf') : { ok: false, reason: 'pdf tab not registered' } }
  catch (err) { pdf = { ok: false, reason: String(err.message || err) } }
  // Real PDF acceptance: the host opens a vault paper the way the library does, then the upstream
  // viewer must fetch pdfium.wasm and the PDF bytes and paint pages (embedpdf tiles them into
  // <img> bitmaps produced by pdfium; canvases are the legacy path).
  let pdfRender = { skipped: true }
  if (pdfTab) {
    const opened = openDshResource('dsh-resource://agentero-paper/papers/sample.pdf')
    const slot = globalSlots.entries('sidebar.right.tab').find(e => e.key === opened)
    const host = document.createElement('div')
    host.style.cssText = 'position:fixed;inset:0;overflow:auto;background:#fff'
    document.body.appendChild(host)
    const root = createRoot(host)
    const tiles = () => [...host.querySelectorAll('img')].filter(i => /^(blob:|data:image)/.test(i.getAttribute('src') || '') && i.naturalWidth > 0 && i.naturalHeight > 0)
    const canvases = () => host.querySelectorAll('canvas').length
    try {
      // The viewer paints lazily through IntersectionObserver/rAF; drive it with real time, not act().
      globalThis.IS_REACT_ACT_ENVIRONMENT = false
      root.render(React.createElement(slot.Component, { sessionId: 'live', t: (k) => k }))
      let waited = 0
      for (; waited < 160 && !(canvases() > 0 || tiles().length > 0); waited++) await new Promise(r => setTimeout(r, 250))
      const text = host.textContent.replace(/\s+/g, ' ').trim()
      // Sample the first tile for dark pixels: a rendered page is white paper with black glyphs.
      let tileInk = null
      const firstTile = tiles()[0]
      if (firstTile) { try {
        const c = document.createElement('canvas'); c.width = firstTile.naturalWidth; c.height = firstTile.naturalHeight
        const ctx = c.getContext('2d'); ctx.drawImage(firstTile, 0, 0)
        const d = ctx.getImageData(0, 0, c.width, c.height).data
        let ink = 0, dark = 0
        for (let i = 0; i < d.length; i += 16) { if (d[i + 3] > 0) { ink++; if (d[i] < 128 && d[i + 1] < 128 && d[i + 2] < 128) dark++ } }
        tileInk = { w: c.width, h: c.height, sampled: Math.floor(d.length / 16), ink, dark }
      } catch (e) { tileInk = { error: String(e && e.message || e) } } }
      pdfRender = { opened, address: dshTabAddress(slot.pluginId, slot.id), pages: host.querySelectorAll('.bg-white').length,
        canvases: canvases(), tiles: tiles().map(t => [t.naturalWidth, t.naturalHeight]).slice(0, 6), tileInk,
        waitedMs: waited * 250, text: text.slice(0, 200),
        wasm: fetchLog.filter(u => u.includes('pdfium.wasm')).slice(0, 2), pdf: fetchLog.filter(u => u.includes('/api/pdf?')).slice(0, 2),
        errorsSoFar: errors.slice(0, 6) }
    } catch (err) { pdfRender = { opened, error: String(err && err.message || err) } }
    root.unmount(); host.remove(); globalThis.IS_REACT_ACT_ENVIRONMENT = true
  }

  // API surface the upstream clients themselves call, exercised the same way they do.
  const api = {}
  const get = async (url, init) => {
    const res = await fetch(url, init)
    const text = await res.text()
    api.http = [...(api.http || []), `${res.status} ${url.split('?')[0]}`]
    try { return JSON.parse(text) } catch { return { _raw: text.slice(0, 200) } }
  }
  const vault = await get('/agentero/api/vault')
  api.vaultPath = vault.path
  const scope = { 'x-agentero-vault': vault.scope }
  api.noteList = (await get('/agentero/api/notes', { headers: scope })).notes?.map(n => n.path) || []
  api.noteText = (await get('/agentero/api/notes/file?path=notes%2Fwelcome.md', { headers: scope })).text
  const papersRes = await get('/agentero/api/papers', { headers: scope })
  api.papers = Array.isArray(papersRes) ? papersRes : (papersRes.papers ?? papersRes._raw ?? null)
  // The settings form model reads the live Node activation through the SDK's config route.
  const cfg = await get(`/api/dsh-runtime/client-config/${entry('agentero-dsh-host').id}`)
  api.configEntry = cfg.entry
  api.configFields = Object.keys(cfg.schema?.dict || {})
  api.configValue = cfg.value?.agenteroBin
  // Saving through the plugin's own settings, as the settings page does.
  api.saveResult = await get(`/api/dsh-runtime/settings/${entry('agentero-dsh-host').id}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ entry: cfg.entry, operations: [{ op: 'set', path: ['agenteroBin'], value: 'agentero-test' }] }),
  })
  api.savedValue = (await get(`/api/dsh-runtime/client-config/${entry('agentero-dsh-host').id}`)).value?.agenteroBin
  // Re-render the upstream settings section: the saved value must show up in its own input.
  const settingsInputs = []
  // render() only returns text/buttons; read the input value through a dedicated pass.
  {
    const slot = globalSlots.entries('settings.section').find(e => e.pluginId === `dsh-sidecar:${entry('agentero-dsh-host').id}`)
    if (slot) {
      const host = document.createElement('div'); document.body.appendChild(host)
      const root = createRoot(host)
      await act(async () => { root.render(React.createElement(slot.Component, { t: (k) => k })) })
      for (let i = 0; i < 12; i++) { await act(async () => { await new Promise(r => setTimeout(r, 250)) }); if (host.querySelector('input')) break }
      settingsInputs.push(...[...host.querySelectorAll('input')].map(i => i.value))
      await act(async () => { root.unmount() }); host.remove()
    }
  }

  console.warn = origWarn
  const states = reports.map(r => ({ id: r.id, status: r.status, error: r.error || '' }))
  await syncDshRuntimePlugins([], { openRightTab() {}, toast() {} })
  unloadDshRuntimePlugin(parent.id)
  return { errors, stacks, states, library, notes, settings, settingsInputs, pdf, pdfRender, ...api, remaining: ['shell.overlay', 'sidebar.right.tab', 'settings.section', 'agentero.pdf.notes'].flatMap(n => globalSlots.entries(n).length) }
  } catch (error) {
    return { fatal: String(error && error.message || error), fetchFailures, stacks, reports: reports.map(r => ({ id: r.id, status: r.status, error: r.error || '' })) }
  }
}
