// Session-copy acceptance fixture: mount the unmodified dsh-session-copy client with the Pix SDK,
// render its session-header menu, and exercise the Markdown copy action end to end through the
// host route it registers (sessionQuery.readSession -> DSH event log).
import React from 'react'
import { createRoot } from 'react-dom/client'
import { act } from 'react'
import { globalSlots } from '../src/kernel/slots'
import { bindDshHost, syncDshRuntimePlugins, unloadDshRuntimePlugin } from '../src/kernel/dshModuleLoader'

const backend = location.origin
const reports = []
const fetchLog = []
const fetchFailures = []
const realFetch = window.fetch
window.fetch = (input, options) => {
  const url = typeof input === 'string' ? input : input.url
  if (url === '/api/dsh-runtime/client-state') reports.push(JSON.parse(options.body))
  return realFetch(input, options).then(res => { fetchLog.push(`${res.status} ${url}`); return res }, err => { fetchFailures.push(`${url} -> ${err.message}`); throw err })
}

window.runSessionCopy = async () => {
  const errors = []
  window.addEventListener('error', e => errors.push(e.message))
  window.addEventListener('unhandledrejection', e => errors.push(String(e.reason)))
  const out = { errors, fetchFailures }
  try {
    bindDshHost({
      readSession: () => ({ project: 'C:/probe/project', sessionFile: window.__PIX_SESSION_FILE__ || '', title: 'Probe chat', streaming: false }),
      subscribeSession: () => () => {}, sendPrompt: () => {},
    })
    const status = await (await fetch('/api/dsh-runtime/status')).json()
    const plugin = status.plugins.find(p => p.id === 'dsh-session-copy')
    if (!plugin) return { fatal: 'dsh-session-copy missing from status', status }
    if (plugin.client_url) plugin.client_url = backend + plugin.client_url
    await syncDshRuntimePlugins([plugin], { openRightTab() {}, toast() {} })
    await new Promise(r => setTimeout(r, 400))
    const state = reports.slice(-1)[0] || {}
    out.state = { status: state.status, error: state.error, missing: state.missing_capabilities }
    out.routes = plugin.routes.map(r => r.path)
    // The header menu the plugin registers under conversation.session.header.utilities.
    const slotName = 'conversation.session.header.actions'
    const slot = globalSlots.entries(slotName).find(e => e.pluginId === 'dsh-sidecar:dsh-session-copy')
    out.slot = slot ? { id: slot.id, title: slot.title } : null
    if (slot) {
      const host = document.createElement('div')
      host.style.cssText = 'position:fixed;top:0;left:0;width:900px;background:#fff;color:#000'
      document.body.appendChild(host)
      const root = createRoot(host)
      await act(async () => { root.render(React.createElement(slot.Component, { sessionId: window.__PIX_SESSION_ID__ || '', t: (k) => k })) })
      for (let i = 0; i < 12; i++) { await act(async () => { await new Promise(r => setTimeout(r, 250)) }); if (host.querySelector('button')) break }
      out.text = host.textContent.replace(/\s+/g, ' ').trim().slice(0, 200)
      const buttons = [...host.querySelectorAll('button')]
      out.buttons = buttons.map(b => (b.getAttribute('aria-label') || b.title || b.textContent).trim()).filter(Boolean)
      // Open the menu, then pick the Markdown entry; the clipboard may be unavailable headless, so
      // also capture what the plugin fetched from its own snapshot route.
      const opener = buttons[0]
      if (opener) {
        await act(async () => { opener.click() })
        await act(async () => { await new Promise(r => setTimeout(r, 300)) })
        const items = [...host.querySelectorAll('[role=menuitem], [role=option], li, button')]
        out.menu = items.map(i => i.textContent.replace(/\s+/g, ' ').trim()).filter(Boolean).slice(0, 10)
        const md = items.find(i => /markdown|md/i.test(i.textContent))
        let clip = null
        try { clip = navigator.clipboard && (await navigator.clipboard.readText().catch(() => null)) } catch {}
        if (md) {
          await act(async () => { md.click() })
          await act(async () => { await new Promise(r => setTimeout(r, 1200)) })
          try { out.clipboardAfter = navigator.clipboard ? (await navigator.clipboard.readText().catch(e => 'ERR ' + e.message)) : null } catch (e) { out.clipboardAfter = 'ERR ' + e.message }
        }
      }
      await act(async () => { root.unmount() }); host.remove()
    }
    // Call the host route directly the way the client does, so the contract is checked even
    // when a headless clipboard blocks the UI path.
    const snap = await fetch('/api/session-copy.snapshot', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sessionId: window.__PIX_SESSION_ID__ || '' }) })
    out.snapshotStatus = snap.status
    out.snapshot = await snap.text().catch(() => '')
    const wrong = await fetch('/api/session-copy.snapshot', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ sessionId: 'not-the-selected-chat' }) })
    out.wrongSessionStatus = wrong.status
    out.fetchLog = fetchLog.slice(-12)
    unloadDshRuntimePlugin(plugin.id)
    out.remaining = globalSlots.entries('conversation.session.header.actions').length
  } catch (err) {
    out.fatal = String(err && err.stack || err).slice(0, 800)
  }
  return out
}
