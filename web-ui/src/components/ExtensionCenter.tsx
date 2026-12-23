import { useEffect, useState } from 'react'
import { apiDelete, apiGet, apiPost } from '../api/client'
import { tr, useLanguage } from '../i18n'
import '../styles/extension-center.css'

type Tab = 'mcp' | 'skills' | 'prompts'
type AdapterId = 'cad' | 'game-engines'
type AppId = 'cad_assistant' | 'freecad' | 'blender' | 'openscad' | 'unity' | 'ue_editor' | 'ue_cmd'
type AppState = 'saved' | 'detected' | 'invalid' | 'missing'
type Status = 'ready' | 'missing_python' | 'missing_adapter' | 'market_disabled' | 'conflict' | 'no_tools' | 'invalid_tools' | 'config_error'
type Adapter = { id: AdapterId; registered: boolean; enabled: boolean; status: Status; can_apply: boolean; apps: { id: AppId; state: AppState }[] }
type Item = { name: string; title: string; desc: string; installed: boolean; enabled?: boolean }
type Inventory = { skills: Item[]; prompts: Item[]; bundled_available: boolean; adapters: Adapter[]; gitlens_installed: boolean; packages_count: number }

const appLabels: Record<AppId, string> = {
  cad_assistant: 'CAD Assistant', freecad: 'FreeCAD (FreeCADCmd)', blender: 'Blender', openscad: 'OpenSCAD',
  unity: 'Unity', ue_editor: 'Unreal Engine 5', ue_cmd: 'UnrealEditor-Cmd',
}

function adapterTitle(id: AdapterId) {
  return id === 'cad' ? tr('3D 建模 (CAD MCP)', '3D Modeling (CAD MCP)') : tr('游戏引擎 (Unity / UE5)', 'Game Engines (Unity / UE5)')
}

function statusText(adapter: Adapter) {
  switch (adapter.status) {
    case 'ready': return adapter.can_apply
      ? tr('可保存检测结果并配置内置 MCP。', 'Detected apps can be saved to the bundled MCP configuration.')
      : tr('本地配置已是最新；未启动服务验证。', 'Local configuration is current. The server has not been started to verify it.')
    case 'missing_python': return tr('只读：需要在 Windows 安装并注册 Python.org 的 Python 3.10 或更新版本。', 'Read-only: install and register Python 3.10 or later from Python.org on Windows.')
    case 'missing_adapter': return tr('只读：此安装缺少内置适配器。', 'Read-only: the bundled adapter is missing from this build.')
    case 'market_disabled': return tr('只读：此内置插件已停用。请在插件市场启用后刷新。', 'Read-only: this built-in plugin is disabled. Enable it in the plugin market, then refresh.')
    case 'conflict': return tr('只读：同名 MCP 或脚本已存在，或由插件市场管理。请在本机检查现有配置。', 'Read-only: an MCP entry or script already exists, or it is managed by the plugin market. Review the existing configuration locally.')
    case 'no_tools': return tr('没有找到可用应用。安装到常见位置，或在本机设置适配器的应用路径，再点刷新。', 'No usable app was found. Install an app in a standard location or set its executable in the adapter’s local config, then refresh.')
    case 'invalid_tools': return tr('有已保存的应用路径不可用。请在本机修正或移除该路径，再点刷新。', 'A saved app path is unavailable. Correct or remove it in the local config, then refresh.')
    case 'config_error': return tr('无法读取配置；请在本机检查 mcp.json 和适配器配置。', 'Could not read the configuration. Check mcp.json and the adapter config locally.')
  }
}

