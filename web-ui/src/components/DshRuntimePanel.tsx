import { useState } from 'react'
import { ChevronDown, ChevronRight, Power, RefreshCw, Settings, Trash2 } from 'lucide-react'
import { apiPost } from '../api/client'
import { tr } from '../i18n'
import { manageBundleEntry, managePlugin, MissingCapabilities, sourceLabel, stateLabel, type UpstreamItem } from './PluginInventory'
import { unloadDshRuntimePlugin } from '../kernel/dshModuleLoader'
import { PluginErrorBoundary, useSlotEntries, type RegisteredSlot } from '../kernel/slots'
import { PixDialog } from './PixDialog'
import { useRemoval } from './RemovalProvider'

/** A plugin's in-row config: `#` joins the bundle id and the entry id in DSH's slot key. */
export function rowConfigFor(p: UpstreamItem, slots: RegisteredSlot[]): RegisteredSlot | undefined {
  // Bundle children mount as their own plugin ids (dsh-sidecar:bundle-<hash>); the DSH slot key
  // still names the bundle npm name and the entry id, so match on either side.
  const pluginIds = new Set([`dsh-sidecar:${p.id}`, ...(p.bundle_entries || []).map(child => `dsh-sidecar:${child.id}`)])
  const keys = new Set<string>()
  for (const child of p.bundle_entries || []) keys.add(`${p.npm_name}#${child.entry_id}`)
  if (p.npm_name && p.entry_id) keys.add(`${p.npm_name}#${p.entry_id}`)
  const byKey = slots.find(s => pluginIds.has(s.pluginId) && keys.has(s.id))
  if (byKey) return byKey
  // Older clients register without the bundle prefix; fall back to the entry id alone.
  const entryIds = new Set((p.bundle_entries || []).map(child => child.entry_id))
  return slots.find(s => pluginIds.has(s.pluginId) && entryIds.has(s.id))
}

/** DSH's plugins.row.config: a one-line summary that expands into the plugin's own form. */
function RowConfig({ slot }: { slot: RegisteredSlot }) {
  const [open, setOpen] = useState(false)
  return <div className="pix-row-config">
    <PluginErrorBoundary pluginId={slot.pluginId} fallback={null}>
      {!open && <div className="pix-row-config-summary"><slot.Component view="summary" /></div>}
    </PluginErrorBoundary>
    <button type="button" className="pix-market-link pix-row-config-toggle" aria-expanded={open} onClick={() => setOpen(v => !v)}>
      {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />} {open ? tr('收起配置', 'Hide settings') : tr('配置', 'Settings')}
    </button>
    {open && <div className="pix-row-config-body dsw-plugin-stack">
      <PluginErrorBoundary pluginId={slot.pluginId} label={tr('插件配置', 'Plugin settings')}
        fallback={<small className="pix-market-error">{tr('此配置表单渲染异常，不影响其它插件和对话。', 'This form failed to render; other plugins and chats are unaffected.')}</small>}>
        <slot.Component />
      </PluginErrorBoundary>
    </div>}
  </div>
}

