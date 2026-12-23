import React, { useSyncExternalStore } from 'react'

/** Slots Pix itself renders. Plugins may additionally declare their own names (Dynamic Slots). */
export type BuiltinSlotName =
  | 'shell.overlay'
  | 'sidebar.panellist'
  | 'sidebar.footer.action'
  | 'main'
  | 'sidebar.right.tab'
  | 'sidebar.right.pane.tab'
  | 'sidebar.right.pane.tab.title'
  | 'conversation.session.header.actions'
  | 'conversation.input.activity'
  | 'conversation.turn.footer'
  | 'settings.section'
  | 'plugins.row.config'

/** Any dotted, lower-case plugin-defined name, e.g. `agentero.pdf.notes`. */
export type DynamicSlotName = string
export type SlotName = BuiltinSlotName | DynamicSlotName

const DYNAMIC = /^[a-z][a-z0-9-]*(?:\.[a-z0-9-]+){1,7}$/
export function isDynamicSlot(name: string): name is DynamicSlotName {
  return DYNAMIC.test(name) && name.length <= 96
}

/** How entries with the same slot name combine. */
export type SlotKind = 'list' | 'single'

export interface SlotSpec {
  name: SlotName
  id: string
  title?: string
  icon?: string
  order?: number
  kind?: SlotKind
}

export interface RegisteredSlot {
  key: string
  pluginId: string
  name: SlotName
  id: string
  title: string
  icon?: string
  order: number
  Component: React.ComponentType<any>
  /** Provider kind; dynamic slots default to `list`, title slots to `single`. */
  kind: SlotKind
}

export class SlotRegistry {
  private buckets = new Map<SlotName, RegisteredSlot[]>()
  private listeners = new Set<() => void>()
  private version = 0
  private snapshotCache = new Map<SlotName, RegisteredSlot[]>()

  register(pluginId: string, spec: SlotSpec, Component: React.ComponentType<any>): () => void {
    if (typeof spec.name !== 'string' || !spec.name) throw new Error('Slot name required')
    const key = `${pluginId}:${spec.id}`
    // Every registration is kept; a single-kind slot exposes only the lowest ordered one.
    const list = (this.buckets.get(spec.name) || []).filter((e) => e.key !== key)
    list.push({
      key,
      pluginId,
      name: spec.name,
      id: spec.id,
      title: spec.title || spec.id,
      icon: spec.icon,
      order: spec.order ?? 100,
      kind: spec.kind ?? (spec.name.endsWith('.title') ? 'single' : 'list'),
      Component,
    })
    list.sort((a, b) => a.order - b.order)
    this.buckets.set(spec.name, list)
    this.notify()
    return () => this.unregister(spec.name, key)
  }

  /** Subscribe to one slot name; the listener runs only when that slot's visible entries change. */
  subscribeSlot(name: string, listener: () => void): () => void {
    let last = this.entries(name)
    return this.subscribe(() => {
      const next = this.entries(name)
      if (next !== last) { last = next; listener() }
    })
  }

  unregister(name: SlotName, key: string): void {
    const cur = this.buckets.get(name)
    if (!cur) return
    const next = cur.filter((e) => e.key !== key)
    if (next.length !== cur.length) {
      this.buckets.set(name, next)
      this.notify()
    }
  }

  disposePlugin(pluginId: string): void {
    let changed = false
    for (const [name, list] of this.buckets.entries()) {
      const next = list.filter((e) => e.pluginId !== pluginId)
      if (next.length !== list.length) {
        this.buckets.set(name, next)
        changed = true
      }
    }
    if (changed) this.notify()
  }

  entries(name: SlotName): RegisteredSlot[] {
    let cached = this.snapshotCache.get(name)
    if (!cached) {
      const all = this.buckets.get(name) || []
      // Single-kind slots (e.g. tab titles) expose one provider; the next takes over when it leaves.
      cached = all[0]?.kind === 'single' ? all.slice(0, 1) : all
      this.snapshotCache.set(name, cached)
    }
    return cached
  }

  subscribe = (cb: () => void): (() => void) => {
    this.listeners.add(cb)
    return () => this.listeners.delete(cb)
  }

  getVersion(): number {
    return this.version
  }

  private notify(): void {
    this.version += 1
    this.snapshotCache.clear()
    for (const cb of this.listeners) cb()
  }
}

export const globalSlots = new SlotRegistry()

export function useSlotEntries(name: SlotName): RegisteredSlot[] {
  return useSyncExternalStore(
    globalSlots.subscribe,
    () => globalSlots.entries(name),
    () => globalSlots.entries(name)
  )
}

export class PluginErrorBoundary extends React.Component<
  { pluginId: string; children: React.ReactNode; fallback?: React.ReactNode; label?: string },
  { error: string | null }
> {
  state = { error: null as string | null }

  static getDerivedStateFromError(err: Error) {
    return { error: err?.message || String(err) }
  }

  render() {
    if (this.state.error !== null) {
      if (this.props.fallback !== undefined) return this.props.fallback
      // The label names what the user was looking at (a tab title); the id stays for diagnosis.
      return (
        <div className="dsw-surface-card" style={{ borderColor: 'var(--dsw-alias-danger)' }}>
          <div style={{ color: 'var(--dsw-alias-danger)', fontWeight: 600, fontSize: 12 }}>
            {this.props.label ? <>{this.props.label} <span className="dsw-muted" style={{ fontWeight: 400 }}>渲染异常</span></> : `插件 ${this.props.pluginId} 渲染异常`}
          </div>
          <div className="dsw-muted" style={{ marginTop: 4 }}>{this.state.error}</div>
          <div className="dsw-muted" style={{ marginTop: 4, fontSize: 11, wordBreak: 'break-all' }}>{this.props.pluginId}</div>
        </div>
      )
    }
    return this.props.children
  }
}

export function Slot({ name, props }: { name: SlotName; props: Record<string, any> }) {
  const entries = useSlotEntries(name)
  if (!entries.length) return null
  return (
    <>
      {entries.map((entry) => (
        <PluginErrorBoundary key={entry.key} pluginId={entry.pluginId}>
          <entry.Component {...props} />
        </PluginErrorBoundary>
      ))}
    </>
  )
}
