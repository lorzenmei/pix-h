import React, { useEffect, useState } from 'react'
import * as LucideIcons from 'lucide-react'
import { Bot, Puzzle, X } from 'lucide-react'
import { tr } from '../i18n'
import { PluginErrorBoundary, useSlotEntries } from '../kernel/slots'
import { dshTabAddress } from '../kernel/dshModuleLoader'
import { SubagentInspectorPanel } from './SubagentInspectorPanel'

export const SUBAGENT_TAB_KEY = '__pix_subagents__'

interface RightPanelProps {
  open: boolean
  activeTabKey: string
  slotProps: Record<string, any>
  subagentCandidateIds?: string[]
  onSelectTab: (key: string) => void
  onClose: () => void
  onOpenMarket: () => void
}

export function RightPanel({
  open,
  activeTabKey,
  slotProps,
  subagentCandidateIds = [],
  onSelectTab,
  onClose,
  onOpenMarket,
}: RightPanelProps) {
  const tabs = useSlotEntries('sidebar.right.tab')
  // DSH plugins address the selected chat by an opaque id, never by journal path.
  const sessionFile = String(slotProps?.session?.sessionFile || '')
  const [dshSessionId, setDshSessionId] = useState('')
  useEffect(() => {
    let alive = true
    if (!sessionFile) { setDshSessionId(''); return }
    crypto.subtle.digest('SHA-256', new TextEncoder().encode(sessionFile)).then(buf => {
      if (alive) setDshSessionId([...new Uint8Array(buf)].map(b => b.toString(16).padStart(2, '0')).join(''))
    })
    return () => { alive = false }
  }, [sessionFile])
  if (!open) return null

  const showSubagentTab = activeTabKey === SUBAGENT_TAB_KEY || subagentCandidateIds.length > 0
  const isSubagentActive = activeTabKey === SUBAGENT_TAB_KEY
  const current = isSubagentActive ? null : (tabs.find((t) => t.key === activeTabKey) || tabs[0])

  return (
    <aside className="right-sidebar">
      <div className="right-tabs">
        {showSubagentTab && (
          <button
            className={`right-tab ${isSubagentActive ? 'active' : ''}`}
            onClick={() => onSelectTab(SUBAGENT_TAB_KEY)}
          >
            <Bot size={14} />
            <span>{tr('子智能体', 'Subagents')}</span>
          </button>
        )}
        {tabs.map((tab) => {
          const IconComp = tab.icon ? (LucideIcons as any)[tab.icon] : Puzzle
          const isActive = !isSubagentActive && current?.key === tab.key
          // A resource tab shows the opened paper/vault item once a plugin claims an address.
          const address = tab.pluginId.startsWith('dsh-sidecar:') ? dshTabAddress(tab.pluginId, tab.id) : ''
          const resource = address ? decodeURIComponent(address.split('/').pop() || address) : ''
          return (
            <button
              key={tab.key}
              className={`right-tab ${isActive ? 'active' : ''}`}
              onClick={() => onSelectTab(tab.key)}
            >
              {IconComp && <IconComp size={14} />}
              <span title={address || undefined}>{resource || tab.title}</span>
            </button>
          )
        })}
        <button
          className="dsw-icon-btn"
          style={{ marginLeft: 'auto', flexShrink: 0 }}
          title="收起右侧栏"
          onClick={onClose}
        >
          <X size={15} />
        </button>
      </div>

      <div className="right-body">
        {isSubagentActive ? (
          <SubagentInspectorPanel
            key={String(slotProps?.session?.sessionFile || '')}
            sessionFile={String(slotProps?.session?.sessionFile || '')}
            candidateIds={subagentCandidateIds}
          />
        ) : current ? (
          // An upstream panel may throw on its own (e.g. no vault configured). That must never
          // take down the App tree: the composer would be left as a dead DOM node that still
          // accepts IME input but never shows it.
          <PluginErrorBoundary key={current.key} pluginId={current.pluginId} label={current.title}>
            <current.Component {...slotProps} sessionId={dshSessionId} />
          </PluginErrorBoundary>
        ) : (
          <div className="dsw-surface-card" style={{ textAlign: 'center', padding: 24 }}>
            <div className="dsw-muted" style={{ marginBottom: 12 }}>
              暂无启用的右侧栏插件
            </div>
            <button className="dsw-btn-primary" onClick={onOpenMarket}>
              前往 DSH 插件市场
            </button>
          </div>
        )}
      </div>
    </aside>
  )
}
