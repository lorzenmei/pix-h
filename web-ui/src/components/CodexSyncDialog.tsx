import { useEffect, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { apiGet, apiPost } from '../api/client'
import { tr } from '../i18n'

interface CodexDetect {
  detected: boolean
  codex_dir: string
  agents_md: boolean
  providers: string[]
  models_count: number
  default_model?: string
  default_provider?: string
  skills_count: number
  mcps: string[]
  projects_count: number
  projects: { path: string; name?: string }[]
  sessions_count: number
}

export function CodexSyncDialog({
  onSynced,
  onToast,
}: {
  onSynced: () => void
  onToast: (msg: string) => void
}) {
  const [info, setInfo] = useState<CodexDetect | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [resultMsg, setResultMsg] = useState('')
  const [opts, setOpts] = useState({
    sync_agents_md: true,
    sync_providers_models: true,
    sync_settings: true,
    sync_skills: true,
    sync_mcps: true,
    sync_projects: true,
    sync_sessions: true,
  })

  async function load() {
    setLoading(true)
    try {
      setInfo(await apiGet<CodexDetect>('/api/codex/detect'))
    } catch {
      onToast(tr('检测 Codex 目录失败。', 'Could not inspect Codex directory.'))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void load()
  }, [])

  async function runSync() {
    setBusy(true)
    setResultMsg('')
    try {
      const res = await apiPost<{ ok: boolean; result: Record<string, any> }>('/api/codex/sync', {
        ...opts,
        incremental_sessions: true,
        include_projectless: true,
      })
      const r = res.result || {}
      const parts = [
        r.providers_added !== undefined ? `${tr('接入点', 'Providers')}: +${r.providers_added}` : '',
        r.skills_synced !== undefined ? `${tr('技能', 'Skills')}: ${r.skills_synced}` : '',
        Array.isArray(r.mcps) ? `MCP: ${r.mcps.length}` : '',
        r.projects_added !== undefined ? `${tr('工程', 'Projects')}: +${r.projects_added}` : '',
        r.sessions_total !== undefined ? `${tr('对话', 'Sessions')}: ${r.sessions_total}` : '',
      ].filter(Boolean)
      const summary = parts.length ? parts.join(' · ') : tr('同步完成。', 'Sync completed.')
      setResultMsg(summary)
      onToast(summary)
      onSynced()
    } catch (err: any) {
      onToast(String(err?.message || tr('Codex 同步失败。', 'Codex sync failed.')))
    } finally {
      setBusy(false)
    }
  }

  if (loading) return <p className="dsw-muted">{tr('正在检测本机 Codex 配置', 'Scanning local Codex config')}</p>

  const checkRow = (key: keyof typeof opts, label: string, detail: string) => (
    <label className="dsw-surface-card" style={{ display: 'flex', alignItems: 'center', gap: 10, cursor: 'pointer' }}>
      <input
        type="checkbox"
        checked={opts[key]}
        disabled={busy}
        onChange={e => setOpts(prev => ({ ...prev, [key]: e.target.checked }))}
      />
      <div style={{ flex: 1 }}>
        <div style={{ fontWeight: 600 }}>{label}</div>
        <div className="dsw-muted" style={{ fontSize: 12 }}>{detail}</div>
      </div>
    </label>
  )

  return (
    <div className="dsw-plugin-stack">
      <div className="dsw-surface-card" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
        <div>
          <strong>{info?.detected ? tr('已检测到 Codex 数据', 'Codex data detected') : tr('未检测到 ~/.codex 目录', 'No ~/.codex directory found')}</strong>
          <div className="dsw-muted" style={{ fontSize: 12 }}>{info?.codex_dir}</div>
        </div>
        <button type="button" className="dsw-btn-secondary" disabled={busy} onClick={() => void load()}>
          <RefreshCw size={13} />{tr('重新检测', 'Rescan')}
        </button>
      </div>

      {info?.detected && (
        <>
          {checkRow('sync_agents_md', tr('全局指令 (AGENTS.md)', 'Global Instructions (AGENTS.md)'), info.agents_md ? tr('已存在', 'Present') : tr('未发现', 'Not found'))}
          {checkRow('sync_providers_models', tr('模型与接入点 (models.json)', 'Providers & Models'), `${info.providers.length} ${tr('个接入点', 'providers')} · ${info.models_count} ${tr('个模型', 'models')}`)}
          {checkRow('sync_settings', tr('默认模型与偏好', 'Default Model & Settings'), info.default_model ? `${info.default_provider || ''}/${info.default_model}` : tr('默认设置', 'Default settings'))}
          {checkRow('sync_skills', tr('技能目录 (Skills)', 'Skills'), `${info.skills_count} ${tr('个技能', 'skills')}`)}
          {checkRow('sync_mcps', tr('MCP 服务配置', 'MCP Servers'), `${info.mcps.length} ${tr('项', 'servers')}`)}
          {checkRow('sync_projects', tr('工程目录', 'Projects'), `${info.projects_count} ${tr('个工程', 'projects')}`)}
          {checkRow('sync_sessions', tr('历史对话 (增量同步)', 'Sessions (incremental)'), `${info.sessions_count} ${tr('个会话', 'sessions')}`)}
          <div className="dsw-row-gap" style={{ justifyContent: 'flex-end' }}>
            <button
              type="button"
              className="dsw-btn-primary"
              disabled={busy || !Object.values(opts).some(Boolean)}
              onClick={() => void runSync()}
            >
              {busy ? tr('正在同步', 'Syncing') : tr('开始选择性同步', 'Start Sync')}
            </button>
          </div>
        </>
      )}
      {resultMsg && <div className="dsw-surface-card" role="status">{resultMsg}</div>}
    </div>
  )
}
