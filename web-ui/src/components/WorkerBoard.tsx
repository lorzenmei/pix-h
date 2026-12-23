import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import {
  AlertTriangle, ArrowLeft, Bot, ChevronDown, ChevronRight, ListChecks, Pause, Play,
  Radio, RefreshCw, Search, Send, Settings, Workflow,
} from 'lucide-react'
import type { ModelItem, ProjectInfo } from '../api/client'
import { tr } from '../i18n'
import { PixDialog } from './PixDialog'
import { BlueprintCanvas } from './BlueprintCanvas'
import { BlueprintLibrary } from './BlueprintLibrary'
import { BlueprintTemplates } from './BlueprintTemplates'
import { ParallelLimit } from './BlueprintLimits'
import type { Draft } from './blueprintDrafts'
import { blueprintBatches } from './blueprintLayout'
import { useTaskDrafts } from './useTaskDrafts'
import { BlueprintDraftEditor } from './BlueprintDraftEditor'
import { AttentionCard, BatchCard, CompletedRow } from './SuperAgentCards'
import { BatchReportDialog, WorkerDetailsDialog, type CardActions, type WorkerAction } from './WorkerBoardCards'
import { boardRequest, boardUrl, useBoardData, targetProject, type BoardHealthProblem, type BoardSnapshot, type BatchRow, type WorkerRow } from './workerBoardData'
import '../styles/worker-board.css'
import '../styles/superagent-board.css'

type Filter = 'needs' | 'active' | 'done' | 'all'
type Dialog = { kind: 'worker' | 'batch'; id: string } | null
interface RoleModel { provider: string; id: string; fallback?: { provider: string; id: string }[] }
interface SettingsData {
  ok: boolean
  paused: boolean
  capacity: [number, number]
  roleModels: Record<string, RoleModel>
  prompts: Record<string, { text: string; history: { text: string; at: number }[] }>
  availableModels: ModelItem[]
}

const linkWarning = () => tr('任务已提交，但未能更新草案或对话关联，请勿重复执行。',
  'Task launched, but draft or chat link update failed. Do not launch again.')
const FINISHED = new Set(['completed', 'unverified', 'partial', 'blocked', 'aborted', 'save_failed'])
const modelKey = (m: { provider?: string; id?: string }) => `${m.provider || ''}::${m.id || ''}`
const parseModel = (raw: string): { provider: string; id: string } | null => {
  const [provider, id] = raw.split('::')
  return provider && id ? { provider, id } : null
}

function batchNeedsHuman(batch: BatchRow): number {
  return Number(batch.counts.needsHuman || 0)
}

function batchIsFinished(batch: BatchRow): boolean {
  return FINISHED.has(batch.status) && batchNeedsHuman(batch) === 0
}

function batchDuration(batch: BatchRow): string {
  if (!(batch.createdAt > 0 && batch.finishedAt >= batch.createdAt)) return ''
  const seconds = Math.max(0, Math.round(batch.finishedAt - batch.createdAt))
  return seconds < 60 ? `${seconds}s` : seconds < 3600 ? `${Math.round(seconds / 60)}m` : `${(seconds / 3600).toFixed(1)}h`
}

function HealthSection({problems, onClear}: {problems: BoardHealthProblem[]; onClear: () => void}) {
  if (!problems.length) return null
  return <section className="sa2-health" aria-label={tr('系统问题', 'System problems')}>
    <div className="sa2-section-head">
      <AlertTriangle size={14}/><strong>{tr('系统问题', 'System problems')}</strong>
      <span className="sa2-count">{problems.length}</span>
      <span className="sa2-grow"/>
      <button type="button" className="sa2-link" onClick={onClear}>{tr('清除记录', 'Clear')}</button>
    </div>
    {problems.map(problem => <div className="sa2-health-row" key={problem.kind}>
      <span className="sa2-health-kind">{tr(problem.label, problem.labelEn || problem.label)}</span>
      <span className="sa2-health-count">{problem.failures}×</span>
      <span className="sa2-health-error" title={problem.lastError}>{problem.lastError || tr('连续失败', 'Repeated failures')}</span>
    </div>)}
  </section>
}

