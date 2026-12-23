import { useMemo, useRef, useState } from 'react'
import { Plus, Send, Sparkles } from 'lucide-react'
import { apiPost, type ProjectInfo } from '../api/client'
import { tr } from '../i18n'
import { BlueprintAdjustment, useBlueprintAdjustment } from './BlueprintAdjustment'
import { BlueprintGraph } from './BlueprintGraph'
import { BlueprintReuse, SkillExcerpt } from './BlueprintReuse'
import { templateApi } from './BlueprintTemplates'
import { ParallelLimit, WriteWarning, type WriteConflict } from './BlueprintLimits'
import { BlueprintTaskFields, type DraftTask } from './BlueprintTaskFields'
import { PixDialog } from './PixDialog'
import { useDraftWriter, type Draft } from './blueprintDrafts'

const maxTasks = 16

export function BlueprintDraftEditor({ project, initial, canLaunch, close, onLaunch }: {
  project: ProjectInfo; initial: Draft; canLaunch: boolean; close: () => void;
  onLaunch: (batchId: string, linkWarning?: boolean) => void;
}) {
  const [goal, setGoal] = useState(initial.goal)
  const [tasks, setTasks] = useState<DraftTask[]>(initial.tasks)
  const [selected, select] = useState('')
  const [operation, setBusy] = useState<'plan' | 'launch' | 'save' | 'template' | 'schedule' | null>(null)
  const [error, setError] = useState('')
  const [workspace, setWorkspace] = useState(initial.workspace)
  const currentRoot = project.main_folder || project.path
  const moved = currentRoot !== workspace
  const adjustment = useBlueprintAdjustment(project.path, goal, workspace, tasks, currentRoot)
  const busy = adjustment.locked ? 'adjust' : operation
  const [maxParallel, setLimit] = useState(initial.maxParallel)
  const [warning, warn] = useState<{ tasks: DraftTask[]; limit?: number; goal: string; workspace: string;
    conflicts: WriteConflict[]; conflictId?: string } | null>(initial.conflicts?.length
      ? { tasks, limit: maxParallel, goal, workspace, conflicts: initial.conflicts } : null)
  const risk = warning?.tasks === tasks && warning.limit === maxParallel && warning.goal === goal && warning.workspace === workspace ? warning : null
  const { flush, label, failure } = useDraftWriter(project.path, initial, goal, workspace, tasks, maxParallel)
  const pending = useRef(false)
  const active = tasks.find(task => task.taskKey === selected) ?? tasks[0]
  const nodes = useMemo(() => tasks.map(task => ({ ...task, name: task.name || task.taskKey, workerId: task.taskKey,
    stage: task.stage || 1, dependsOn: task.dependsOn || [], status: 'draft' })), [tasks])

  const report = (cause: unknown) => setError(cause instanceof Error ? cause.message : String(cause))
  function edit(patch: Partial<DraftTask>) {
    if (pending.current || adjustment.locked) return
    setTasks(rows => rows.map(task => task.taskKey === active?.taskKey ? { ...task, ...patch } : task))
  }
  function add() {
    if (pending.current || adjustment.locked || tasks.length >= maxTasks) return
    const key = Array.from({ length: maxTasks }, (_, i) => `task-${i + 1}`).find(k => !tasks.some(task => task.taskKey === k))!
    setTasks([...tasks, { taskKey: key, task: tasks.length ? '' : goal.trim(), name: 'general-worker', stage: 1, writePaths: [], dependsOn: [] }])
    select(key)
  }
  function remove() {
    if (!active || pending.current || adjustment.locked) return
    setTasks(rows => rows.filter(task => task !== active).map(task => ({ ...task,
      dependsOn: (task.dependsOn || []).filter(key => key !== active.taskKey) })))
    select('')
  }
  async function tryClose(copy = false) {
    if (pending.current) return
    if (adjustment.preview && !window.confirm(tr('放弃调整建议并关闭？', 'Discard this proposal and close?'))) return
    adjustment.cancel()
    pending.current = true; setBusy('save')
    try { await flush(copy); close() }
    catch { /* Keep the editor open; the writer offers recovery without overwriting. */ }
    finally { pending.current = false; setBusy(null) }
  }
  async function generate() {
    if (pending.current || adjustment.locked || !goal.trim()) return
    if (tasks.length && !window.confirm(tr('用新计划替换当前草案？', 'Replace this draft with a new plan?'))) return
    pending.current = true; setBusy('plan'); setError('')
    try {
      const result = await apiPost<{ tasks: DraftTask[]; workspace: string }>('/api/blueprint/plan', { goal, project: project.path })
      setTasks(result.tasks); select(result.tasks[0]?.taskKey ?? ''); setWorkspace(result.workspace)
    } catch (cause) { report(cause) }
    finally { pending.current = false; setBusy(null) }
  }
  const unfilled = goal.includes('{{') || tasks.some(t => [t.name, t.task, t.retryGuidance, ...t.writePaths || [],
    ...t.acceptance || []].some(s => s?.includes('{{')))
  const complete = !!goal.trim() && tasks.length > 0 && tasks.every(t => t.task.trim() && t.name.trim())
  const ready = complete && !unfilled && !moved && canLaunch
  function normalize() {
    return tasks.map(({ retryGuidance, ...task }) => ({ ...task,
      writePaths: (task.writePaths || []).map(line => line.trim()).filter(Boolean),
      acceptance: (task.acceptance || []).map(line => line.trim()).filter(Boolean),
      ...(retryGuidance?.trim() ? { retryGuidance: retryGuidance.trim() } : {}),
    }))
  }
  async function saveTemplate(title: string) {
    if (pending.current || adjustment.locked) return false
    pending.current = true; setBusy('template'); setError('')
    try {
      await apiPost(templateApi + 'save', { project: project.path, document: {
        format: 'pix-blueprint/v1', title, goal, tasks: normalize(), maxParallel,
      } })
      return true
    } catch (cause) { report(cause); return false }
    finally { pending.current = false; setBusy(null) }
  }
  async function launch(runAt?: number) {
    if (!ready || pending.current || adjustment.locked) return
    const normalized = normalize()
    const body = { goal, project: project.path, workspace, tasks: normalized, maxParallel }
    if (runAt !== undefined) {
      if (runAt <= Date.now() / 1000 || runAt > Date.now() / 1000 + 7 * 86400) {
        setError(tr('请指定未来 7 天内的执行时间。', 'Choose a time in the next seven days.')); return
      }
      const summary = normalized.map(t => `${t.name}: ${t.writePaths.join(', ') || tr('只读', 'Read-only')}`).join('\n')
      if (!window.confirm(`${tr('确认在指定时间自动执行一次？这将启动 Worker，可能修改文件并产生模型费用。',
        'Authorize one automatic launch? Workers may change files and incur model charges.')}\n${new Date(runAt * 1000).toLocaleString()}\n${workspace}\n${goal.slice(0, 180)}\n${summary}`)) return
    }
    pending.current = true; setBusy(runAt === undefined ? 'launch' : 'schedule'); setError('')
    try {
      const saved = await flush()
      if (!saved) return
      if (runAt !== undefined) {
        const result = await apiPost<{schedule: {id: string}}>('/api/blueprint/schedule/create', {
          ...body, requestId: saved.id, draftRevision: saved.revision, runAt, authorized: true,
        })
        if (!result.schedule?.id) throw new Error(tr('未收到预约回执，请检查草案页。', 'No receipt. Check Drafts.'))
        close(); return
      }
      const response = await fetch('/api/blueprint/launch', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...body, conflictId: risk?.conflictId, requestId: saved.id, draftRevision: saved.revision }),
      })
      const result = await response.json()
      if (response.status === 409 && result.errorCode === 'write_conflict') {
        warn({ tasks, limit: maxParallel, goal, workspace, conflicts: result.conflicts, conflictId: result.conflictId })
        return
      }
      if (!response.ok || !result.batchId) throw new Error(result.error || `HTTP ${response.status}`)
      onLaunch(result.batchId, result.linkWarning)
    } catch (cause) { report(cause) }
    finally { pending.current = false; setBusy(null) }
  }

  return <PixDialog title={tr('编辑蓝图草案', 'Edit Blueprint draft')} onClose={() => void tryClose()}>
    <div className="pix-blueprint-draft">
      <p className="sa2-muted">{project.name} · <bdi>{workspace}</bdi> · <span role="status">{label}</span></p>
      {failure && <div className="sa2-alert" role="alert">{failure}　
        <button type="button" className="sa2-link" disabled={!!busy} onClick={() => void tryClose(true)}>{tr('另存副本', 'Save as copy')}</button>　
        <button type="button" className="sa2-link" disabled={!!busy} onClick={() => {
          if (window.confirm(tr('放弃未保存的更改？', 'Discard unsaved edits?'))) close()
        }}>{tr('放弃更改', 'Discard edits')}</button>
      </div>}
      {moved && <div className="sa2-alert">{tr('工程主目录已变化，请重新核对写入路径和测试命令。', 'Workspace changed. Review writable paths and tests.')}　
        <button type="button" disabled={!!busy} className="sa2-link" onClick={() => setWorkspace(currentRoot)}>{tr('改用当前目录', 'Use current folder')} · {currentRoot}</button>
      </div>}
      <label>{tr('工程目标', 'Project goal')}
        <textarea className="dsw-textarea" rows={2} maxLength={10000} value={goal} onChange={e => setGoal(e.target.value)} disabled={!!busy} autoFocus/>
      </label>
      <div className="pix-blueprint-draft-actions">
        <button className="dsw-btn-secondary" type="button" disabled={!!busy || !goal.trim()} onClick={() => void generate()}>
          <Sparkles size={14}/>{busy === 'plan' ? tr('正在生成…', 'Generating…') : tr('帮我分工', 'Plan with AI')}
        </button>
        <button className="dsw-btn-secondary" type="button" disabled={!!busy || tasks.length >= maxTasks} onClick={add}>
          <Plus size={14}/>{tr('添加节点', 'Add node')}
        </button>
      </div>
      <p className="sa2-muted">{tr('分工只生成草案，不启动 Worker。第 1 阶段任务可并行；后续阶段等待前序阶段全部交付。箭头只画显式依赖。',
        'Planning does not start workers. Stage 1 may run in parallel. Later stages wait for all previous stages. Arrows show explicit dependencies only.')}</p>
      <ParallelLimit value={maxParallel} disabled={!!busy} change={setLimit}/>
      {!!nodes.length && <BlueprintAdjustment state={adjustment} tasks={tasks} disabled={!!operation || moved || !goal.trim()}
        apply={next => {
          setTasks(next); setError('')
          if (!next.some(task => task.taskKey === active?.taskKey)) select(next[0].taskKey)
        }}/>}
      {!!nodes.length && <BlueprintGraph nodes={nodes} select={select} selected={active?.taskKey} draft/>}
      {active && <BlueprintTaskFields key={active.taskKey} task={active} tasks={tasks} edit={edit} remove={remove} disabled={!!busy}/>}
      {active && <SkillExcerpt key={`skill:${active.taskKey}`} project={project.path} disabled={!!busy} insert={value => {
        if ((active.task + value).length > 16000) { setError(tr('插入后超过 16000 字符，请缩短摘录。', 'Shorten the excerpt to fit 16,000 characters.')); return }
        edit({ task: active.task + value }); setError('')
      }}/>}
      {!!tasks.length && <BlueprintReuse disabled={!!busy || moved || !complete} ready={ready && !risk} schedule={launch} save={saveTemplate}/>}
      {unfilled && <p className="sa2-muted">{tr('尚有模板参数。可另存模板，或填入实际值后再执行。', 'Save as a template or replace parameters before launching.')}</p>}
      {risk && <WriteWarning conflicts={risk.conflicts} disabled={!!busy} serial={() => setLimit(1)}/>}
      {error && <p className="sa2-alert" role="alert">{error}</p>}
      {!canLaunch && <p className="sa2-muted">{tr('可以编辑草案，但需到 SuperAgent 启用或恢复处理后才能执行。', 'You can edit this draft, but enable or resume SuperAgent before launching.')}</p>}
      <div className="pix-blueprint-draft-actions">
        <button className="dsw-btn-secondary" type="button" disabled={!!busy} onClick={() => void tryClose()}>{tr('保存并关闭', 'Save and close')}</button>
        <button className="dsw-btn-primary" type="button" onClick={() => void launch()} disabled={!ready || !!busy}>
          <Send size={14}/>{busy === 'launch' ? tr('提交中…', 'Submitting…') : risk?.conflictId
            ? tr('已了解冲突风险，继续并行', 'Accept risk and proceed') : tr('确认计划并执行', 'Confirm and launch')}
        </button>
      </div>
    </div>
  </PixDialog>
}