function GatewayGrants({ gateway, busy, onSave }: {
  gateway: NonNullable<UpstreamItem['gateway']>
  busy: boolean
  onSave: (grants: string[]) => Promise<void>
}) {
  const [grants, setGrants] = useState(gateway.grants)
  const [error, setError] = useState('')
  const options = [
    ['sessionQuery', tr('只读访问当前所选对话的近期文本。', 'Read recent text in the currently selected chat (read-only).')],
    ['tools', tr('允许前台 Pi 模型调用插件工具。新 Pi 会话刷新工具，撤销立即生效。', 'Let the foreground Pi model call plugin tools. Tools refresh in new Pi sessions; revocation is immediate.')],
    ['agents', tr('请求在所选对话中生成引用草稿，需用户确认。', 'Request a citation draft in the selected chat with your confirmation.')],
    ['agents.run', tr('调用独立 Pi 文本任务或旧版模型接口，会消耗额度，需先授权 agents。', 'Use independent Pi text tasks or legacy model calls. Costs credits and requires agents.')],
  ]
  const changed = grants.length !== gateway.grants.length || grants.some(name => !gateway.grants.includes(name))

  function toggle(name: string, checked: boolean) {
    setError('')
    setGrants(checked ? [...grants, name] : grants.filter(g => g !== name && !(name === 'agents' && g === 'agents.run')))
  }

  async function save() {
    setError('')
    try { await onSave(grants) }
    catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }

  return <div className="pix-gateway-options">
    <p>{tr('隔离的设置和存储始终可用。以下权限默认关闭，对整个插件包生效。', 'Isolated settings and storage are always available. Optional permissions default to off and apply to the whole bundle.')}</p>
    <p>{tr('这不是沙箱。请仅授权可信模块。', 'This is not a sandbox. Only grant access to trusted modules.')}</p>
    {options.map(([name, description]) => <label key={name}>
      <input type="checkbox" checked={grants.includes(name)}
        disabled={busy || (name === 'agents.run' && !grants.includes('agents'))}
        onChange={e => toggle(name, e.target.checked)} />
      <span><code>{name}</code> · {description}</span>
    </label>)}
    {!!gateway.available.length && <p className="dsw-muted">{tr('宿主提供（不代表已启用）', 'Host-provided (not necessarily active)')}: {gateway.available.join(', ')}</p>}
    {!!gateway.tools.length && <p className="dsw-muted">{tr('已在网关注册的工具', 'Tools registered in the gateway')}: {gateway.tools.join(', ')}</p>}
    {error && <p className="pix-market-error" role="alert">{error}</p>}
    <div className="pix-market-controls">
      <button type="button" className="dsw-btn-secondary" disabled={busy || !changed} onClick={() => void save()}>
        {tr('保存权限', 'Save permissions')}
      </button>
    </div>
  </div>
}

function Services({ item }: { item: { requires?: string[]; provides?: string[] } }) {
  return <>
    {!!item.requires?.length && <small>{tr('依赖', 'Requires')}: {item.requires.join(', ')}</small>}
    {!!item.provides?.length && <small>{tr('提供', 'Provides')}: {item.provides.join(', ')}</small>}
  </>
}