export function ExtensionCenter({ initialTab = 'mcp' }: { initialTab?: Tab }) {
  useLanguage()
  const [tab, setTab] = useState<Tab>(initialTab)
  const [data, setData] = useState<Inventory | null>(null)
  const [loading, setLoading] = useState(true)
  const [reload, setReload] = useState(0)
  const [confirm, setConfirm] = useState<AdapterId | null>(null)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<'load_error' | 'apply_error' | 'saved' | null>(null)
  // ---- 技能导入 (本地目录 / github:owner/repo)；装到 ~/.agents/skills 后无需重启即生效
  const [skillRef, setSkillRef] = useState('')
  const [skillOverwrite, setSkillOverwrite] = useState(false)
  const [skillDeps, setSkillDeps] = useState(false)
  const [importing, setImporting] = useState(false)
  const [skillMsg, setSkillMsg] = useState('')
  const [skillErr, setSkillErr] = useState('')
  const [imported, setImported] = useState<{ name: string; source: string; kind: string; revision?: string; description?: string; exists: boolean }[]>([])

  const loadImported = () => {
    void apiGet<{ items: typeof imported }>('/api/skills/imported')
      .then(res => setImported(res.items || []))
      .catch(() => setImported([]))
  }

  async function importSkill() {
    const ref = skillRef.trim()
    if (!ref || importing) return
    setImporting(true); setSkillErr(''); setSkillMsg('')
    try {
      const res = await apiPost<{ ok: boolean; name: string; files: number; deps?: { ok?: boolean; reason?: string } }>(
        '/api/skills/import', { ref, overwrite: skillOverwrite, with_deps: skillDeps })
      setSkillMsg(tr(`✓ 已导入技能「${res.name}」（${res.files} 个文件），输入 /${res.name} 或新会话即可使用`)
        + (res.deps?.reason ? ` · 依赖未安装：${res.deps.reason}` : ''))
      setSkillRef('')
      loadImported()
      refresh(false)
    } catch (e) {
      setSkillErr(e instanceof Error ? e.message : String(e))
    } finally { setImporting(false) }
  }

  // 已安装技能的启用/停用（写入 settings.json 的 `-<path>` 条目）
  async function toggleSkill(name: string, enabled: boolean) {
    if (importing) return
    setImporting(true); setSkillErr(''); setSkillMsg('')
    try {
      await apiPost('/api/skills/toggle', { name, enabled })
      setSkillMsg(enabled
        ? tr(`✓ 已启用技能 ${name}（新会话生效）`)
        : tr(`已停用技能 ${name}（新会话生效）`))
      refresh(false)
    } catch (e) {
      setSkillErr(e instanceof Error ? e.message : String(e))
    } finally { setImporting(false) }
  }

  async function removeImported(name: string) {
    if (importing) return
    setImporting(true); setSkillErr(''); setSkillMsg('')
    try {
      await apiDelete(`/api/skills/imported/${encodeURIComponent(name)}`)
      setSkillMsg(tr(`已删除技能 ${name}`))
      loadImported(); refresh(false)
    } catch (e) {
      setSkillErr(e instanceof Error ? e.message : String(e))
    } finally { setImporting(false) }
  }

  useEffect(() => {
    let current = true
    apiGet<Inventory>('/api/extensions').then(info => {
      if (current) setData(info)
    }).catch(() => { if (current) setMessage('load_error') })
      .finally(() => { if (current) setLoading(false) })
    return () => { current = false }
  }, [reload])

  useEffect(() => { if (tab === 'skills') loadImported() }, [tab, reload])

  function refresh(clearMessage = true) {
    setConfirm(null)
    if (clearMessage) setMessage(null)
    setLoading(true)
    setData(null)
    setReload(n => n + 1)
  }

  async function apply(id: AdapterId) {
    setConfirm(null)
    setMessage(null)
    setBusy(true)
    try {
      const updated = await apiPost<Adapter>('/api/extensions/mcp/apply', { id, confirm: true })
      setData(info => info && ({ ...info, adapters: info.adapters.map(adapter => adapter.id === id ? updated : adapter) }))
      setMessage('saved')
    } catch {
      setMessage('apply_error')
      refresh(false)
    } finally { setBusy(false) }
  }

  const labels = { mcp: tr('扩展 · MCP', 'Extensions & MCP'), skills: tr('技能', 'Skills'), prompts: tr('提示模板', 'Prompts') }
  const stateLabels: Record<AppState, string> = {
    saved: tr('已配置', 'Configured'), detected: tr('已检测', 'Detected'),
    missing: tr('未找到', 'Not found'), invalid: tr('路径不可用', 'Unavailable path'),
  }
  return <section className="extension-center" aria-label={tr('扩展中心', 'Extensions & MCP Store')}>
    <div className="extension-center-toolbar">
      {(Object.keys(labels) as Tab[]).map(id => <button type="button" key={id} className="dsw-btn-secondary"
        disabled={busy} aria-pressed={tab === id} onClick={() => { setTab(id); setConfirm(null) }}>{labels[id]}</button>)}
      <button type="button" className="dsw-btn-secondary extension-center-refresh" onClick={() => refresh()} disabled={busy || loading}>{tr('刷新', 'Refresh')}</button>
    </div>
    {message === 'saved' && <p role="status">{tr('已保存。若已启用 MCP 工具，请开启新会话以加载。', 'Saved. If MCP tools are enabled, start a new session to load the configuration.')}</p>}
    {message === 'load_error' && <p role="alert">{tr('无法读取本地扩展，请刷新重试。', 'Could not read local extensions. Refresh to try again.')}</p>}
    {message === 'apply_error' && <p role="alert">{tr('无法应用本地配置。请检查下面的状态后重试。', 'Could not apply the local configuration. Review the status below before retrying.')}</p>}
    {loading && <p role="status" className="dsw-muted">{tr('正在读取本地配置', 'Reading local configuration')}</p>}
    {data && tab === 'mcp' && <>
      <p className="dsw-muted">{tr('仅显示本机配置；不会启动应用、测试连接或联网安装。', 'This view reads local configuration only. It does not launch apps, test connections, or install from the network.')}</p>
      {data.adapters.map(adapter => <section key={adapter.id} className="dsw-surface-card extension-center-card">
        <div className="extension-center-heading"><h3>{adapterTitle(adapter.id)}</h3>
          <span className="dsw-tag">{adapter.registered
            ? (adapter.enabled ? tr('已注册', 'Registered') : tr('已停用', 'Disabled')) : tr('未由此处配置', 'Not configured here')}</span>
        </div>
        <p className="dsw-muted">{statusText(adapter)}</p>
        {adapter.apps.length > 0 && <ul className="extension-center-apps">{adapter.apps.map(app => <li key={app.id}>
          {appLabels[app.id]} <span className="dsw-tag">{stateLabels[app.state]}</span>
        </li>)}</ul>}
        {(adapter.status === 'no_tools' || adapter.status === 'invalid_tools') && <p><code>{adapter.id === 'cad' ? '~/.pi/pix/mcp/cad_tools.json' : '~/.pi/pix/mcp/game_tools.json'}</code> · <code>tools</code></p>}
        {confirm === adapter.id ? <div className="extension-center-confirm">
          <p>{tr('应用后，Pi 可在新会话中通过内置 MCP 运行这些本机应用及其脚本。只对你信任的软件应用此配置。', 'After applying, Pi can use this bundled MCP adapter in new sessions to run these local apps and their scripts. Only apply for software you trust.')}</p>
          <button type="button" className="dsw-btn-primary" onClick={() => void apply(adapter.id)} disabled={busy}>{tr('确认应用', 'Confirm Apply')}</button>
          <button type="button" className="dsw-btn-secondary" onClick={() => setConfirm(null)}>{tr('取消', 'Cancel')}</button>
        </div> : adapter.can_apply && <div><button type="button" className="dsw-btn-secondary" onClick={() => setConfirm(adapter.id)} disabled={busy}>{tr('应用配置', 'Apply configuration')}</button></div>}
      </section>)}
      <section className="dsw-surface-card extension-center-card">
        <h3>{tr('已安装的 Pi 扩展包', 'Installed Pi packages')} ({data.packages_count})</h3>
        <div>GitLens (Pix Lens) · {data.gitlens_installed ? tr('已安装', 'Installed') : tr('未安装', 'Not installed')}</div>
        <p className="dsw-muted">{tr('仅显示安装状态；不显示包的下载地址或本地路径。', 'Only installation status is shown; package sources and local paths are hidden.')}</p>
      </section>
    </>}
    {data && tab !== 'mcp' && <>
      <p className="dsw-muted">{tr('本机库存与随 Pix 分发的目录（只读）。', 'Read-only inventory of installed items and the catalog shipped with Pix.')}</p>
      {tab === 'skills' && !data.bundled_available && <p>{tr('未找到本地技能目录；仅显示内置和已安装技能。', 'The local catalog was not found. Showing built-in and installed skills only.')}</p>}
      {tab === 'skills' && <section className="dsw-surface-card extension-center-card">
        <h3>{tr('导入技能（本地目录 / GitHub）', 'Import a skill (local folder / GitHub)')}</h3>
        <p className="dsw-muted">{tr('支持已下载的技能文件夹（含 SKILL.md）或 github:owner/repo。导入到 ~/.agents/skills 后立即可用，无需重启。', 'Import an existing skill folder (with SKILL.md) or github:owner/repo. Installed into ~/.agents/skills and usable immediately.')}</p>
        <input className="dsw-input" placeholder="C:\\path\\to\\skill  或  github:alchaincyf/huashu-design"
          value={skillRef} disabled={importing} onChange={e => setSkillRef(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter') void importSkill() }} />
        <div className="pix-market-controls" style={{ marginTop: 6 }}>
          <label className="dsw-muted" style={{ fontSize: 12, display: 'inline-flex', alignItems: 'center', gap: 4 }}>
            <input type="checkbox" checked={skillOverwrite} disabled={importing} onChange={e => setSkillOverwrite(e.target.checked)} />
            {tr('覆盖同名技能', 'Overwrite existing')}
          </label>
          <label className="dsw-muted" style={{ fontSize: 12, display: 'inline-flex', alignItems: 'center', gap: 4 }}>
            <input type="checkbox" checked={skillDeps} disabled={importing} onChange={e => setSkillDeps(e.target.checked)} />
            {tr('安装技能自带 npm 依赖', 'Install bundled npm deps')}
          </label>
          <button type="button" className="dsw-btn-primary" disabled={importing || !skillRef.trim()} onClick={() => void importSkill()}>
            {importing ? tr('导入中', 'Importing') : tr('导入技能', 'Import skill')}
          </button>
        </div>
        {skillMsg && <p role="status">{skillMsg}</p>}
        {skillErr && <p role="alert" className="pix-market-error">{skillErr}</p>}
        {imported.length > 0 && <ul className="extension-center-list" style={{ marginTop: 8 }}>
          {imported.map(it => <li key={it.name} className="dsw-row-between" style={{ alignItems: 'center', gap: 8 }}>
            <span>
              <strong>{it.name}</strong>
              <small className="dsw-muted">{it.kind === 'github' ? ` · GitHub ${it.revision || ''}` : ' · 本地目录'}{it.exists ? '' : tr(' · 目录已被删除')}</small>
            </span>
            <button type="button" className="dsw-btn-secondary" disabled={importing} onClick={() => void removeImported(it.name)}>{tr('删除', 'Delete')}</button>
          </li>)}
        </ul>}
      </section>}
      {data[tab].length === 0 && <p>{tr('暂无项目。', 'No items.')}</p>}
      <ul className="extension-center-list">{data[tab].map(item => <li key={item.name} className="dsw-surface-card extension-center-card">
        <div className="extension-center-heading"><h3>{item.title}</h3>
          {tab === 'skills' && item.installed && (
            <label className="dsw-row-gap" style={{ cursor: 'pointer', marginLeft: 'auto', fontSize: 12 }} title={tr('勾选启用，取消勾选停用（新会话生效）', 'Checked = enabled (applies to new sessions)')}>
              <input type="checkbox" checked={item.enabled !== false} disabled={importing}
                onChange={e => void toggleSkill(item.name, e.target.checked)} />
              <span style={{ color: item.enabled === false ? 'var(--dsw-alias-text-muted)' : 'var(--pix-status-ok)' }}>
                {item.enabled === false ? tr('已停用', 'Disabled') : tr('已启用', 'Enabled')}
              </span>
            </label>
          )}
          <span className="dsw-tag">{item.installed ? tr('已安装', 'Installed') : tr('目录条目', 'Catalog')}</span>
        </div>
        {item.desc && <p className="dsw-muted">{item.desc}</p>}
      </li>)}</ul>
    </>}
  </section>
}
