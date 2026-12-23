import React, { Suspense, useEffect } from 'react'
import { tr } from '../i18n'
import { globalSlots, PluginErrorBoundary, useSlotEntries, type RegisteredSlot } from './slots'

// Keep selection in the host's page state. A stale close/disposer must never navigate
// away from an unrelated Pix page, even if a plugin is upgraded in the same tick.
export type DshPanel = RegisteredSlot
const listeners = new Set<(pluginId: string, panel: DshPanel | null) => void>()

function findPanel(entries: RegisteredSlot[], pluginId: string, key: string) {
  return entries.find(entry => entry.pluginId === pluginId && entry.id === key)
}

/** pluginId is the namespaced slot owner (dsh-sidecar:<id>); key is the original main.key. */
export function selectDshPanel(pluginId: string, key: string | null) {
  const panel = key === null ? null : findPanel(globalSlots.entries('main'), pluginId, key)
  if (panel === undefined || !pluginId.startsWith('dsh-sidecar:')) return
  for (const notify of listeners) notify(pluginId, panel)
}

export function useDshNavigation<Page extends string>(
  setPage: React.Dispatch<React.SetStateAction<Page | 'chat' | DshPanel>>,
) {
  useEffect(() => {
    const select = (pluginId: string, panel: DshPanel | null) => {
      if (panel) setPage(panel)
      else setPage(prev => typeof prev !== 'string' && prev.pluginId === pluginId ? 'chat' : prev)
    }
    listeners.add(select)
    const unsubscribe = globalSlots.subscribe(() => {
      const mains = globalSlots.entries('main')
      setPage(prev => typeof prev !== 'string' && !mains.includes(prev) ? 'chat' : prev)
    })
    return () => {
      listeners.delete(select)
      unsubscribe()
    }
  }, [setPage])
}

export function DshSidebarPanels({ active }: { active?: DshPanel }) {
  const icons = useSlotEntries('sidebar.panellist')
  const mains = useSlotEntries('main')
  return <>{icons.map(icon => {
    if (!icon.pluginId.startsWith('dsh-sidecar:')) return null
    const panel = findPanel(mains, icon.pluginId, icon.id)
    if (!panel) return null
    const selected = active === panel
    const label = icon.id === 'dsh-market' ? 'DSH Market' : icon.title
    return <button key={icon.key} type="button" className="side-action" data-dsh-panel={icon.id}
      aria-current={selected ? 'page' : undefined} title={label}
      style={selected ? { borderColor: 'var(--dsw-alias-accent)' } : undefined}
      onClick={() => selectDshPanel(icon.pluginId, selected ? null : icon.id)}>
      <PluginErrorBoundary pluginId={icon.pluginId} fallback={<span>!</span>}>
        <Suspense fallback={null}><icon.Component size={16} active={selected}/></Suspense>
      </PluginErrorBoundary>
      {label}
    </button>
  })}</>
}

export function DshSidebarFooter() {
  const actions = useSlotEntries('sidebar.footer.action').filter(entry => entry.pluginId.startsWith('dsh-sidecar:'))
  if (!actions.length) return null
  return <div className="sidebar-actions" style={{ maxHeight: '25%', overflowY: 'auto' }}>
    {actions.map(entry => <PluginErrorBoundary key={entry.key} pluginId={entry.pluginId}>
      <Suspense fallback={null}><entry.Component wide={true}/></Suspense>
    </PluginErrorBoundary>)}
  </div>
}

export function DshMainPanel({ panel }: { panel: DshPanel }) {
  return <main data-dsh-main={panel.id} style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
    <button type="button" className="dsw-ghost-sm" style={{ alignSelf: 'flex-start', margin: 6 }}
      onClick={() => selectDshPanel(panel.pluginId, null)}>← {tr('返回聊天', 'Back to chat')}</button>
    <div style={{ flex: 1, minHeight: 0, overflow: 'auto', position: 'relative' }}>
      <PluginErrorBoundary key={panel.key} pluginId={panel.pluginId}>
        <Suspense fallback={null}><panel.Component/></Suspense>
      </PluginErrorBoundary>
    </div>
  </main>
}
