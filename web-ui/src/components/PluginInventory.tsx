import { useCallback, useEffect, useRef, useState } from 'react'
import { apiGet, apiPost } from '../api/client'
import { tr } from '../i18n'
import { useRemoval } from './RemovalProvider'
import type { PluginManifest } from '../kernel/pluginLoader'
import type { DshRuntimePlugin } from '../kernel/dshModuleLoader'

interface Item extends PluginManifest {
  key: string
  source: string
  state: string
  npm_name: string
  compatibility: string
}
export type UpstreamItem = Item & DshRuntimePlugin & {
  runtime: 'dsh-sidecar'
}
type InventoryItem = UpstreamItem | (Item & { runtime: 'web' | 'market' })
interface Inventory {
  items: InventoryItem[]
  sidecar: { running: boolean; port: number }
}

export interface MarketRequest { package?: string; version?: string; key?: string }

export function managePlugin(item: { key: string; version: string }, enabled?: boolean) {
  return apiPost('/api/plugins/manage', {
    op: enabled === undefined ? 'uninstall' : 'toggle', key: item.key, version: item.version, enabled,
  })
}

/** Switch one component of a bundle on its install record. Reversible; the package files stay intact. */
export function manageBundleEntry(item: { key: string; version: string }, entryId: string, enabled: boolean) {
  return apiPost('/api/plugins/manage', {
    op: 'toggle-entry', key: item.key, version: item.version, entry: entryId, enabled,
  })
}

export function usePluginInventory(tab: string) {
  const [inventory, setInventory] = useState<Inventory | null>(null)
  const [error, setError] = useState('')
  const generation = useRef(0)
  const refresh = useCallback(async () => {
    const seq = ++generation.current
    try {
      const next = await apiGet<Inventory>('/api/plugins/inventory')
      if (!Array.isArray(next?.items)) throw new Error('Invalid plugin inventory')
      if (seq !== generation.current) return
      setInventory(next)
      setError('')
    } catch (err) {
      if (seq === generation.current) setError(String(err))
    }
  }, [])
  useEffect(() => {
    void refresh()
    window.addEventListener('focus', refresh)
    return () => { generation.current++; window.removeEventListener('focus', refresh) }
  }, [refresh, tab])
  const items = inventory?.items || []
  const upstream = items.filter((p): p is UpstreamItem => p.runtime === 'dsh-sidecar')
  return { inventory, items, upstream, refresh, error }
}

export function stateLabel(state: string) {
  const labels: Record<string, string> = {
    enabled: tr('已启用', 'Enabled'), disabled: tr('已停用', 'Disabled'),
    running: tr('运行中', 'Running'), stopped: tr('未运行', 'Stopped'),
    blocked: tr('缺少依赖', 'Blocked'),
    unknown: tr('待确认', 'Pending'), loading: tr('加载中', 'Loading'),
    mounted: tr('已挂载', 'Mounted'), partial: tr('部分兼容', 'Partial'),
    unsupported: tr('不支持', 'Unsupported'), 'client-only': tr('仅前端', 'Client only'),
    error: tr('加载失败', 'Load failed'), failed: tr('加载失败', 'Load failed'),
  }
  return labels[state] || state
}

export function sourceLabel(source: string) {
  const labels: Record<string, string> = {
    'pix-native': tr('Pix 原生', 'Pix native'), 'pix-lan': tr('局域网', 'LAN'),
    'dsh-adapter': tr('DSH 受限适配', 'Limited DSH adapter'),
    'pix-adapted': tr('Pix 改造版', 'Pix adaptation'), 'pix-web': 'Pix Web',
    'pix-replacement': tr('Pix 原生替代', 'Pix replacement'), npm: tr('DSH 原包', 'Upstream DSH'),
  }
  return labels[source] || source
}

export function MarketAdapterButton({ installed }: { installed?: UpstreamItem }) {
  return <button type="button" className="dsw-btn-primary" onClick={() => {
    const detail: MarketRequest = installed ? { key: installed.key } : { package: '@dsh-market/plugin' }
    window.dispatchEvent(new CustomEvent('pix:dsh-manage', { detail }))
  }}>{installed ? tr('管理', 'Manage') : tr('安装预检', 'Preflight')}</button>
}

export function MissingCapabilities({ names }: { names?: string[] }) {
  return names?.length ? <small className="pix-market-error">
    {tr('缺少宿主能力：', 'Missing host capabilities: ')}{names.join(' · ')}
  </small> : null
}

export function MarketCards({ items, onChanged, onError }: {
  items: Item[]
  onChanged: (id: string) => void
  onError: (msg: string) => void
}) {
  const [busy, setBusy] = useState(false)
  const confirmRemoval = useRemoval()
  async function remove(item: Item) {
    const disable = item.source === 'pix-native'
    const finish = disable ? null : await confirmRemoval('plugin', `${item.name}@${item.version}`)
    if (!disable && !finish) return
    setBusy(true)
    try {
      await managePlugin(item)
      onChanged(item.id)
    } catch (e) { onError(String(e)) }
    finally { finish?.(); setBusy(false) }
  }
  return <>{items.map(p => <article key={p.key} data-plugin-key={p.key} className="dsw-surface-card dsw-plugin-stack pix-market-card">
    <div className="pix-market-card-heading">
      <strong>{p.name}</strong><span className="dsw-tag">{stateLabel(p.state)}</span>
    </div>
    <small className="pix-market-subline" title={p.id}>{sourceLabel(p.source)}{p.version && ` · v${p.version}`}</small>
    <div className="dsw-muted pix-market-desc">{p.description}</div>
    {p.source === 'pix-native' || p.source === 'pix-lan' ? (
      <div className="pix-market-controls">
        <button type="button" className="dsw-btn-secondary" disabled={busy} onClick={() => void remove(p)}>
          {p.source === 'pix-native' ? tr('停用', 'Disable') : tr('卸载', 'Uninstall')}
        </button>
      </div>
    ) : <small className="dsw-muted">{tr('本地订阅记录 · 只读', 'Local subscription · Read only')}</small>}
  </article>)}</>
}