export function DshRuntimePanel({ onChanged, onToast, plugins }: {
  onChanged: () => Promise<void>
  onToast: (msg: string) => void
  plugins: UpstreamItem[]
  installedOnly?: boolean
}) {
  const confirmRemoval = useRemoval()
  const [busy, setBusy] = useState(false)
  const [detail, setDetail] = useState<string>()
  const settings = useSlotEntries('settings.section')
  const rowConfigs = useSlotEntries('plugins.row.config')
  const selected = plugins.find(p => p.key === detail)

  async function saveGrants(item: UpstreamItem, grants: string[]) {
    if (busy || !item.gateway) return
    const list = grants.join(', ') || tr('无（撤销全部可选权限）', 'None (revoke all optional permissions)')
    if (!window.confirm(`${item.npm_name}@${item.version}\n${tr('将整个插件包的可选权限设为：', 'Set optional permissions for the whole bundle to: ')}${list}\n${tr('仅授权可信模块。这里没有沙箱保护。确认保存？', 'Trusted modules only. There is no sandbox. Save changes?')}`)) return
    setBusy(true)
    try {
      await apiPost('/api/plugins/manage', {
        op: 'capabilities', key: item.key, version: item.version, revision: item.gateway.revision, grants, confirm: true,
      })
      await onChanged()
    } finally { setBusy(false) }
  }

  /** Stop or restore one bundle component (e.g. the Notes and Library panels) without touching the package. */
  async function toggleEntry(p: UpstreamItem, child: { entry_id?: string; npm_name: string; enabled: boolean }) {
    if (!child.entry_id) return
    if (busy) return
    const label = child.entry_id
    if (!child.enabled) { /* enabling needs no confirmation */ }
    else if (!window.confirm(tr(`停用组件「${label}」？它的面板和前端会消失，后端与其它组件不受影响；随时可以重新启用。`, `Disable component "${label}"? Its panel and client go away; the host and other components are unaffected. You can re-enable it any time.`))) return
    setBusy(true)
    try {
      await manageBundleEntry(p, child.entry_id, !child.enabled)
      await onChanged()
    } catch (e) { onToast(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }

  async function action(p: UpstreamItem, op: 'toggle' | 'uninstall' | 'reload') {
    if (busy) return
    const finish = op === 'uninstall' ? await confirmRemoval('plugin', `${p.npm_name}@${p.version}`) : null
    if (op === 'uninstall' && !finish) return
    setBusy(true)
    try {
      if (op === 'reload') unloadDshRuntimePlugin(p.id)
      else await managePlugin(p, op === 'toggle' ? !p.enabled : undefined)
      await onChanged()
      if (op === 'uninstall') setDetail(undefined)
    } catch (e) { onToast(e instanceof Error ? e.message : String(e)) }
    finally { finish?.(); setBusy(false) }
  }

  return <>
    {plugins.map(p => {
      const rowConfig = p.enabled ? rowConfigFor(p, rowConfigs) : undefined
      return <article key={p.key} data-plugin-key={p.key} className="dsw-surface-card dsw-plugin-stack pix-market-card">
      <div className="pix-market-card-heading">
        <strong>{p.name}</strong>
        <span className="dsw-tag" data-state={p.state}>{stateLabel(p.state)}</span>
      </div>
      <small className="pix-market-subline">{sourceLabel(p.source)} · v{p.version}
        {!!p.bundle_entries?.length && ` · ${p.bundle_entries.length} ${tr('个组件', 'components')}`}
      </small>
      {p.description && <p className="pix-market-desc">{p.description}</p>}
      {rowConfig && <RowConfig slot={rowConfig} />}
      <div className="pix-market-controls">
        <button type="button" className="dsw-btn-secondary" disabled={busy} onClick={() => void action(p, 'toggle')}>
          <Power size={12} /> {p.enabled ? tr('停用', 'Disable') : tr('启用', 'Enable')}
        </button>
        <button type="button" className="pix-market-link" onClick={() => setDetail(p.key)}>{tr('详情', 'Details')}</button>
        <button type="button" className="dsw-icon-btn pix-market-remove" disabled={busy} title={tr('卸载', 'Uninstall')}
          aria-label={tr('卸载', 'Uninstall')} onClick={() => void action(p, 'uninstall')}><Trash2 size={14} /></button>
      </div>
    </article>})}
    {selected && <PixDialog title={selected.name} onClose={() => setDetail(undefined)}>
      <div className="dsw-plugin-stack pix-market-detail">
        <code>{selected.npm_name}@{selected.version}</code>
        <div className="pix-market-meta">
          <span>{tr('后端', 'Host')}: {selected.has_host ? stateLabel(selected.runtime_status || 'unknown') : '—'}</span>
          <span>{tr('前端', 'Client')}: {selected.has_client ? stateLabel(selected.client_state || 'unknown') : '—'}</span>
          {selected.compatibility === 'unverified' && <small>{tr('功能未验证', 'Functionality unverified')}</small>}
        </div>
        <p>{selected.description}</p>
        <MissingCapabilities names={selected.missing_capabilities} />
        {selected.npm_name === 'dsh-pet' && <div className="dsw-surface-card dsw-plugin-stack">
          <strong>{tr('桌宠命令', 'Pet commands')}</strong>
          <span>{tr('输入 /pet 选择桌宠，/chat 消息 与它对话，/balance 请求显示余额。', 'Use /pet to pick a pet, /chat message to chat and /balance to request the balance.')}</span>
          <small className="dsw-muted">{tr('桌宠快捷键：Ctrl+Shift+P 侧栏对话，J 浮窗，M 语音，S 截图。语音和截图仍需设备支持与授权。',
            'Ctrl+Shift+P: sidebar, J: floating chat, M: voice, S: capture. Device permissions still apply.')}</small>
          <small className="dsw-muted">{tr('桌宠 AI 对话需要授权 agents 和 agents.run，可能消耗额度。余额取决于插件支持的账户，不会读取 Pix-H 的密钥。',
            'AI chat requires agents and agents.run and may incur charges. Balance depends on supported accounts; the plugin is not given Pix-H keys.')}</small>
        </div>}
        {selected.gateway && <details className="pix-gateway">
          <summary>{tr('网关权限', 'Gateway permissions')} · {tr('已授权', 'Granted')}: {selected.gateway.grants.length}</summary>
          <GatewayGrants key={JSON.stringify([selected.key, selected.version, selected.gateway.revision, selected.gateway.grants])}
            gateway={selected.gateway} busy={busy} onSave={grants => saveGrants(selected, grants)} />
        </details>}
        {!!selected.routes?.length && <small>{tr('服务路径', 'Routes')}: {selected.routes.map(r => r.path).join(', ')}</small>}
        {!selected.bundle_entries?.length && <Services item={selected} />}
        {!selected.bundle_entries?.length && selected.failures?.map((msg, i) => <small className="pix-market-error" key={i}>{msg}</small>)}
        {selected.client_error && <small className="pix-market-error">{selected.client_error}</small>}
        {selected.bundle_entries?.map(child => <section key={child.id} className="dsw-plugin-stack pix-market-draft" data-bundle-entry={child.entry_id}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <strong>{child.entry_id} · {stateLabel(child.runtime_status || 'unknown')}</strong>
            {selected.enabled && <button type="button" className="pix-market-link" disabled={busy} style={{ marginLeft: 'auto' }}
              onClick={() => void toggleEntry(selected, child)}>{child.enabled ? tr('停用组件', 'Disable component') : tr('启用组件', 'Enable component')}</button>}
          </div>
          <small>{child.npm_name} {child.version} {child.has_client && ` · ${tr('前端', 'Client')}: ${stateLabel(child.client_state || 'unknown')}`}</small>
          <Services item={child} />
          {child.failures?.map((msg, i) => <small className="pix-market-error" key={i}>{msg}</small>)}
          {child.client_error && <small className="pix-market-error">{child.client_error}</small>}
        </section>)}
        {selected.enabled && (() => { const rc = rowConfigFor(selected, rowConfigs); return rc && <section className="dsw-plugin-stack pix-market-draft">
          <RowConfig slot={rc} />
        </section> })()}
        {selected.enabled && settings.filter(slot => slot.pluginId === selected.key ||
          selected.bundle_entries?.some(child => slot.pluginId === `dsh-sidecar:${child.id}`)).map(slot =>
            <section className="dsw-plugin-stack pix-market-draft" key={slot.key}>
              <strong><Settings size={14} /> {slot.title}</strong>
              <PluginErrorBoundary pluginId={slot.pluginId} fallback={<small className="pix-market-error">{tr('此设置页渲染异常，不影响其它插件和对话。', 'This settings section failed to render; other plugins and chats are unaffected.')}</small>}>
                <slot.Component />
              </PluginErrorBoundary>
            </section>)}
        {selected.enabled && selected.has_client && <div className="pix-market-controls">
          <button type="button" className="dsw-btn-secondary" disabled={busy} onClick={() => void action(selected, 'reload')}>
            <RefreshCw size={12} /> {tr('重载客户端', 'Reload client')}
          </button>
        </div>}
      </div>
    </PixDialog>}
  </>
}
