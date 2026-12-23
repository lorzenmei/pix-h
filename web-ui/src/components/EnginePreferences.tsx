import { useEffect, useId, useState, type ReactNode } from 'react'
import { Bot, Cable, Wrench } from 'lucide-react'
import { apiGet, apiPost } from '../api/client'
import { tr, useLanguage } from '../i18n'
import '../styles/engine-preferences.css'

export type EnginePreferencesTab = 'preferences' | 'mcp'

type Transport = 'auto' | 'websocket' | 'sse'
type Server = { id: string; kind: 'native' | 'external'; configured: boolean; enabled: boolean; managed: boolean; tools: string[] }
type Inventory = { mcp_available: boolean; servers: Server[] }
type EngineInfo = { transport: Transport }

export interface EnginePreferencesProps {
  initialTab?: EnginePreferencesTab
  skillsMode: string
  mcpEnabled: boolean
  onSettingsChanged: (patch: { skills_mode: string }) => Promise<void>
  onToast: (message: string) => void
}

function Field({ title, detail, children }: { title: string; detail: string; children: (id: string) => ReactNode }) {
  const id = useId()
  return <div className="engine-field">
    <div><label className="dsw-card-title" htmlFor={id}>{title}</label><div className="dsw-muted" id={`${id}-hint`}>{detail}</div></div>
    {children(id)}
  </div>
}

