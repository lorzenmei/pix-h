import { useCallback, useEffect, useMemo, useState } from 'react'
import { CalendarClock, Pause, Play, Plus, RefreshCw, Trash2 } from 'lucide-react'
import { apiDelete, apiGet, apiPost, apiPut } from '../api/client'
import type { PickerModel } from './composerModelPickerData'
import { tr, useLanguage } from '../i18n'
import { PixDialog } from './PixDialog'
import './ScheduledTasksPage.css'

export interface ScheduledTask {
  id: string
  name: string
  prompt: string
  status: 'ACTIVE' | 'PAUSED' | 'COMPLETED'
  runs_in: 'dedicated_chat' | 'new_chat_each_run' | 'existing_chat'
  target_session_file: string
  project_path: string
  project_name?: string
  model: string
  reasoning_effort: string
  repeat_mode: string
  time_str: string
  weekdays: string[]
  month_day: number
  interval_minutes: number
  once_date: string
  rrule: string
  notification_policy: string
  next_run_at: number | null
  next_run_relative?: string
  schedule_summary?: string
  has_unread_run?: boolean
  runs: { id: string; started_at: number; finished_at: number | null; status: string; summary: string; session_file: string }[]
}

const WEEKDAYS = [['MO', '一'], ['TU', '二'], ['WE', '三'], ['TH', '四'], ['FR', '五'], ['SA', '六'], ['SU', '日']]
const REPEATS = [['daily', '每天'], ['weekdays', '工作日'], ['weekly', '每周'], ['monthly', '每月'], ['hourly', '每小时'], ['interval', '固定间隔'], ['once', '仅一次']]
const RUNS_IN = [['dedicated_chat', '专属对话'], ['existing_chat', '指定对话'], ['new_chat_each_run', '每次新建对话']]
const POLICIES = [['important_updates', '重要更新'], ['all_runs', '每次运行'], ['failed_runs_only', '仅失败时']]