export function WorkerBoard({projects, active, back, mode = 'board', blueprintEnabled = false, initialBatch, sessionFile, onSession}: {
  projects: ProjectInfo[]; active: string; back: () => void; mode?: 'board' | 'blueprint';
  blueprintEnabled?: boolean; initialBatch?: string; sessionFile?: string; onSession?: (project: string, file: string) => void;
}) {
  const [tab, setTab] = useState<'board' | 'blueprint' | 'drafts' | 'templates'>(mode)
  const blueprint = blueprintEnabled && tab !== 'board'
  const [filter, setFilter] = useState<Filter>('all')
  const [query, setQuery] = useState('')
  const [goal, setGoal] = useState('')
  const [limit, setLimit] = useState<number>()
  const [chosen, choose] = useState('')
  const [revision, refresh] = useState(0)
  const [pending, setPending] = useState<string[]>([])
  const [actionError, setActionError] = useState('')
  const [dialog, setDialog] = useState<Dialog>(null)
  const [expanded, setExpanded] = useState<Record<string, boolean>>({})
  const [routerOpen, setRouterOpen] = useState(false)
  const [selected, setSelected] = useState<Record<string, string>>(() => initialBatch ? { [active]: initialBatch } : {})
  const [dispatchError, setDispatchError] = useState('')
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [settingsData, setSettingsData] = useState<SettingsData | null>(null)
  const [roleDraft, setRoleDraft] = useState<Record<string, string>>({})
  const [promptDraft, setPromptDraft] = useState<Record<string, string>>({})
  const [settingsBusy, setSettingsBusy] = useState(false)
  const [eventsOpen, setEventsOpen] = useState(false)
  const actionsInFlight = useRef(new Set<string>())
  const {data: board, error: boardError} = useBoardData<BoardSnapshot>(boardUrl, revision, 2000)

  const workspaces = projects.filter(project => project.kind === 'project')
  const project = targetProject(workspaces.map(project => project.path), chosen, active)
  const currentWorkspace = workspaces.find(item => item.path === project)
  const workers = board?.workers ?? []
  const batches = board?.batches ?? []
  const events = board?.events ?? []
  const health = board?.health ?? []
  const latestEvent = events.length > 0 ? events[events.length - 1] : null
  const paused = Boolean(board?.paused)
  const drafts = useTaskDrafts(blueprintEnabled, currentWorkspace, active === project ? sessionFile || '' : '', setActionError)
  const returnTo = onSession ? (file: string) => onSession(project, file) : undefined
  function showBatch(path: string, id: string) {
    choose(path); setSelected(prev => ({ ...prev, [path]: id })); setTab('blueprint')
  }
  function openBlueprint(batch: BatchRow) {
    if (!blueprintEnabled) return
    const owner = workspaces.find(p => blueprintBatches([batch], p).length)
    if (owner) return () => showBatch(owner.path, batch.batchId)
  }
  function newTask() { setDispatchError(''); setRouterOpen(true) }
  function reviewGoal() {
    drafts.create(goal.trim(), limit); setLimit(undefined); setGoal(''); setRouterOpen(false)
  }

  const workersByBatch = useMemo(() => {
    const map = new Map<string, WorkerRow[]>()
    for (const worker of workers) {
      if (!map.has(worker.batchId)) map.set(worker.batchId, [])
      map.get(worker.batchId)!.push(worker)
    }
    return map
  }, [workers])

  const attention = useMemo(() => {
    const rows = (board?.attention?.length ? board.attention : workers.filter(w => w.needsHuman))
      .filter(w => !query.trim() || `${w.name} ${w.task} ${w.attentionQuestion || ''}`.toLowerCase().includes(query.trim().toLowerCase()))
    const order: Record<string, number> = { answer: 0, review: 1, failed: 2, delivery: 3, merge: 4 }
    return [...rows].sort((a, b) => (order[a.humanReason || ''] ?? 9) - (order[b.humanReason || ''] ?? 9))
  }, [board?.attention, workers, query])

  const visibleBatches = useMemo(() => {
    const q = query.trim().toLowerCase()
    const rows = batches.filter(batch => {
      const matches = !q || `${batch.userGoal} ${batch.cwd}`.toLowerCase().includes(q)
        || (workersByBatch.get(batch.batchId) || []).some(w => `${w.name} ${w.task}`.toLowerCase().includes(q))
      if (!matches) return false
      if (filter === 'done') return batchIsFinished(batch)
      if (filter === 'needs') return batchNeedsHuman(batch) > 0
      if (filter === 'active') return !batchIsFinished(batch)
      return !batchIsFinished(batch)
    })
    return rows.sort((a, b) => (batchNeedsHuman(b) - batchNeedsHuman(a)) || (b.createdAt - a.createdAt))
  }, [batches, workersByBatch, query, filter])

  const completed = useMemo(() => batches.filter(batch => batchIsFinished(batch) &&
    (!query.trim() || `${batch.userGoal}`.toLowerCase().includes(query.trim().toLowerCase())))
    .sort((a, b) => b.finishedAt - a.finishedAt), [batches, query])

  const summary = board?.summary ?? {
    needsHuman: workers.filter(w => w.needsHuman).length,
    running: workers.filter(w => w.status === 'running').length,
    queued: workers.filter(w => w.status === 'queued').length,
    blocked: workers.filter(w => w.status === 'failed').length,
    done: workers.filter(w => w.status === 'done').length,
    total: workers.length,
    capacityUsed: board?.capacity?.[0] || 0,
    capacityLimit: board?.capacity?.[1] || 0,
    paused,
  }

  const focusedWorker = dialog?.kind === 'worker' ? workers.find(worker => worker.workerId === dialog.id) : undefined
  const focusedBatch = dialog?.kind === 'batch' ? batches.find(batch => batch.batchId === dialog.id) : undefined

  async function act(key: string, body: object = {}) {
    if (actionsInFlight.current.has(key)) return false
    actionsInFlight.current.add(key)
    setPending([...actionsInFlight.current]); setActionError('')
    try {
      await boardRequest(`${boardUrl}/${key}`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)})
      return true
    } catch (error) {
      setActionError(error instanceof Error ? error.message : String(error))
      return false
    } finally {
      actionsInFlight.current.delete(key)
      setPending([...actionsInFlight.current]); refresh(n => n + 1)
    }
  }

  async function retryNode(id: string) {
    const key = `${encodeURIComponent(id)}/retry`
    const row = workers.find(w => w.workerId === id)
    if (!row || row.retryBatchId || actionsInFlight.current.has(key)) return
    if (!window.confirm(tr('只重试此节点？会启动独立批次并使用模型额度。原批次与其他节点不会重跑；前置任务不会自动补做，请先确认所需产物已就绪。',
      'Start a separate model run for this node only? The original batch, prerequisites and other nodes will not rerun. Check that inputs are ready.'))) return
    actionsInFlight.current.add(key); setPending([...actionsInFlight.current]); setActionError('')
    try {
      const result = await boardRequest<{ batchId: string; linkWarning?: boolean }>(`${boardUrl}/${key}`, {method: 'POST'})
      const parent = batches.find(batch => batch.batchId === row.batchId)
      const owner = parent && workspaces.find(p => blueprintBatches([parent], p).length)
      setDialog(null)
      if (owner && blueprintEnabled) { showBatch(owner.path, result.batchId); drafts.reload() }
      else { setTab('board'); setFilter('all'); setQuery('') }
      if (result.linkWarning) setActionError(linkWarning())
    } catch (e) { setActionError(e instanceof Error ? e.message : String(e)); setDialog(null) }
    finally { actionsInFlight.current.delete(key); setPending([...actionsInFlight.current]); refresh(n => n + 1) }
  }

  const actions: CardActions = {
    busy: id => pending.some(key => key.startsWith(`${encodeURIComponent(id)}/`)),
    open: id => setDialog({kind: 'worker', id}),
    openRetry: row => {
      const batch = batches.find(b => b.batchId === row.retryBatchId)
      const open = batch && openBlueprint(batch)
      setDialog(null)
      if (open) open()
      else if (batch) { setTab('board'); setQuery(batch.userGoal); setFilter('all') }
      else setActionError(tr('返工批次已清理或不可用', 'Retry batch unavailable or cleared'))
    },
    act: (id: string, action: WorkerAction) => {
      if (action === 'retry') void retryNode(id)
      else void act(`${encodeURIComponent(id)}/${action}`)
    },
    followup: (id, message) => act(`${encodeURIComponent(id)}/followup`, {message}),
  }

  function batchBusy(batchId: string): boolean {
    return pending.some(key => key.includes(encodeURIComponent(batchId)))
  }

  async function togglePause() {
    await boardRequest(`${boardUrl}/pause`, {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({paused: !paused}),
    }).catch(error => setActionError(error instanceof Error ? error.message : String(error)))
    refresh(n => n + 1)
  }

  async function loadSettings() {
    setSettingsOpen(true)
    try {
      const data = await boardRequest<SettingsData>(`${boardUrl}/settings`)
      setSettingsData(data)
      const roles: Record<string, string> = {}
      for (const role of ['router', 'worker', 'manager']) {
        const value = data.roleModels?.[role]
        roles[role] = value ? modelKey(value) : ''
      }
      setRoleDraft(roles)
      const prompts: Record<string, string> = {}
      for (const role of ['router', 'worker', 'manager', 'summary']) prompts[role] = data.prompts?.[role]?.text || ''
      setPromptDraft(prompts)
    } catch (error) {
      setActionError(error instanceof Error ? error.message : String(error))
    }
  }

  async function saveSettings() {
    setSettingsBusy(true); setActionError('')
    try {
      const roleModels: Record<string, { provider: string; id: string }> = {}
      for (const [role, value] of Object.entries(roleDraft)) {
        const model = parseModel(value)
        if (model) roleModels[role] = model
      }
      const data = await boardRequest<SettingsData>(`${boardUrl}/settings`, {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({roleModels, prompts: promptDraft}),
      })
      setSettingsData(data)
      refresh(n => n + 1)
    } catch (error) {
      setActionError(error instanceof Error ? error.message : String(error))
    } finally {
      setSettingsBusy(false)
    }
  }

  async function dispatchGoal(e: FormEvent) {
    e.preventDefault()
    if (!project || !goal.trim() || !board?.enabled || paused || actionsInFlight.current.has('dispatch')) return
    actionsInFlight.current.add('dispatch'); setPending([...actionsInFlight.current]); setDispatchError('')
    try {
      const receipt = await boardRequest<{ batchId?: string; linkWarning?: boolean;
        review?: Pick<Draft, 'workspace' | 'tasks' | 'conflicts'> }>(`${boardUrl}/dispatch`, {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({project, goal: goal.trim(),
          maxParallel: limit, reviewConflicts: blueprintEnabled || undefined,
          sessionFile: blueprintEnabled && active === project ? sessionFile : undefined }),
      })
      setLimit(undefined)
      if (receipt.review) {
        drafts.create(goal.trim(), limit, receipt.review); setGoal(''); setRouterOpen(false)
        return
      }
      setGoal(''); setRouterOpen(false); setTab('board'); setFilter('all'); setQuery('')
      if (receipt.linkWarning) setActionError(linkWarning())
      drafts.reload()
    } catch (error) { setDispatchError(error instanceof Error ? error.message : String(error)) }
    finally {
      actionsInFlight.current.delete('dispatch'); setPending([...actionsInFlight.current]); refresh(n => n + 1)
    }
  }

  function toggleBatch(id: string, fallback = true) {
    setExpanded(prev => Object.hasOwn(prev, id) ? {...prev, [id]: !prev[id]} : {...prev, [id]: !fallback})
  }

  function isOpen(batch: BatchRow): boolean {
    return Object.hasOwn(expanded, batch.batchId) ? expanded[batch.batchId] : batchNeedsHuman(batch) > 0 || !batchIsFinished(batch)
  }

  useEffect(() => { if (query.trim()) setFilter('all') }, [query])

  const dispatching = pending.includes('dispatch')
  const canDispatch = !!board?.enabled && !paused && !!currentWorkspace && !dispatching
  const statusLine = paused ? tr('已暂停处理', 'Processing paused') : board?.planning
    ? tr('Router 正在制定计划', 'Router is planning') : board?.enabled === false
      ? tr('SuperAgent 尚未启用', 'SuperAgent is disabled') : tr('运行中 {n}/{m} · 排队 {q}', 'Running {n}/{m} · Queued {q}')
        .replace('{n}', String(summary.running)).replace('{m}', String(summary.capacityLimit)).replace('{q}', String(summary.queued))

  return <div className="center-pane sa2-root">
    <header className="sa2-head">
      <button type="button" className="dsw-icon-btn" aria-label={tr('返回', 'Back')} onClick={back}><ArrowLeft size={17}/></button>
      <ListChecks size={18} className="sa2-accent" aria-hidden="true"/>
      <h1>{tr('任务中心', 'Task center')}</h1>
      <span className={`sa2-run-state${paused ? ' is-paused' : ''}`}><i aria-hidden="true"/>{statusLine}</span>
      <span className="sa2-grow"/>
      <button type="button" className="dsw-btn-secondary sa2-btn-sm" onClick={() => void togglePause()} disabled={!board?.enabled}>
        {paused ? <Play size={13}/> : <Pause size={13}/>}{paused ? tr('恢复处理', 'Resume') : tr('暂停处理', 'Pause')}
      </button>
      <button type="button" className="dsw-btn-secondary sa2-btn-sm" onClick={() => void loadSettings()}><Settings size={13}/>{tr('设置', 'Settings')}</button>
      <button type="button" className="dsw-btn-primary sa2-btn-sm" onClick={newTask} disabled={!currentWorkspace || drafts.busy || (!blueprintEnabled && !canDispatch)}>
        <Send size={13}/>{tr('新建任务', 'New task')}
      </button>
    </header>
    {blueprintEnabled && <nav className="pix-task-views" aria-label={tr('任务视图', 'Task views')}>
      <div className="sa2-tabs">
        {(['board', 'blueprint', 'drafts', 'templates'] as const).map(key => <button type="button" key={key} aria-pressed={tab === key}
          className={tab === key ? 'is-active' : ''} disabled={drafts.busy} onClick={() => { setTab(key); setActionError(''); drafts.reload() }}>
          {key === 'board' ? tr('任务看板', 'Board') : key === 'blueprint' ? tr('执行蓝图', 'Blueprint') : key === 'templates' ? tr('模板', 'Templates') : tr('草案', 'Drafts')}
        </button>)}
      </div>
    </nav>}

    {!blueprint && <>
    <section className="sa2-stats" aria-label={tr('概览', 'Overview')}>
      <button type="button" className={`sa2-stat${filter === 'needs' ? ' is-active' : ''}${summary.needsHuman ? ' has-value' : ''}`} onClick={() => setFilter('needs')}>
        <strong>{summary.needsHuman}</strong><span>{tr('需要你处理', 'Needs you')}</span>
      </button>
      <button type="button" className={`sa2-stat${filter === 'active' ? ' is-active' : ''}`} onClick={() => setFilter('active')}>
        <strong>{summary.running}<small>/{summary.capacityLimit || '—'}</small></strong><span>{tr('运行中', 'Running')}</span>
      </button>
      <button type="button" className={`sa2-stat${filter === 'done' ? ' is-active' : ''}`} onClick={() => setFilter('done')}>
        <strong>{summary.done}</strong><span>{tr('已完成', 'Done')}</span>
      </button>
      <div className="sa2-stat is-passive"><strong>{summary.queued}</strong><span>{tr('排队', 'Queued')}</span></div>
    </section>

    <div className="sa2-toolbar">
      <div className="sa2-tabs" role="tablist" aria-label={tr('筛选', 'Filters')}>
        {(['needs', 'active', 'done', 'all'] as Filter[]).map(value => <button key={value} type="button" role="tab"
          aria-selected={filter === value} className={filter === value ? 'is-active' : ''} onClick={() => setFilter(value)}>
          {value === 'needs' ? tr('需要你', 'Needs you') : value === 'active' ? tr('进行中', 'Active')
            : value === 'done' ? tr('已完成', 'Done') : tr('全部', 'All')}
          {value === 'needs' && summary.needsHuman > 0 ? ` ${summary.needsHuman}` : ''}
        </button>)}
      </div>
      <label className="sa2-search">
        <Search size={13} aria-hidden="true"/>
        <input value={query} onChange={e => setQuery(e.target.value)} placeholder={tr('搜索任务 / Worker', 'Search tasks / workers')} aria-label={tr('搜索', 'Search')}/>
      </label>
      <button type="button" className="dsw-icon-btn" title={tr('刷新', 'Refresh')} onClick={() => refresh(n => n + 1)}><RefreshCw size={14}/></button>
    </div>

    </>}

    {(actionError || boardError) && <div className="sa2-alert" role="alert">{actionError || boardError}</div>}
    {!blueprint && health.length > 0 && <HealthSection problems={health} onClear={() => { void boardRequest(`${boardUrl}/health/clear`, {method: 'POST'}); refresh(n => n + 1) }}/>}

    {blueprint && drafts.library?.error && <p className="sa2-alert" role="alert">{drafts.library.error}</p>}
    {blueprint && tab === 'templates' ? <BlueprintTemplates key={project} project={project} projects={workspaces} choose={choose}
      review={plan => drafts.create(plan.goal, plan.maxParallel, plan)}/>
      : blueprint && tab === 'drafts' ? <BlueprintLibrary key={`${project}:${!!drafts.editor}`} showBatch={id => showBatch(project, id)} projects={workspaces} project={project} choose={choose}
      rows={drafts.library?.error ? [] : drafts.library?.data?.drafts} busy={drafts.busy} refresh={drafts.reload}
      resume={drafts.resume} remove={drafts.remove} create={() => drafts.create()} returnTo={returnTo}/>
      : blueprint ? <>
      {!board && !boardError && <p className="sa2-alert" role="status">{tr('正在读取任务…', 'Loading tasks…')}</p>}
      <BlueprintCanvas key={project} projects={workspaces} project={project} batches={batches} workersByBatch={workersByBatch}
        loaded={Boolean(board)} refresh={() => { refresh(n => n + 1); drafts.reload() }} onProject={next => { setDialog(null); choose(next) }}
        onWorker={actions.open} onReport={id => setDialog({kind: 'batch', id})} selected={selected[project]}
        onSelect={id => showBatch(project, id)} onCopy={drafts.copy} extract={id => drafts.extract(id, () => setTab('templates'))} busy={drafts.busy} links={drafts.library?.data?.links} returnTo={returnTo}/>
    </> : <div className="sa2-content">
      {!board && !boardError && <p className="sa2-muted" role="status">{tr('正在读取看板…', 'Loading board…')}</p>}

      {(filter === 'needs' || filter === 'all') && attention.length > 0 && <section className="sa2-section" aria-label={tr('需要你处理', 'Needs you')}>
        <div className="sa2-section-head"><span className="sa2-dot sa2-tone-warn"/><strong>{tr('需要你处理', 'Needs you')}</strong><span className="sa2-count">{attention.length}</span></div>
        <div className="sa2-attention-list">
          {attention.map(worker => <AttentionCard key={worker.workerId} worker={worker}
            batch={batches.find(batch => batch.batchId === worker.batchId)} actions={actions}
            onOpenBatch={id => setDialog({kind: 'batch', id})}/>)}
        </div>
      </section>}

      {filter === 'active' && summary.needsHuman > 0 && <button type="button" className="sa2-needs-banner" onClick={() => setFilter('needs')}>
        <span className="sa2-dot sa2-tone-warn"/>{tr('有 {n} 个任务需要你处理', '{n} tasks need you').replace('{n}', String(summary.needsHuman))}<span>→</span>
      </button>}

      {(filter === 'active' || filter === 'all') && visibleBatches.length > 0 && <section className="sa2-section" aria-label={tr('批次', 'Batches')}>
        {filter === 'all' && <div className="sa2-section-head"><strong>{tr('进行中', 'Active')}</strong><span className="sa2-count">{visibleBatches.filter(b => !batchIsFinished(b)).length}</span></div>}
        <div className="sa2-batch-list">
          {visibleBatches.map(batch => <BatchCard key={batch.batchId} batch={batch}
            workers={workersByBatch.get(batch.batchId) || []} actions={actions}
            expanded={isOpen(batch)} onToggle={() => toggleBatch(batch.batchId, isOpen(batch))}
            onReport={() => setDialog({kind: 'batch', id: batch.batchId})}
            onBlueprint={openBlueprint(batch)} retrying={batchBusy(batch.batchId)}
            onRetrySummary={() => { void act(`batches/${encodeURIComponent(batch.batchId)}/retry-report`) }}/>)}
        </div>
      </section>}

      {(filter === 'done' || filter === 'all') && completed.length > 0 && <section className="sa2-section" aria-label={tr('已完成', 'Completed')}>
        <div className="sa2-section-head"><strong>{tr('已完成', 'Completed')}</strong><span className="sa2-count">{completed.length}</span></div>
        <div className="sa2-completed-list">
          {completed.slice(0, filter === 'done' ? 50 : 8).map(batch => <CompletedRow key={batch.batchId} batch={batch} onBlueprint={openBlueprint(batch)} onReport={() => setDialog({kind: 'batch', id: batch.batchId})}/>)}
        </div>
      </section>}

      {board && !workers.length && !batches.length && <div className="sa2-empty">
        <Bot size={26} aria-hidden="true"/>
        <strong>{tr('还没有任务', 'No tasks yet')}</strong>
        <p>{tr('选择一个工程并描述目标，Router 会制定计划并派发 Worker。', 'Pick a project and describe the goal; the Router plans and dispatches workers.')}</p>
        <button type="button" className="dsw-btn-primary sa2-btn-sm" onClick={newTask} disabled={!currentWorkspace || (!blueprintEnabled && !canDispatch)}><Send size={13}/>{tr('新建任务', 'New task')}</button>
      </div>}
      {board && (workers.length > 0 || batches.length > 0) && filter === 'needs' && !attention.length && <p className="sa2-empty-soft">{tr('✓ 没有需要你处理的任务', '✓ Nothing needs you')}</p>}
      {board && (workers.length > 0 || batches.length > 0) && filter === 'active' && !visibleBatches.length && <p className="sa2-empty-soft">{tr('当前没有进行中的任务', 'No active tasks')}</p>}
      {board && (workers.length > 0 || batches.length > 0) && filter === 'done' && !completed.length && <p className="sa2-empty-soft">{tr('还没有已完成的任务', 'No completed tasks yet')}</p>}
    </div>}

    {!blueprint && <footer className="sa2-events">
      <button type="button" className="sa2-events-toggle" aria-expanded={eventsOpen} onClick={() => setEventsOpen(v => !v)}>
        {eventsOpen ? <ChevronDown size={13}/> : <ChevronRight size={13}/>}<Radio size={12}/>{tr('事件', 'Events')}
        {events.length > 0 && <span className="sa2-count">{events.length}</span>}
        {!eventsOpen && <span className="sa2-events-latest">{latestEvent ? latestEvent.text : tr('暂无事件', 'No events')}</span>}
      </button>
      {eventsOpen && <ol className="sa2-events-list">{events.length ? [...events].reverse().map((event, i) =>
        <li key={`${event.ts}-${i}`}>{new Date(event.ts * 1000).toLocaleTimeString()} · {event.text}</li>)
        : <li className="sa2-muted">{tr('暂无事件', 'No events')}</li>}</ol>}
    </footer>}

    {blueprintEnabled && drafts.editor && <BlueprintDraftEditor key={drafts.editor.draft.id}
      project={drafts.editor.project} initial={drafts.editor.draft} canLaunch={!!board?.enabled && !paused}
      close={() => { drafts.close(); setTab('drafts') }} onLaunch={(id, warning) => {
        if (warning) setActionError(linkWarning())
        showBatch(drafts.editor!.project.path, id); drafts.close(); refresh(n => n + 1)
      }}/>}
    {routerOpen && <PixDialog title={tr('新建任务', 'New task')} onClose={() => { if (!dispatching) setRouterOpen(false) }}>
      <form className="sa2-form" onSubmit={dispatchGoal}>
        <label>{tr('目标工程', 'Target project')}
          <select className="dsw-input" disabled={dispatching} value={project} onChange={e => choose(e.target.value)}>
            {!workspaces.length && <option value="">{tr('未登记工程', 'No registered projects')}</option>}
            {workspaces.map(workspace => <option key={workspace.path} value={workspace.path}>{workspace.name}</option>)}
          </select>
        </label>
        <label>{tr('工程目标', 'Project goal')}
          <textarea className="dsw-textarea" rows={5} maxLength={10000} value={goal} disabled={dispatching} onChange={e => setGoal(e.target.value)}
            placeholder={tr('描述要在该工程完成的任务', 'Describe what you want done in this project')} autoFocus/>
        </label>
        <ParallelLimit value={limit} disabled={dispatching} change={setLimit}/>
        <small className="sa2-muted">{!workspaces.length ? tr('请先添加本地工程。', 'Add a local project first.')
          : paused ? tr('已暂停处理。恢复后才能执行。', 'Resume processing to execute.')
          : board?.enabled === false ? tr('执行任务需要启用 SuperAgent。', 'Enable SuperAgent to execute tasks.')
          : blueprintEnabled ? tr('审核模式先打开草案。直接派工立即调用模型；检测到并行写入重叠时改为审核，否则启动任务。',
            'Review opens a draft. Direct dispatch calls the model and starts work unless overlapping writes require review.')
          : tr('派工需要已配置的文本模型。', 'Dispatch requires a configured text model.')}</small>
        {dispatchError && <p className="sa2-alert" role="alert">{dispatchError}</p>}
        <div className="sa2-dialog-actions">
          <button type="button" className="dsw-btn-secondary" disabled={dispatching} onClick={() => setRouterOpen(false)}>{tr('取消', 'Cancel')}</button>
          {blueprintEnabled && <button type="button" className="dsw-btn-secondary" disabled={!currentWorkspace || dispatching || drafts.busy} onClick={reviewGoal}>
            <Workflow size={13}/>{tr('先审核计划', 'Review plan first')}
          </button>}
          <button type="submit" className="dsw-btn-primary" disabled={!canDispatch || !goal.trim()}>
            <Send size={13}/>{dispatching ? tr('正在派工…', 'Dispatching…') : tr('直接派工', 'Dispatch now')}
          </button>
        </div>
      </form>
    </PixDialog>}

    {settingsOpen && <PixDialog title={tr('SuperAgent 设置', 'SuperAgent settings')} onClose={() => setSettingsOpen(false)}>
      <div className="sa2-form">
        <div className="sa2-settings-note">
          <span>{tr('处理状态', 'Processing')}: <strong>{paused ? tr('已暂停', 'Paused') : tr('运行中', 'Running')}</strong></span>
          <span>{tr('容量', 'Capacity')}: <strong>{settingsData?.capacity?.[0] ?? summary.capacityUsed}/{settingsData?.capacity?.[1] ?? summary.capacityLimit}</strong></span>
        </div>
        <h3>{tr('角色模型', 'Role models')}</h3>
        <p className="sa2-muted">{tr('留空表示跟随默认模型。Router 使用第一个可用模型及其后备。', 'Leave empty to follow the default. Router uses its fallback list when the primary fails.')}</p>
        {(['router', 'worker', 'manager'] as const).map(role => <label key={role} className="sa2-role-row">
          <span>{role === 'router' ? 'Router' : role === 'worker' ? 'Worker' : tr('Manager（预留）', 'Manager (reserved)')}</span>
          <select className="dsw-input" value={roleDraft[role] || ''} onChange={e => setRoleDraft(prev => ({...prev, [role]: e.target.value}))}>
            <option value="">{tr('跟随默认', 'Follow default')}</option>
            {(settingsData?.availableModels || []).map(model => <option key={modelKey(model)} value={modelKey(model)}>
              {model.id} ({model.provider})
            </option>)}
          </select>
        </label>)}
        <h3>{tr('提示词补充', 'Prompt additions')}</h3>
        <p className="sa2-muted">{tr('追加到对应角色的系统提示；保存后保留历史版本，可随时重置。', 'Appended to the role prompt. Versions are kept when you save; reset restores empty.')}</p>
        {(['router', 'worker', 'manager', 'summary'] as const).map(role => <label key={role}>
          <span className="sa2-prompt-label">{role === 'router' ? 'Router' : role === 'worker' ? 'Worker' : role === 'manager' ? tr('Manager / 筛选（预留）', 'Manager / filter (reserved)') : tr('汇总（预留）', 'Summary (reserved)')}</span>
          <textarea className="dsw-textarea" rows={3} maxLength={12000} value={promptDraft[role] || ''}
            onChange={e => setPromptDraft(prev => ({...prev, [role]: e.target.value}))}/>
          {settingsData?.prompts?.[role]?.history?.length ? <details className="sa2-history">
            <summary>{tr('历史版本', 'History')} ({settingsData.prompts[role].history.length})</summary>
            {settingsData.prompts[role].history.slice(-5).reverse().map((entry, index) => <button type="button" key={index}
              className="sa2-link" title={new Date(entry.at * 1000).toLocaleString()}
              onClick={() => setPromptDraft(prev => ({...prev, [role]: entry.text}))}>{tr('恢复版本', 'Restore')} {index + 1}</button>)}
          </details> : null}
        </label>)}
        <div className="sa2-dialog-actions">
          <button type="button" className="dsw-btn-secondary" onClick={() => setSettingsOpen(false)}>{tr('关闭', 'Close')}</button>
          <button type="button" className="dsw-btn-primary" disabled={settingsBusy} onClick={() => void saveSettings()}>{tr('保存设置', 'Save settings')}</button>
        </div>
      </div>
    </PixDialog>}

    {focusedWorker && <WorkerDetailsDialog key={focusedWorker.workerId} worker={focusedWorker} actions={actions} close={() => setDialog(null)}/>}
    {focusedBatch && <BatchReportDialog key={focusedBatch.batchId} batch={focusedBatch} close={() => setDialog(null)}/>}
  </div>
}
