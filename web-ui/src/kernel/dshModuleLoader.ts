/**
 * Pix Browser Runtime for Real Upstream DSH Client Plugins (`window.__ModuleLoader__`).
 *
 * Executes unmodified upstream DSH browser bundles (`lib/client.js` from npm packages like
 * `dsh-pet` and `dsh-shell-wallpaper`) inside Pix's React 19 UI by providing the DSH
 * `__ModuleLoader__`, `react/jsx-runtime`, `@deepseek-ai/dsh-client-ui-primitives`,
 * Cordis client `ctx` (`slots`, `locale`, `sidebarRightTabs`, `remote.commands`, etc.).
 */
import React from 'react'
import * as ReactDOM from 'react-dom'
import * as ReactDOMClient from 'react-dom/client'
import * as JsxRuntime from 'react/jsx-runtime'
import * as LucideIcons from 'lucide-react'
import { globalSlots, isDynamicSlot, type SlotName } from './slots'
import { selectDshPanel } from './dshLayout'
import { createStoreModule } from './dshStore'
import { ConfigFormRegistry, settingsBooleanField, settingsNumberField, settingsTextField, SettingsFormModel,
  type ConfigScope, type FieldDescriptor, type StoreHooks } from './dshForms'
import { SessionsBridge } from './dshSessions'
import { createPetUi, syncPetCommands, type HostCommand } from './dshPetCommands'
const getLanguage = () => document.documentElement.lang || 'zh'
import type { PluginUiHooks } from './pluginLoader'

export interface DshRuntimePlugin {
  id: string
  npm_name: string
  entry_id?: string
  requires?: string[]
  provides?: string[]
  bundle_entries?: DshRuntimePlugin[]
  client_inject?: string[]
  name: string
  version: string
  description: string
  enabled: boolean
  has_client: boolean
  has_host: boolean
  client_url?: string | null
  runtime_status?: string
  /** Browser-reported: did the client bundle actually mount? */
  client_state?: 'mounted' | 'partial' | 'failed' | 'unknown'
  client_revision?: string | null
  missing_capabilities?: string[]
  gateway?: { revision: string; grants: string[]; tools: string[]; available: string[] }
  client_error?: string
  routes?: { kind: string; path: string }[]
  failures?: string[]
}

export interface DshRuntimeSnapshot {
  ok: boolean
  running: boolean
  port: number
  node_available: boolean
  plugins: DshRuntimePlugin[]
  routes: { pluginId: string; kind: string; path: string }[]
  commands: HostCommand[]
}

type ModuleFactory = (req: (id: string) => any) => any

interface LoadedDshClient {
  rev: string
  disposers: (() => void)[]
  mounted: Set<string>
  controller: AbortController
}

declare global {
  interface Window {
    __ModuleLoader__?: {
      load: (spec: { id: string; factory: ModuleFactory }) => void
    }
  }
}

const loadedClients = new Map<string, LoadedDshClient>()
const pendingLoaders = new Map<string, (spec: { id: string; factory: ModuleFactory }) => void>()
const sharedClientServices = new Map<string, any>()
const localeStore = new Map<string, Record<string, any>>()
type TabMeta = { pluginId: string; kind: string; title?: (address?: string) => string; patterns?: string[] }
const sidebarTabMeta = new Map<string, TabMeta>()

/** Glob used by upstream tab declarations: `*.pdf`, `dsh-resource://paper/*`. */
/** DSH address glob: `**` crosses `/`, a single `*` does not; `?` is one character. */
function matchPattern(pattern: string, address: string) {
  const escape = (s: string) => s.replace(/[.+^(){}\[\]|$]/g, '\\$&').replace(/\*\*/g, '\u0000').replace(/\*/g, '[^/]*').replace(/\?/g, '.').replace(/\u0000/g, '.*')
  return new RegExp(`^${escape(pattern)}$`).test(address)
}