export function EnginePreferences({ initialTab = 'preferences', skillsMode, mcpEnabled, onSettingsChanged, onToast }: EnginePreferencesProps) {
  useLanguage()
  const [tab, setTab] = useState(initialTab)
  const [engine, setEngine] = useState<EngineInfo | null>(null)
  const [inventory, setInventory] = useState<Inventory | null>(null)
  const [busy, setBusy] = useState(false)
  const [loadFailed, setLoadFailed] = useState(false)
  const [reload, setReload] = useState(0)

  useEffect(() => {
    let current = true
    apiGet<EngineInfo & Inventory>('/api/settings/engine').then(data => {
      if (current) { setEngine(data); setInventory(data) }
    }).catch(() => { if (current) setLoadFailed(true) })
    return () => { current = false }
  }, [reload])

  const saved = () => onToast(tr('已保存；新对话生效。', 'Saved. Applies to new chats.'))
  async function update(save: () => Promise<void>) {
    setBusy(true)
    try { await save() }
    catch { onToast(tr('无法保存引擎偏好，请重试。', 'Could not save engine preferences. Try again.')) }
    finally { setBusy(false) }
  }
  async function patchEngine(patch: Partial<EngineInfo>) {
    await update(async () => { setEngine(await apiPost<EngineInfo>('/api/settings/engine', patch)); saved() })
  }
  function toggleServer(server: Server) {
    const enabled = !server.enabled
    if (enabled && !window.confirm(`${tr('仅启用你信任的 MCP 服务；它可能运行本地程序或连接外部服务。', 'Enable only MCP servers you trust; they may run local programs or connect to external services.') }\n\n${server.id}`)) return
    void update(async () => {
      setInventory(await apiPost<Inventory>('/api/settings/engine/mcp', { id: server.id, enabled, ...(enabled ? { confirm_enable: true } : {}) }))
      saved()
    })
  }

  return <section className="engine-preferences" aria-label={tr('引擎偏好', 'Engine preferences')}>
    <div className="engine-tabs" aria-label={tr('引擎偏好', 'Engine preferences')}>
      <button type="button" className="dsw-btn-secondary" aria-pressed={tab === 'preferences'} onClick={() => setTab('preferences')}><Bot size={15} />{tr('引擎偏好', 'Engine preferences')}</button>
      <button type="button" className="dsw-btn-secondary" aria-pressed={tab === 'mcp'} onClick={() => setTab('mcp')}><Wrench size={15} />{tr('MCP 工具', 'MCP tools')}</button>
    </div>
    <p className="dsw-muted engine-note">{tr('更改会用于新启动的 Pi 会话，不会中断当前对话。', 'Changes apply to newly launched Pi sessions and do not interrupt the current chat.')}</p>
    {loadFailed && <div role="alert" className="engine-field">
      <span>{tr('无法读取引擎配置。', 'Could not load engine preferences.')}</span>
      <button type="button" className="dsw-btn-secondary" onClick={() => { setLoadFailed(false); setReload(n => n + 1) }}>{tr('重试', 'Retry')}</button>
    </div>}
    {tab === 'preferences' ? <div className="dsw-surface-card engine-card">
      <Field title={tr('Pix Skill 加载模式', 'Pix Skill loading mode')}
        detail={tr('自选模式在 Pi 读取技能时询问；拒绝、关闭或超时均不加载。', 'Ask first prompts when Pi reads a skill. Denial, dismissal, or timeout skips loading it.')}>
        {id => <select id={id} aria-describedby={`${id}-hint`} className="composer-select" disabled={busy} value={skillsMode}
          onChange={e => void update(() => onSettingsChanged({ skills_mode: e.target.value }))}>
          <option value="auto">{tr('自动 (auto)', 'Automatic')}</option><option value="ask">{tr('自选确认 (ask)', 'Ask first')}</option><option value="off">{tr('关闭', 'Off')}</option>
        </select>}
      </Field>
      <Field title={tr('上游流式传输协议', 'Upstream streaming transport')}
        detail={tr('只影响 Pi 与模型服务的连接，不影响 Pix 界面的连接。是否支持 WS 由模型服务决定；受信任项目可覆盖此默认设置。', 'Affects the connection between Pi and the model provider, not the Pix UI. WS support depends on the provider; trusted projects can override this default.')}>
        {id => <select id={id} aria-describedby={`${id}-hint`} className="composer-select" disabled={busy || !engine} value={engine?.transport ?? ''}
          onChange={e => void patchEngine({ transport: e.target.value as Transport })}>
          {!engine && <option value="">—</option>}
          <option value="auto">{tr('自动选择', 'Auto')}</option><option value="websocket">WebSocket (WS)</option><option value="sse">SSE</option>
        </select>}
      </Field>
    </div> : <>
      {!mcpEnabled && <p className="dsw-muted">{tr('MCP 工具总开关已关闭，可在「高级」中开启。', 'The MCP master switch is off. Enable it in Advanced.')}</p>}
      <p className="dsw-muted engine-note"><Cable size={14} />{tr('仅显示全局配置；不会为查看工具而启动 MCP 服务，也不显示命令或凭据。', 'Shows global configuration only. Listing does not launch MCP servers or reveal commands or credentials.')}</p>
      {!inventory && !loadFailed && <p role="status" className="dsw-muted">{tr('正在加载', 'Loading')}</p>}
      {inventory && !inventory.mcp_available && <p role="alert">{tr('无法读取 MCP 配置，请在本机检查 mcp.json。', 'Could not read MCP configuration. Check mcp.json locally.')}</p>}
      {inventory?.mcp_available && (['native', 'external'] as const).map(kind => <section key={kind} className="dsw-surface-card engine-card">
        <h3>{kind === 'native' ? tr('Pix 内置 MCP', 'Pix native MCP') : tr('外部 MCP 服务', 'External MCP servers')}</h3>
        {!inventory.servers.some(s => s.kind === kind) && <div className="dsw-muted">{tr('未配置任何外部 MCP 服务。', 'No external MCP servers configured.')}</div>}
        {inventory.servers.filter(s => s.kind === kind).map(server => <div key={server.id} className="engine-field">
          <div className="engine-server">
            <div className="engine-server-name"><code>{server.id}</code>
              {!server.configured ? <span className="dsw-tag">{tr('未配置', 'Not configured')}</span>
                : server.managed && <span className="dsw-tag" title={tr('由 Pix 或插件市场管理。', 'Managed by Pix or the plugin market.')}>{tr('托管', 'Managed')}</span>}
            </div>
            {server.tools.length > 0 && <details><summary>{tr('内置工具清单', 'Bundled tool list')} ({server.tools.length})</summary><ul className="engine-tool-list">
              {server.tools.map(tool => <li key={tool}><code>{tool}</code></li>)}
            </ul></details>}
          </div>
          {server.configured && <input type="checkbox" aria-label={`${tr('启用 MCP 服务', 'Enable MCP server')}: ${server.id}`}
            disabled={busy || server.managed || !mcpEnabled} checked={server.enabled} onChange={() => toggleServer(server)} />}
        </div>)}
      </section>)}
    </>}
  </section>
}