function fmt(ts: number | null | undefined): string {
  if (!ts) return '—'
  const d = new Date(ts * 1000)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

interface FormState {
  name: string; prompt: string; repeat_mode: string; time_str: string; weekdays: string[]
  interval_minutes: number; runs_in: string; project_path: string; notification_policy: string; model: string
}
const EMPTY: FormState = { name: '', prompt: '', repeat_mode: 'daily', time_str: '09:00', weekdays: ['MO', 'TU', 'WE', 'TH', 'FR'],
  interval_minutes: 60, runs_in: 'dedicated_chat', project_path: '', notification_policy: 'important_updates', model: '' }

export function ScheduledTasksPage({ projects, models, onBack, onOpenSession, onToast }: {
  projects: { path: string; name: string }[]
  models: readonly PickerModel[]
  onBack: () => void
  onOpenSession: (project: string, file: string) => void
  onToast: (msg: string) => void
}) {
  useLanguage()
  const [tasks, setTasks] = useState<ScheduledTask[]>([])
  const [loading, setLoading] = useState(true)
  const [editing, setEditing] = useState<ScheduledTask | 'new' | null>(null)
  const [history, setHistory] = useState<Record<string, boolean>>({})
  const [busy, setBusy] = useState('')

  const load = useCallback(async () => {
    try {
      const r = await apiGet<{ tasks: ScheduledTask[] }>('/api/scheduled')
      setTasks(r.tasks || [])
    } catch { /* keep stale list */ }
    finally { setLoading(false) }
  }, [])

  useEffect(() => {
    void load()
    const t = window.setInterval(() => { if (document.visibilityState === 'visible') void load() }, 10_000)
    return () => window.clearInterval(t)
  }, [load])

  async function act(id: string, fn: () => Promise<unknown>, ok?: string) {
    setBusy(id)
    try { await fn(); if (ok) onToast(tr(ok)); await load() }
    catch (e) { onToast(`${tr('操作失败')}: ${e instanceof Error ? e.message : String(e)}`) }
    finally { setBusy('') }
  }

  async function toggleHistory(t: ScheduledTask) {
    if (history[t.id]) { setHistory(h => ({ ...h, [t.id]: false })); return }
    try {
      const r = await apiGet<{ runs: ScheduledTask['runs'] }>(`/api/scheduled/${encodeURIComponent(t.id)}/history`)
      setTasks(prev => prev.map(x => x.id === t.id ? { ...x, runs: r.runs || [] } : x))
      setHistory(h => ({ ...h, [t.id]: true }))
    } catch { /* ignore */ }
  }

  const activeCount = useMemo(() => tasks.filter(t => t.status === 'ACTIVE').length, [tasks])

  return <div className="sched-page">
    <header className="topbar">
      <button className="dsw-icon-btn" onClick={onBack} title={tr('返回对话', 'Back to chat')} aria-label={tr('返回对话', 'Back')}>←</button>
      <span className="topbar-title">{tr('定时任务', 'Scheduled tasks')}</span>
      <span className="dsw-muted">{tr('{n} 个启用', '{n} active').replace('{n}', String(activeCount))}</span>
      <div className="topbar-right">
        <button className="dsw-icon-btn" title={tr('刷新', 'Refresh')} onClick={() => void load()}><RefreshCw size={15}/></button>
        <button className="dsw-btn-primary" onClick={() => setEditing('new')}><Plus size={14}/><span>{tr('新建任务', 'New task')}</span></button>
      </div>
    </header>

    <div className="sched-list">
      {loading && <div className="sched-empty">{tr('正在加载', 'Loading')}</div>}
      {!loading && !tasks.length && <div className="sched-empty">
        {tr('暂无定时任务。点击「新建任务」创建每天/每周/固定间隔自动执行的工程任务。', 'No scheduled tasks yet. Create one to run a project task daily, weekly or on an interval.')}
      </div>}
      {tasks.map(t => <div key={t.id} className="sched-card" data-status={t.status}>
        <div className="sched-head">
          <CalendarClock size={15} style={{ color: 'var(--dsw-alias-accent)' }}/>
          <strong>{t.name}</strong>
          <span className="dsw-tag">{t.status === 'ACTIVE' ? tr('启用', 'Active') : t.status === 'PAUSED' ? tr('已暂停', 'Paused') : tr('已完成', 'Completed')}</span>
          {t.has_unread_run && <i className="unread-dot" aria-label={tr('有未读运行结果', 'Unread run result')} />}
          <span className="sched-head-actions">
            <button className="dsw-icon-btn" title={t.status === 'ACTIVE' ? tr('暂停', 'Pause') : tr('恢复', 'Resume')} disabled={busy === t.id}
              onClick={() => void act(t.id, () => apiPost(`/api/scheduled/${encodeURIComponent(t.id)}/toggle`, {}))}>
              {t.status === 'ACTIVE' ? <Pause size={14}/> : <Play size={14}/>}
            </button>
            <button className="dsw-icon-btn" title={tr('立即运行', 'Run now')} disabled={busy === t.id}
              onClick={() => void act(t.id, () => apiPost(`/api/scheduled/${encodeURIComponent(t.id)}/run`, {}), '已开始执行')}>▶</button>
            <button className="dsw-icon-btn" title={tr('编辑', 'Edit')} onClick={() => setEditing(t)}>✎</button>
            <button className="dsw-icon-btn" title={tr('删除', 'Delete')} disabled={busy === t.id}
              onClick={() => { if (confirm(tr('删除「{name}」？将停止后续运行。', 'Delete "{name}"? Future runs stop.').replace('{name}', t.name))) void act(t.id, () => apiDelete(`/api/scheduled/${encodeURIComponent(t.id)}`)) }}>
              <Trash2 size={14}/>
            </button>
          </span>
        </div>
        <div className="sched-meta">
          <span><b>{t.schedule_summary || t.repeat_mode}</b></span>
          <span>{tr('下次', 'Next')}: <b>{t.status === 'ACTIVE' ? (t.next_run_relative || fmt(t.next_run_at)) : '—'}</b></span>
          <span>{tr('运行位置', 'Runs in')}: {(() => { const [k, z] = RUNS_IN.find(r => r[0] === t.runs_in) || [t.runs_in, t.runs_in]; return tr(z, k) })()}</span>
          {t.project_path && <span>{tr('工程', 'Project')}: {t.project_name || t.project_path}</span>}
          {t.model && <span>{tr('模型', 'Model')}: {t.model}</span>}
          {t.notification_policy && <span>{tr('通知', 'Notify')}: {(() => { const [k, z] = POLICIES.find(p => p[0] === t.notification_policy) || [t.notification_policy, t.notification_policy]; return tr(z, k) })()}</span>}
        </div>
        <div className="sched-prompt">{t.prompt}</div>
        <button className="dsw-ghost-sm" onClick={() => void toggleHistory(t)}>{history[t.id] ? tr('收起历史', 'Hide history') : tr('历史记录', 'History')} ({t.runs?.length || 0})</button>
        {history[t.id] && <ul className="sched-history">
          {(t.runs || []).map(r => <li key={r.id}>
            <i className="sched-run-dot" data-status={r.status}/>
            <span>{fmt(r.started_at)}</span><span>{r.status === 'completed' ? tr('完成', 'completed') : r.status === 'failed' ? tr('失败', 'failed') : tr('运行中', 'running')}</span>
            {r.summary && <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{r.summary.slice(0, 80)}</span>}
            {r.session_file && <a href="#" onClick={e => { e.preventDefault(); onOpenSession(t.project_path, r.session_file) }}>{tr('打开对话', 'Open chat')}</a>}
          </li>)}
        </ul>}
      </div>)}
    </div>

    {editing && <TaskDialog
      initial={editing === 'new' ? null : editing}
      projects={projects}
      models={models}
      onClose={() => setEditing(null)}
      onToast={onToast}
      onSaved={async () => { setEditing(null); await load() }}
    />}
  </div>
}

function TaskDialog({ initial, projects, models, onClose, onToast, onSaved }: {
  initial: ScheduledTask | null; projects: { path: string; name: string }[]; models: readonly PickerModel[]
  onClose: () => void; onToast: (m: string) => void; onSaved: () => void
}) {
  useLanguage()
  const [original] = useState<FormState>(() => initial ? {
    name: initial.name, prompt: initial.prompt, repeat_mode: initial.repeat_mode, time_str: initial.time_str, weekdays: initial.weekdays || [],
    interval_minutes: initial.interval_minutes, runs_in: initial.runs_in, project_path: initial.project_path,
    notification_policy: initial.notification_policy, model: initial.model || '',
  } : EMPTY)
  const [f, setF] = useState(original)
  const modelOptions = useMemo(() => new Map<string, PickerModel>(
    models.filter(m => m.provider && m.id).map(m => [`${m.provider}/${m.id}`, m]),
  ), [models])
  const [saving, setSaving] = useState(false)
  const set = <K extends keyof FormState>(k: K, v: FormState[K]) => setF(p => ({ ...p, [k]: v }))

  async function submit(e: React.FormEvent) {
    e.preventDefault()
    if (!f.name.trim() || !f.prompt.trim()) return
    setSaving(true)
    try {
      const body = { ...f, weekdays: f.repeat_mode === 'weekdays' ? f.weekdays : undefined }
      if (initial) {
        // Send only edited fields; selecting a model must not rebuild an existing recurrence rule.
        const keys = Object.keys(body) as (keyof FormState)[]
        const changes = Object.fromEntries(keys.filter(k => body[k] !== undefined && body[k] !== original[k]).map(k => [k, body[k]]))
        if (Object.keys(changes).length) await apiPut(`/api/scheduled/${encodeURIComponent(initial.id)}`, changes)
      } else await apiPost('/api/scheduled', body)
      onToast(initial ? tr('已保存修改') : tr('任务已创建'))
      onSaved()
    } catch (err) { onToast(`${tr('保存失败')}: ${err instanceof Error ? err.message : String(err)}`) }
    finally { setSaving(false) }
  }

  return <PixDialog title={initial ? tr('编辑定时任务', 'Edit scheduled task') : tr('新建定时任务', 'New scheduled task')} onClose={onClose}>
    <form className="sched-form" onSubmit={e => void submit(e)}>
      <label>{tr('任务名称', 'Name')}
        <input className="dsw-input" value={f.name} maxLength={120} onChange={e => set('name', e.target.value)} autoFocus/></label>
      <label>{tr('任务指令 (发给 Agent 的完整提示)', 'Prompt sent to the agent')}
        <textarea className="dsw-textarea" rows={4} value={f.prompt} onChange={e => set('prompt', e.target.value)}/></label>
      <div className="sched-grid">
        <label>{tr('重复', 'Repeat')}
          <select className="dsw-input" value={f.repeat_mode} onChange={e => set('repeat_mode', e.target.value)}>
            {REPEATS.map(([k, z]) => <option key={k} value={k}>{tr(z, k)}</option>)}
          </select></label>
        {['daily', 'weekly', 'monthly', 'weekdays', 'once'].includes(f.repeat_mode) && <label>{tr('时间 (HH:MM)', 'Time (HH:MM)')}
          <input className="dsw-input" value={f.time_str} onChange={e => set('time_str', e.target.value)} placeholder="09:00"/></label>}
        {f.repeat_mode === 'interval' && <label>{tr('间隔 (分钟)', 'Interval (minutes)')}
          <input className="dsw-input" type="number" min={1} value={f.interval_minutes} onChange={e => set('interval_minutes', Number(e.target.value))}/></label>}
        {f.repeat_mode === 'monthly' && <label>{tr('每月几号', 'Day of month')}
          <input className="dsw-input" type="number" min={1} max={31} value={initial?.month_day || 1} onChange={() => {}}/></label>}
      </div>
      {f.repeat_mode === 'weekdays' && <div className="sched-weekdays">{WEEKDAYS.map(([k, z]) => <label key={k}>
        <input type="checkbox" checked={f.weekdays.includes(k)} onChange={e => set('weekdays', e.target.checked ? [...f.weekdays, k] : f.weekdays.filter(x => x !== k))}/>{tr(z, k)}</label>)}</div>}
      <div className="sched-grid">
        <label>{tr('运行位置', 'Runs in')}
          <select className="dsw-input" value={f.runs_in} onChange={e => set('runs_in', e.target.value)}>
            {RUNS_IN.map(([k, z]) => <option key={k} value={k}>{tr(z, k)}</option>)}
          </select></label>
        <label>{tr('所属工程', 'Project')}
          <select className="dsw-input" value={f.project_path} onChange={e => set('project_path', e.target.value)}>
            <option value="">{tr('通用对话 (无工程)', 'No project (general)')}</option>
            {projects.map(p => <option key={p.path} value={p.path}>{p.name}</option>)}
          </select></label>
      </div>
      <label>{tr('AI 模型', 'AI model')}
        <select className="dsw-input" name="model" value={f.model} onChange={e => set('model', e.target.value)}>
          <option value="">{initial ? tr('不指定（沿用运行会话的模型）', 'No override (use the run session’s model)') : tr('创建时自动选择', 'Choose automatically on creation')}</option>
          {original.model && !modelOptions.has(original.model) && <option value={original.model}>
            {tr('原有设置', 'Saved setting')}: {original.model}
          </option>}
          {[...modelOptions].map(([key, m]) => <option key={key} value={key}>{m.name || m.id} · {m.provider}</option>)}
        </select>
        <span className="dsw-muted">{tr('仅影响此任务的后续运行，不修改全局默认模型。', 'Applies to future runs of this task only. Does not change the global default.')}</span>
      </label>
      <label>{tr('通知策略', 'Notifications')}
        <select className="dsw-input" value={f.notification_policy} onChange={e => set('notification_policy', e.target.value)}>
          {POLICIES.map(([k, z]) => <option key={k} value={k}>{tr(z, k)}</option>)}
        </select></label>
      <div className="dsw-row-gap" style={{ justifyContent: 'flex-end' }}>
        <button type="button" className="dsw-btn-secondary" onClick={onClose}>{tr('取消', 'Cancel')}</button>
        <button type="submit" className="dsw-btn-primary" disabled={saving || !f.name.trim() || !f.prompt.trim()}>{saving ? tr('保存中', 'Saving') : tr('保存', 'Save')}</button>
      </div>
    </form>
  </PixDialog>
}