/** Declare a configForms scope for one client entry: read from the Node activation, write via the plugin. */
function declareConfigForms(pluginId: string, entryId?: string) {
  if (!entryId) return
  configForms.declare(entryId, {
    load: async () => {
      const res = await fetch(`/api/dsh-runtime/client-config/${encodeURIComponent(pluginId.replace(/^dsh-sidecar:/, ''))}?entry=${encodeURIComponent(entryId)}`, { cache: 'no-store' })
      const body = await res.json().catch(() => ({}))
      if (!res.ok || body.ok === false) throw new Error(body?.error || `config unavailable (${res.status})`)
      return { entry: entryId, name: String(body.name || ''), schema: body.schema || {}, value: body.value || {}, loaded: true }
    },
    write: async operations => {
      // Writes go through the plugin's own host settings on its registered HTTP surface.
      const res = await fetch(`/api/dsh-runtime/settings/${encodeURIComponent(pluginId.replace(/^dsh-sidecar:/, ''))}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ entry: entryId, operations }),
      })
      const body = await res.json().catch(() => ({}))
      if (!res.ok || body.ok === false) throw new Error(body?.error || 'The Host did not accept this change.')
    },
  })
}

// ---- Thin Pix-styled DSH UI Primitives Shim ----
function createDshPrimitivesShim() {
  const Button: React.FC<any> = ({ variant, className = '', children, ...rest }) => {
    const cls = variant === 'primary' ? 'dsw-btn-primary' : 'dsw-btn-secondary'
    return React.createElement('button', { type: 'button', className: `${cls} ${className}`.trim(), ...rest }, children)
  }

  const Modal: React.FC<any> = ({ open = true, isOpen, onClose, title, children, footer }) => {
    const shown = isOpen !== undefined ? isOpen : open
    if (!shown) return null
    return React.createElement(
      'div',
      {
        style: {
          position: 'fixed', inset: 0, zIndex: 2000, background: 'rgba(0,0,0,0.55)',
          display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 16,
        },
        onClick: (e: any) => { if (e.target === e.currentTarget) onClose?.() },
      },
      React.createElement(
        'div',
        {
          className: 'dsw-surface-card',
          style: { minWidth: 320, maxWidth: 'min(92vw, 540px)', maxHeight: '85vh', overflowY: 'auto', padding: 16 },
        },
        title && React.createElement('div', { style: { fontWeight: 700, marginBottom: 10, display: 'flex', justifyContent: 'space-between' } },
          React.createElement('span', null, title),
          onClose && React.createElement('button', { type: 'button', className: 'dsw-icon-btn', onClick: onClose }, '×'),
        ),
        children,
        footer && React.createElement('div', { style: { marginTop: 12, display: 'flex', justifyContent: 'flex-end', gap: 8 } }, footer),
      ),
    )
  }

  const ImageLightbox: React.FC<any> = ({ src, open = true, isOpen, onClose, alt = '' }) => {
    const shown = (isOpen !== undefined ? isOpen : open) && Boolean(src)
    if (!shown) return null
    return React.createElement(
      'div',
      {
        style: {
          position: 'fixed', inset: 0, zIndex: 2100, background: 'rgba(0,0,0,0.82)',
          display: 'flex', alignItems: 'center', justifyContent: 'center', cursor: 'zoom-out',
        },
        onClick: () => onClose?.(),
      },
      React.createElement('img', { src, alt, style: { maxWidth: '92vw', maxHeight: '92vh', borderRadius: 10 } }),
    )
  }

  const iconMap: Record<string, any> = {
    IconQueueOutlineRegular: LucideIcons.MessageSquare,
    IconUsersOutlineRegular: LucideIcons.Users,
    IconGaugeOutlineRegular: LucideIcons.Gauge,
    IconSlidersTwoOutlineMedium: LucideIcons.SlidersHorizontal,
  }

  const base: Record<string, any> = { Button, Modal, ImageLightbox, ...iconMap }
  return new Proxy(base, {
    get(target, prop: string) {
      if (prop in target) return target[prop]
      if (typeof prop === 'string' && prop.startsWith('Icon')) return LucideIcons.Sparkles
      return undefined
    },
  })
}

// ---- Client Compatibility SDK core (shared by every upstream client bundle) ----
const storeModule = createStoreModule(React)
const storeHooks = storeModule
const configForms = new ConfigFormRegistry(storeHooks as never)
const sessionsBridge = new SessionsBridge()

/** The primitives shim is extended with the settings form toolkit used by config UIs. */
const boundHooks = storeModule as unknown as StoreHooks
class BoundSettingsFormModel extends SettingsFormModel {
  constructor(scope: ConfigScope, fields: FieldDescriptor[] = []) { super(scope, fields, boundHooks) }
}
const dshPrimitives = Object.assign(createDshPrimitivesShim(), {
  SettingsFormModel: BoundSettingsFormModel,
  settingsTextField, settingsNumberField, settingsBooleanField,
  Input: (props: any) => React.createElement('input', { className: 'dsw-input', ...props }),
  Toast: ({ children }: any) => React.createElement('div', { className: 'dsw-toast' }, children),
})
const dshUiSettings = { SettingsFormModel: BoundSettingsFormModel, settingsTextField, settingsNumberField, settingsBooleanField }

/** Host bridge for the SDK; set by the App shell, never by plugin bundles. */
export interface DshHostBridge {
  /** Selected chat as the host already models it; absent when no chat is selected. */
  readSession(): { project: string; sessionFile: string; title: string; streaming: boolean; model?: string; provider?: string } | null
  subscribeSession(listener: () => void): () => void
  sendPrompt(text: string): Promise<void> | void
  /** Append text to the composer draft without sending. */
  fillDraft?(text: string): void
}
let hostBridge: DshHostBridge | null = null
/** Refresh the selected chat snapshot; called by the App shell when selection changes. */
const sessionListeners = new Set<() => void>()
export function publishDshSession() { for (const listener of sessionListeners) listener() }

export function bindDshHost(bridge: DshHostBridge) {
  hostBridge = bridge
  sessionsBridge.attach({
    read: () => bridge.readSession(),
    subscribe: listener => { sessionListeners.add(listener); return () => { sessionListeners.delete(listener) } },
    send: text => bridge.sendPrompt(text),
  })
  sessionsBridge.refresh()
}

function dshRequire(mod: string): any {
  if (mod === 'react') return React
  if (mod === '@deepseek-ai/dsh-client-store') return storeModule
  if (mod === '@deepseek-ai/dsh-client-ui-settings') return dshUiSettings
  if (mod === '@deepseek-ai/dsh-client-locale') return { t: (key: string) => key }
  if (mod === 'react/jsx-runtime' || mod === 'react/jsx-dev-runtime') return JsxRuntime
  if (mod === 'react-dom') return ReactDOM
  if (mod === 'react-dom/client') return ReactDOMClient
  if (mod === '@deepseek-ai/dsh-client-ui-primitives') return dshPrimitives
  throw new Error(`[pix-dsh] unsupported client module: ${mod}`)
}

function lookupLocale(ns: string, key: string, vars?: Record<string, any>): string {
  const dicts = localeStore.get(ns) || {}
  const lang = getLanguage()
  const order = lang === 'en' ? ['en-US', 'en', 'zh-CN', 'zh'] : ['zh-CN', 'zh', 'en-US', 'en']
  let raw: unknown
  for (const code of order) {
    const bucket = dicts[code]
    if (!bucket || typeof bucket !== 'object') continue
    if (key in bucket) { raw = bucket[key]; break }
    // Dotted path lookup
    const parts = key.split('.')
    let cur: any = bucket
    for (const part of parts) {
      if (cur && typeof cur === 'object' && part in cur) cur = cur[part]
      else { cur = undefined; break }
    }
    if (cur !== undefined) { raw = cur; break }
  }
  let text = typeof raw === 'string' ? raw : key
  if (vars && typeof vars === 'object') {
    for (const [k, v] of Object.entries(vars)) {
      text = text.replace(new RegExp(`\\{${k}\\}`, 'g'), String(v ?? ''))
    }
  }
  return text
}

const SLOT_ALIAS: Record<string, SlotName> = {
  'shell.overlay': 'shell.overlay',
  'sidebar.panellist': 'sidebar.panellist',
  'sidebar.footer.action': 'sidebar.footer.action',
  'main': 'main',
  'sidebar.right.tab': 'sidebar.right.tab',
  'sidebar.right.pane.tab': 'sidebar.right.tab',
  'conversation.session.header.actions': 'conversation.session.header.actions',
  // DSH's session-header utilities slot (copy menus, rewind buttons...) render with the actions.
  'conversation.session.header.utilities': 'conversation.session.header.actions',
  'conversation.input.activity': 'conversation.input.activity',
  'conversation.turn.footer': 'conversation.turn.footer',
  'settings.section': 'settings.section',
  'plugins.row.config': 'plugins.row.config',
  'sidebar.right.pane.tab.title': 'sidebar.right.pane.tab.title',
}

function requiredServices(deps: any): string[] {
  const required = typeof deps === 'string' || Array.isArray(deps) ? deps : deps?.required ?? []
  const names = Array.isArray(required) ? required : [required]
  if (names.some(name => typeof name !== 'string' || !name.trim())) throw Error('Invalid client service dependency')
  if (new Set(names).size !== names.length) throw Error(`Duplicate client service dependency: ${names.join(', ')}`)
  return names
}

/** Props DSH injects into every slot component: locale, tab info and the hook-based entry API. */
function standardSlotProps(slot: SlotName, pluginId: string, tabId: string, sessionId: string | undefined, title: string, t: (k: string, v?: any) => string) {
  const namespace = title
  // The address is keyed by the tab id (what the plugin registered), not by the slot name.
  const address = resourceAddresses.get(`${pluginId}:${tabId}`) || ''
  const info = {
    tab: { id: tabId, title: () => namespace, navigation: { address }, close: () => closeDshTab(pluginId, slot) },
    sessionId,
  }
  return {
    t,
    locale: namespace,
    useTabInfo: () => info,
    useLocale: () => t,
    sessionId,
  }
}

function tabAddressOf(pluginId: string, tabId: string) {
  // Resource tabs keep the last requested address so a remount shows the same paper.
  return resourceAddresses.get(`${pluginId}:${tabId}`) || ''
}

function closeDshTab(_pluginId: string, _slot: SlotName) {
  // Pix owns the right panel; closing is a host action. Plugins get a no-op until wired.
}

/**
 * DSH settings sections inject `hooks: { someName: store }`; the section then calls
 * `props.useSomeName(selector)`. Expose one React hook per store, bound to the host React.
 */
function useHooksOf(hooks: Record<string, unknown> | undefined): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  if (!hooks || typeof hooks !== 'object') return out
  for (const [key, value] of Object.entries(hooks)) {
    const store = value as { subscribe(l: () => void): () => void; getSnapshot(): unknown } | null
    if (!store || typeof store.subscribe !== 'function' || typeof store.getSnapshot !== 'function') continue
    const read = (selector?: (v: unknown) => unknown) => { const v = store.getSnapshot(); return selector ? selector(v) : v }
    out[`use${key[0].toUpperCase()}${key.slice(1)}`] = (selector?: (v: unknown) => unknown) =>
      React.useSyncExternalStore(store.subscribe, () => read(selector), () => read(selector))
  }
  return out
}

const resourceAddresses = new Map<string, string>()
/** The resource address a plugin last asked to open in one of its tabs. */
export function dshTabAddress(pluginId: string, tabId: string): string {
  return resourceAddresses.get(`${pluginId}:${tabId}`) || ''
}

/**
 * Host-side resource opener: any plugin may open an address in whichever registered tab claims it
 * (Agentero's library opens papers in the PDF tab this way). Returns the slot key it opened.
 */
export function openDshResource(address: string, openTab: (key: string) => void = () => {}): string | null {
  for (const [id, info] of sidebarTabMeta.entries()) {
    if (info.patterns?.some((p: string) => matchPattern(p, address)) || id === address || info.kind === address) {
      resourceAddresses.set(`${info.pluginId}:${id}`, address)
      const key = `${info.pluginId}:${id}`
      openTab(key)
      return key
    }
  }
  return null
}

function createClientContext(pluginId: string, ui: PluginUiHooks, entryId?: string) {
  let disposed = false
  const disposers: (() => void)[] = []
  const missing = new Set<string>()
  const failures = new Set<string>()
  const pending = new Set<Promise<unknown>>()
  let registered = 0
  const addDispose = (fn: unknown) => {
    // register() already tracks its disposer; an enclosing effect/generator can return it again.
    if (typeof fn !== 'function' || disposers.includes(fn as () => void)) return
    if (disposed) fn()
    else disposers.push(fn as () => void)
  }
  const fail = (label: string, err: unknown) => {
    const reason = `${label}: ${err instanceof Error ? err.message : String(err)}`
    failures.add(reason)
    // Keep the first frames: upstream bundles are minified, so the offset is the only locator.
    const where = err instanceof Error ? (err.stack || '').split('\n').slice(1, 5).join(' <- ') : ''
    console.warn(`[pix-dsh:${pluginId}] ${reason}${where ? ` [${where}]` : ''}`)
    return () => {}
  }
  const run = (label: string, fn: () => unknown, collect = addDispose) => {
    try {
      const result = fn()
      if (result && typeof (result as Promise<unknown>).then === 'function') {
        const task = Promise.resolve(result).then(value => {
          collect(value)
          return value
        }).catch(err => fail(label, err))
        pending.add(task)
        void task.finally(() => pending.delete(task))
        return task
      }
      collect(result)
      return result
    } catch (err) {
      return fail(label, err)
    }
  }
  const resolveSlot = (name: string) => {
    if (Object.hasOwn(SLOT_ALIAS, name)) return SLOT_ALIAS[name]
    // Dynamic Slots: a plugin may declare and consume its own names. They are only rendered
    // by a component that explicitly reads the slot, so an unknown name is not an error.
    if (isDynamicSlot(name)) return name
    missing.add(`slot:${name}`)
    failures.add(`Unsupported slot: ${name}`)
    return undefined
  }

  // Report explicitly required services, not optional ctx.get() feature probes. Still let
  // apply run: e.g. the pet overlay works even when its command picker is unavailable.
  const checkInject = (deps: unknown) => {
    let ready = true
    for (const name of requiredServices(deps)) {
      if (ctx.get(name) != null) continue
      ready = false
      missing.add(`service:${name}`)
      failures.add(`Missing client service: ${name}`)
    }
    return ready
  }

  const slots = {
    register(spec: any, Component: React.ComponentType<any>) {
      if (disposed) return () => {}
      const targetSlot = resolveSlot(String(spec?.name || ''))
      if (!targetSlot) return () => {}
      const id = String((targetSlot === 'main' && spec.key) || spec.id || spec.key || 'main')
      const slotId = id
      const tabInfo = targetSlot === 'sidebar.right.tab' ? sidebarTabMeta.get(id) : undefined
      // DSH tab titles are functions of the open resource address (e.g. the paper name).
      const titleOf = (address: string) =>
        typeof spec?.label === 'function' ? String(spec.label())
          : typeof spec?.title === 'function' ? String(spec.title(address) ?? '')
            : typeof tabInfo?.title === 'function' ? String(tabInfo.title(address) ?? '')
              : String(spec?.title || spec?.label || id)
      // The title is a function of the resource address; resolve it for the address this tab currently shows.
      const resolvedTitle = titleOf(tabAddressOf(pluginId, slotId))
      const Wrapped: React.FC<any> = (slotProps) => {
        // DSH pane tabs may take the session id as their inject argument.
        const sessionId = typeof slotProps?.sessionId === 'string' ? slotProps.sessionId : undefined
        const extra = typeof spec?.inject === 'function' ? spec.inject(sessionId) : undefined
        const std = standardSlotProps(targetSlot, pluginId, slotId, sessionId, resolvedTitle, t)
        return React.createElement(Component, { ...slotProps, ...std, ...(extra || {}), ...useHooksOf(extra?.hooks) })
      }
      const ns = String(spec?.locale || pluginId)
      const t = (key: string, vars?: Record<string, any>) => lookupLocale(ns, key, vars)
      const undo = globalSlots.register(
        pluginId,
        { name: targetSlot, id, title: resolvedTitle, order: Number(spec?.order ?? 100),
          ...(spec?.kind ? { kind: spec.kind } : {}), ...(spec?.icon ? { icon: String(spec.icon) } : {}) },
        Wrapped,
      )
      addDispose(undo)
      registered += 1
      return undo
    },
    inject(slotName: string, callback: () => unknown) {
      if (!resolveSlot(slotName)) return
      return run(`slots.inject(${slotName})`, callback, result => {
        if (result == null || typeof result === 'function') return addDispose(result)
        const sequence = result as Iterable<unknown> & Iterator<unknown>
        const iterator = sequence[Symbol.iterator]?.() ?? sequence
        for (;;) {
          const step = iterator.next()
          if ('then' in step) throw new Error('Expected a synchronous slot iterator')
          addDispose(step.value)
          if (step.done) break
        }
      })
    },
    /** Dynamic Slots (consumer side): read and watch any declared slot name, including plugin-owned ones. */
    entries(slotName: string) {
      const target = resolveSlot(String(slotName || ''))
      return target ? globalSlots.entries(target).map(e => ({
        id: e.id, key: e.key, pluginId: e.pluginId, title: e.title, order: e.order,
        Component: e.Component,
      })) : []
    },
    subscribe(slotName: string, listener: () => void) {
      const target = resolveSlot(String(slotName || ''))
      if (!target || typeof listener !== 'function') return () => {}
      const unsubscribe = globalSlots.subscribeSlot(target, listener)
      addDispose(unsubscribe)
      return unsubscribe
    },
  }

  const locale = {
    register(ns: string, dicts: Record<string, any>) {
      if (disposed) return () => {}
      const prev = localeStore.get(ns)
      localeStore.set(ns, { ...(prev || {}), ...(dicts || {}) })
      const undo = () => {
        if (prev) localeStore.set(ns, prev)
        else localeStore.delete(ns)
      }
      addDispose(undo)
      return undo
    },
    bind(ns: string) {
      return (key: string, vars?: Record<string, any>) => lookupLocale(ns, key, vars)
    },
  }

  const sidebarRightTabs = {
    register(def: { id: string; kind: string; title?: (address?: string) => string; patterns?: string[]; keepMounted?: boolean }) {
      if (disposed) return () => {}
      if (def?.id) sidebarTabMeta.set(def.id, { pluginId, kind: def.kind, title: def.title, patterns: def.patterns })
      const undo = () => { if (def?.id) { sidebarTabMeta.delete(def.id); resourceAddresses.delete(`${pluginId}:${def.id}`) } }
      addDispose(undo)
      return undo
    },
  }

  // Only expose this reviewed commandUi subset to the original pet client.
  // Each mount owns its own decorators; a reload must not retain old callbacks.
  const petUi = pluginId === 'dsh-sidecar:dsh-pet' && entryId === 'dsh-pet'
    ? createPetUi(() => sessionsBridge.list.getSnapshot().current, message => ui.toast(message)) : undefined
  const remote = {
    commands: {
      async execute(sessionId: string, commandLine: string) {
        if (petUi) return petUi.execute(sessionId, commandLine)
        const trimmed = String(commandLine || '').trim().replace(/^\//, '')
        const [name, ...rest] = trimmed.split(/\s+/)
        const res = await fetch('/api/dsh-runtime/command', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name, rawInput: rest.join(' '), sessionId }),
        })
        return res.json().catch(() => ({}))
      },
    },
  }

  // Services of the Client Compatibility SDK. configForms scopes are declared lazily per entry.
  declareConfigForms(pluginId, entryId)
  const ctx: Record<string, any> = new Proxy<Record<string, any>>({
    slots,
    configForms,
    sessions: {
      list: sessionsBridge.list,
      scope: (id: string) => sessionsBridge.scope(id),
      get current() { return sessionsBridge.list.getSnapshot().current || undefined },
    },
    conversation: {
      send: (text: string) => (sessionsBridge.scope(sessionsBridge.list.getSnapshot().current)?.get('conversation') as { send(t: string): Promise<void> } | undefined)?.send(text),
      /** Append a citation to the composer draft; the user still decides whether to send it. */
      draft: (text: string) => { hostBridge?.fillDraft?.(`\n\n${text}`) },
    },
    sidebarRight: {
      openTab(kind: string) {
        for (const [id, info] of sidebarTabMeta.entries()) {
          if (info.kind === kind || id === kind) {
            ui.openRightTab(`${info.pluginId}:${id}`)
            return
          }
        }
      },
      /** Resource tabs: the first declared tab whose patterns claim this address opens with it. */
      openResource(address: string) {
        for (const [id, info] of sidebarTabMeta.entries()) {
          if (info.pluginId !== pluginId) continue
          if (info.patterns?.some((p: string) => matchPattern(p, address)) || id === address || info.kind === address) {
            resourceAddresses.set(`${info.pluginId}:${id}`, address)
            ui.openRightTab(`${info.pluginId}:${id}`)
            return true
          }
        }
        return false
      },
      addressOf(tabId: string) { return resourceAddresses.get(`${pluginId}:${tabId}`) || '' },
    },
    layout: { selectPanel: (key: string | null) => selectDshPanel(pluginId, key) },
    locale,
    remote,
    ...(petUi ? { commandUi: petUi.commandUi, shortcuts: petUi.shortcuts } : {}),
    connection: { baseUrl: window.location.origin, authenticatedUrl: (u: string) => u },
    sidebarRightTabs,
    /** Re-title an open resource tab after a plugin opens a different paper. */
    retitle(id: string, address: string) {
      const info = sidebarTabMeta.get(id)
      if (info) resourceAddresses.set(`${pluginId}:${id}`, address)
    },
    effect(fn: () => unknown, label?: string) {
      return run(label || 'effect', fn)
    },
    inject(deps: unknown, callback: (context: Record<string, any>) => unknown) {
      if (!checkInject(deps)) return () => {}
      return run('inject', () => callback(ctx))
    },
    provide(name: string, value: any) {
      if (disposed) return () => {}
      if (typeof name !== 'string' || !name || value == null) return fail('provide', `Invalid service: ${name}`)
      if (ctx.get(name) != null) return fail('provide', `Duplicate service provider: ${name}`)
      sharedClientServices.set(name, value)
      const undo = () => { if (sharedClientServices.get(name) === value) sharedClientServices.delete(name) }
      addDispose(undo)
      return undo
    },
    get(name: string) {
      return ctx[name] ?? name.split('.').reduce<any>((value, key) => value?.[key], ctx)
    },
  }, {
    get: (target, key) => Reflect.has(target, key) ? target[key as string] : sharedClientServices.get(key as string),
  })
  return {
    ctx, failures, missing, addDispose, fail, checkInject, petUi,
    dispose() {
      disposed = true
      for (const fn of disposers.reverse()) {
        try { fn() } catch (err) { console.warn(`[pix-dsh] dispose ${pluginId}:`, err) }
      }
    },
    get registered() { return registered },
    async settle() {
      // Effects can be long-lived. Do not block unrelated plugins in the sync queue.
      if (pending.size) await new Promise(resolve => window.setTimeout(resolve, 0))
      if (pending.size) failures.add('Async client effect pending')
    },
  }
}

function ensureGlobalModuleLoader() {
  if (window.__ModuleLoader__) return
  window.__ModuleLoader__ = {
    load(spec) {
      pendingLoaders.get(spec.id)?.(spec)
    },
  }
}

export function unloadDshRuntimePlugin(id: string): void {
  const entry = loadedClients.get(id)
  if (!entry) return
  loadedClients.delete(id)
  entry.controller.abort()
  for (const fn of [...entry.disposers].reverse()) {
    try { fn() } catch (err) { console.warn(`[pix-dsh] dispose ${id}:`, err) }
  }
  for (const child of entry.mounted) globalSlots.disposePlugin(`dsh-sidecar:${child}`)
}

async function prepareClient(plugin: DshRuntimePlugin, ui: PluginUiHooks, signal: AbortSignal) {
  ensureGlobalModuleLoader()
  const rev = plugin.client_revision || plugin.version
  const scriptEl = document.createElement('script')
  const factory = await new Promise<ModuleFactory>((resolve, reject) => {
    // The upstream script still registers its npm name, not Pix's synthetic entry id.
    const ids = new Set([plugin.id, plugin.npm_name].filter(Boolean))
    const loaded = (spec: { factory: ModuleFactory }) => {
      if (document.currentScript && document.currentScript !== scriptEl) return
      cleanup()
      resolve(spec.factory)
    }
    const abort = () => {
      cleanup()
      reject(new Error(`Failed to load DSH client bundle: ${plugin.client_url} (${[...ids].join(', ')})`))
    }
    const timer = window.setTimeout(abort, 30000)
    function cleanup() {
      window.clearTimeout(timer)
      signal.removeEventListener('abort', abort)
      for (const id of ids) if (pendingLoaders.get(id) === loaded) pendingLoaders.delete(id)
      scriptEl.remove()
    }
    signal.addEventListener('abort', abort)
    for (const id of ids) pendingLoaders.set(id, loaded)
    scriptEl.src = `${plugin.client_url}?v=${encodeURIComponent(rev)}&t=${Date.now()}`
    scriptEl.async = true
    scriptEl.onerror = abort
    scriptEl.onload = () => { if (pendingLoaders.get(plugin.id) === loaded) abort() }
    try { document.head.appendChild(scriptEl) } catch (err) { cleanup(); reject(err) }
  })

  // The Pix Web adaptation may have the same raw id. Never dispose its slots.
  const mount = createClientContext(`dsh-sidecar:${plugin.id}`, ui, plugin.entry_id || plugin.npm_name)
  signal.throwIfAborted()
  try {
    const mod = factory(dshRequire)
    const applyFn = typeof mod === 'function' ? mod : mod?.apply ?? mod?.default?.apply
    if (typeof applyFn !== 'function' || applyFn === Function.prototype.apply) {
      throw new ClientApplyError('DSH client does not export apply', ['client:apply'])
    }
    const inject = requiredServices(mod?.inject ?? mod?.default?.inject)
    return { plugin, mount, applyFn, inject }
  } catch (err) {
    // Only script/network errors benefit from the cold-start retry loop.
    if (err instanceof ClientApplyError) throw err
    throw new ClientApplyError(String(err), [])
  }
}

type PreparedClient = Awaited<ReturnType<typeof prepareClient>>

async function applyClient({ plugin, mount, applyFn, inject }: PreparedClient, owner: LoadedDshClient) {
  owner.disposers.push(mount.dispose)
  let timer: number | undefined
  let timedOut = false
  try {
    mount.checkInject(inject)
    const result = applyFn(mount.ctx)
    if (result && typeof result.then === 'function') {
      // A stuck apply must not block every other plugin on the shared sync queue.
      await Promise.race([
        Promise.resolve(result).then(mount.addDispose),
        new Promise<never>((_, reject) => {
          timer = window.setTimeout(() => { timedOut = true; reject(Error('Client activation timed out')) }, 10000)
        }),
      ])
    } else mount.addDispose(result)
  } catch (err) {
    mount.fail('apply', err)
    await mount.settle()
    if (timedOut || !mount.registered) {
      if (owner.controller.signal.aborted) return
      owner.disposers.pop()
      mount.dispose()
      throw new ClientApplyError([...mount.failures].join('; '), [...mount.missing])
    }
    // A later optional registration must not remove the pet overlay or other working slots.
  } finally {
    if (timer !== undefined) window.clearTimeout(timer)
  }
  await mount.settle()
  if (owner.controller.signal.aborted) return
  if (mount.petUi) mount.addDispose(mount.petUi.mount())
  owner.mounted.add(plugin.id)
  await reportClientState(plugin, mount.failures.size ? 'partial' : 'mounted',
    [...mount.failures].join('; '), [...mount.missing])
}

class ClientApplyError extends Error {
  constructor(message: string, readonly missing: string[]) { super(message) }
}

function hasClient(p: DshRuntimePlugin) {
  return Boolean(p.enabled && p.has_client && p.client_url)
}

function availableChild(p: DshRuntimePlugin) {
  return hasClient(p) && !['blocked', 'error', 'unsupported'].includes(p.runtime_status ?? '')
}

function canMount(p: DshRuntimePlugin) {
  return p.bundle_entries?.length ? p.enabled : hasClient(p)
}

// A bundle owns one lifetime: changing a provider must also replace consumers that
// captured the old service. Never key the lifetime on browser-reported diagnostics.
function revision(p: DshRuntimePlugin) {
  if (!p.bundle_entries?.length) return p.client_revision || p.version
  return JSON.stringify([p.version, p.client_revision, p.bundle_entries.map(child => [
    child.id, child.npm_name, child.version, child.client_revision, child.client_url,
    availableChild(child), child.client_inject,
  ])])
}

export async function mountDshRuntimePlugin(plugin: DshRuntimePlugin, ui: PluginUiHooks): Promise<void> {
  if (!canMount(plugin)) return unloadDshRuntimePlugin(plugin.id)
  const rev = revision(plugin)
  let owner = loadedClients.get(plugin.id)
  if (!owner || owner.rev !== rev) {
    unloadDshRuntimePlugin(plugin.id)
    owner = { rev, mounted: new Set(), disposers: [], controller: new AbortController() }
    loadedClients.set(plugin.id, owner)
  }
  if (plugin.bundle_entries?.length) return mountBundle(plugin.bundle_entries, ui, owner)
  if (owner.mounted.has(plugin.id)) return
  const { signal } = owner.controller
  try {
    const client = await prepareClient(plugin, ui, signal)
    if (!signal.aborted) await applyClient(client, owner)
  } catch (err) {
    if (!signal.aborted) throw err
  }
}

// DSH's own client packages are supplied by the SDK, never by an installed plugin.
const builtinClients = new Set([
  'locale', 'slots', 'layout', 'remote', 'connection', 'sidebar-right', 'sidebar-right-tabs', 'ui-primitives',
  'ui-settings', 'store', 'config-forms', 'sessions', 'conversation',
].map(name => `@deepseek-ai/dsh-client-${name}`))

function clientDependencies(p: DshRuntimePlugin, byName: Map<string, DshRuntimePlugin | null>) {
  if (!p.npm_name || !byName.get(p.npm_name)) throw Error(`Invalid or duplicate npm name: ${p.npm_name}`)
  const deps = p.client_inject ?? []
  if (!Array.isArray(deps)) throw Error('Invalid client_inject: expected a list')
  if (new Set(deps).size !== deps.length) throw Error(`Duplicate client dependency: ${deps.join(', ')}`)
  const providers: DshRuntimePlugin[] = []
  for (const name of deps) {
    if (typeof name !== 'string' || !name.trim()) throw Error(`Invalid client dependency: ${name}`)
    if (builtinClients.has(name)) continue
    const provider = byName.get(name)
    if (provider === null) throw Error(`Duplicate client dependency provider: ${name}`)
    if (!provider) throw new ClientApplyError(`Missing client dependency: ${name}`, [`plugin:${name}`])
    providers.push(provider)
  }
  return providers
}

function missingServices({ inject, mount }: PreparedClient) {
  return inject.filter(name => mount.ctx.get(name) == null)
}

async function mountBundle(entries: DshRuntimePlugin[], ui: PluginUiHooks, owner: LoadedDshClient) {
  const { signal } = owner.controller
  const byName = new Map<string, DshRuntimePlugin | null>()
  const unavailable = new Map<string, DshRuntimePlugin>()
  const pending = new Map<DshRuntimePlugin, PreparedClient | undefined>()
  for (const p of entries) {
    if (!availableChild(p)) { if (p.npm_name && p.client_url) unavailable.set(p.npm_name, p); continue }
    byName.set(p.npm_name, byName.has(p.npm_name) ? null : p)
    if (!owner.mounted.has(p.id)) pending.set(p, undefined)
  }

  // Package dependencies gate even script execution. Service providers are only
  // known after apply(), so defer prepared consumers until a pass makes no progress.
  while (pending.size && !signal.aborted) {
    const before = pending.size
    for (let [p, client] of pending) {
      if (signal.aborted) return
      try {
        // Name the real cause: the provider exists but its backend is blocked/stopped, not "missing".
        // It is an environment state that a grant or reload clears, so it must stay retryable.
        const blockedDep = (p.client_inject ?? []).map(name => unavailable.get(name)).find(Boolean)
        if (blockedDep) throw Error(
          `Client dependency ${blockedDep.npm_name} is not running (${blockedDep.runtime_status ?? 'unknown'}); grant or enable it, then reload`)
        const deps = clientDependencies(p, byName)
        const failed = deps.find(dep => !pending.has(dep) && !owner.mounted.has(dep.id))
        if (failed) throw Error(`Failed client dependency: ${failed.npm_name}`)
        if (deps.some(dep => pending.has(dep))) continue
        if (!client) {
          client = await prepareClient(p, ui, signal)
          if (signal.aborted) return
          pending.set(p, client)
        }
        if (missingServices(client).length) continue
        await applyClient(client, owner)
      } catch (err) {
        if (signal.aborted) return
        await reportFailure(p, err)
      }
      pending.delete(p)
    }
    if (pending.size !== before) continue
    const waitingForServices = [...pending.values()].some(Boolean)
    for (const [p, client] of pending) {
      if (signal.aborted) return
      if (!client && waitingForServices) continue  // propagate failed providers next pass
      const missing = client && missingServices(client)
      const reason = missing ? `Missing client service: ${missing.join(', ')} (possible dependency cycle)`
        : `Client dependency cycle: ${p.npm_name} -> ${p.client_inject?.join(', ')}`
      await reportClientState(p, 'failed', reason, missing?.map(name => `service:${name}`) ?? [])
      pending.delete(p)
    }
  }
}

async function reportFailure(p: DshRuntimePlugin, err: unknown) {
  await reportClientState(p, 'failed', err instanceof Error ? err.message : String(err),
    err instanceof ClientApplyError ? err.missing : [])
}

let syncChain: Promise<void> = Promise.resolve()

/** Serialize reconciles: boot, a bounded retry loop and focus events may all fire together. */
export function syncDshRuntimePlugins(plugins: DshRuntimePlugin[], ui: PluginUiHooks, commands: HostCommand[] = []): Promise<void> {
  const run = () => {
    const pet = plugins.find(p => p.id === 'dsh-pet' && p.enabled && p.runtime_status === 'running')
    syncPetCommands(pet ? commands : [], Boolean(pet?.gateway?.grants?.includes('agents.run')))
    return syncDshRuntimePluginsInner(plugins, ui)
  }
  syncChain = syncChain.then(run, run)
  return syncChain
}

async function syncDshRuntimePluginsInner(plugins: DshRuntimePlugin[], ui: PluginUiHooks): Promise<void> {
  const active = new Map(plugins.filter(canMount).map(p => [p.id, revision(p)]))
  for (const [id, entry] of loadedClients) {
    if (active.get(id) !== entry.rev) unloadDshRuntimePlugin(id)
  }
  // A cold Node sidecar start can outrun the old single attempt (mount timeout / 503 proxy).
  // Retry with backoff so the pet/overlay appears without the user reloading the app.
  const delays = [0, 1500, 4000, 8000]
  for (const p of plugins) {
    if (!canMount(p)) continue
    let lastError: unknown = null
    for (const delay of delays) {
      if (delay) await new Promise<void>((r) => window.setTimeout(r, delay))
      try {
        await mountDshRuntimePlugin(p, ui)
        lastError = null
        break
      } catch (err) {
        lastError = err
        if (err instanceof ClientApplyError) break
      }
    }
    if (lastError !== null) {
      console.error(`[pix-dsh] failed to mount ${p.id}:`, lastError)
      await reportFailure(p, lastError)
    }
  }
}

/** Tell the backend whether the client bundle mounted, so the plugin card is not misleading. */
async function reportClientState(plugin: DshRuntimePlugin, status: 'mounted' | 'partial' | 'failed',
  error: string, missing: string[]): Promise<void> {
  try {
    await fetch('/api/dsh-runtime/client-state', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      signal: AbortSignal.timeout(3000),
      body: JSON.stringify({
        id: plugin.id, status, error: error.slice(0, 480),
        client_revision: plugin.client_revision ?? undefined, missing_capabilities: missing,
      }),
    })
  } catch { /* best effort */ }
}
