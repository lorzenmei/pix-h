import { useState, type FormEvent } from 'react'
import { Bot, Check, ChevronDown, ChevronRight, Eye, FileText, Folder, HelpCircle, MessageSquarePlus, Send, Square, Trash2 } from 'lucide-react'
import { tr } from '../i18n'
import { PixDialog } from './PixDialog'
import { BatchTotals, WorkerEvidence } from './WorkerEvidence'
import {
  boardUrl, formatDuration, isActiveWorker, shortFolderName, stageGroups,
  summarizeBatchProgress, summarizeGoal, summarizeStage, useBoardData, workerStatus,
  type BatchReport, type BatchRow, type ProgressCounts, type WorkerDetail, type WorkerRow,
} from './workerBoardData'

const statusLabels: Record<string, [string, string, string]> = {
  planning: ['规划中', 'Planning', 'warn'],
  queued: ['排队', 'Queued', 'warn'],
  waiting_stage: ['待阶段', 'Pending stage', 'muted'],
  waiting_dependency: ['待前置', 'Waiting', 'warn'],
  awaiting_answer: ['待确认', 'Awaiting answer', 'warn'],
  running: ['运行', 'Running', 'active'],
  done: ['完成', 'Done', 'accent'],
  failed: ['受阻', 'Blocked', 'danger'],
  aborted: ['已终止', 'Stopped', 'warn'],
  interrupted: ['中断', 'Interrupted', 'warn'],
  completed: ['已完成', 'Completed', 'accent'],
  unverified: ['未验证', 'Unverified', 'warn'],
  partial: ['部分完成', 'Partial', 'warn'],
  blocked: ['受阻', 'Blocked', 'danger'],
  save_failed: ['汇总失败', 'Save failed', 'danger'],
}

const phaseLabels: Record<string, [string, string]> = {
  queued: ['排队', 'Queued'],
  waiting_model: ['等模型', 'Model'],
  waiting_request_quota: ['等配额', 'Quota'],
  waiting_stage: ['待前序', 'Pending stage'],
  waiting_dependency: ['待前置', 'Waiting'],
  preparing_workspace: ['准备副本', 'Preparing'],
  merge_pending: ['待合并', 'Merge queue'],
  merging: ['合并中', 'Merging'],
  generating_tool: ['准备工具', 'Tool prep'],
  executing_tool: ['执行工具', 'Running tool'],
  awaiting_approval: ['待批准', 'Approval'],
  awaiting_answer: ['等回复', 'Awaiting answer'],
  retrying: ['重试中', 'Retrying'],
  terminal: ['', ''],
}

export function BoardStatus({status}: {status: string}) {
  const [zh, en, tone] = Object.hasOwn(statusLabels, status) ? statusLabels[status] : [status, status, 'muted']
  return <span className={`sa-badge sa-tone-${tone}`}><i aria-hidden="true"/>{tr(zh, en)}</span>
}

function phaseName(phase: string) {
  return Object.hasOwn(phaseLabels, phase) ? tr(...phaseLabels[phase]) : phase
}

function stageShort(stage: number) {
  return `S${stage}`
}

function stageName(stage: number) {
  return tr('第 {n} 阶段', 'Stage {n}').replace('{n}', String(stage))
}

function workerTone(worker: WorkerRow) {
  const s = workerStatus(worker)
  return Object.hasOwn(statusLabels, s) ? statusLabels[s][2] : 'muted'
}

export function ProgressBar({counts, size = 'md'}: {counts: ProgressCounts; size?: 'sm' | 'md'}) {
  const total = Math.max(counts.total, 1)
  const pct = (n: number) => `${(Math.max(0, n) / total) * 100}%`
  const summary = tr(
    '完成 {done}/{total}，运行 {running}，受阻 {blocked}',
    '{done}/{total} done, {running} running, {blocked} blocked',
  )
    .replace('{done}', String(counts.done))
    .replace('{total}', String(counts.total))
    .replace('{running}', String(counts.running))
    .replace('{blocked}', String(counts.blocked))
  return <span className={`sa-progress sa-progress-${size}`} role="img" aria-label={summary} title={summary}>
    {counts.done > 0 && <i className="sa-seg-done" style={{width: pct(counts.done)}}/>}
    {counts.running > 0 && <i className="sa-seg-running" style={{width: pct(counts.running)}}/>}
    {(counts.awaitingAnswer ?? 0) > 0 && <i className="sa-seg-stopped" style={{width: pct(counts.awaitingAnswer ?? 0)}}/>}
    {counts.blocked > 0 && <i className="sa-seg-blocked" style={{width: pct(counts.blocked)}}/>}
    {counts.stopped > 0 && <i className="sa-seg-stopped" style={{width: pct(counts.stopped)}}/>}
    {counts.queued > 0 && <i className="sa-seg-queued" style={{width: pct(counts.queued)}}/>}
  </span>
}

export function BoardTime({ts}: {ts: number}) {
  const date = new Date(ts * 1000)
  if (!ts || !Number.isFinite(date.valueOf())) return <>—</>
  return <time dateTime={date.toISOString()} title={date.toLocaleString()}>{date.toLocaleTimeString()}</time>
}

export type WorkerAction = 'inspect' | 'stop' | 'remove' | 'review' | 'retry'
export interface CardActions {
  busy: (workerId: string) => boolean
  open: (workerId: string) => void
  act: (workerId: string, action: WorkerAction) => void
  openRetry?: (worker: WorkerRow) => void
  followup?: (workerId: string, message: string) => Promise<boolean>
}

export function WorkerCard({worker, actions}: {worker: WorkerRow; actions: CardActions}) {
  const [replyOpen, setReplyOpen] = useState(false)
  const [replyText, setReplyText] = useState('')
  const active = isActiveWorker(worker)
  const busy = actions.busy(worker.workerId)
  const status = workerStatus(worker)
  const awaitingAnswer = status === 'awaiting_answer'
  const needsReview = status === 'done' && Boolean(worker.needsReview)
  const canFollowup = Boolean(actions.followup) && worker.status !== 'queued'
  const showFollowupBox = awaitingAnswer || replyOpen
  const phase = phaseName(worker.phase)
  const showActivity = (status === 'running' || status === 'failed') && Boolean(worker.lastActivity)
  const showDeps = worker.dependsOn.length > 0 && (status === 'waiting_stage' || status === 'waiting_dependency' || status === 'queued')
  const blocks = status === 'done' ? 12 : Math.min(worker.turns, 12)

  async function submitFollowup(e: FormEvent) {
    e.preventDefault()
    const msg = replyText.trim()
    if (!msg || !actions.followup || busy) return
    if (await actions.followup(worker.workerId, msg)) {
      setReplyText('')
      setReplyOpen(false)
    }
  }

  return <article className={`dsw-surface-card sa-worker ${awaitingAnswer ? 'is-attention' : ''}`} aria-label={worker.name}>
    <div className="sa-row sa-worker-title">
      <Bot size={15} aria-hidden="true"/>
      <strong>{worker.name}</strong>
      {(worker.followupRounds ?? 0) > 0 && (
        <span className="sa-chip-muted sa-round-tag" title={tr('原地追问迭代轮次', 'Follow-up iteration')}>
          R{(worker.followupRounds ?? 0) + 1}
        </span>
      )}
      {needsReview && <span className="sa-mini-pill sa-tone-accent">{tr('待审阅', 'Review')}</span>}
      <BoardStatus status={status}/>
    </div>
    <p className="sa-task" title={worker.task}>{worker.task}</p>
    {awaitingAnswer && worker.attentionQuestion && (
      <div className="sa-attention-box" role="status">
        <HelpCircle size={13} aria-hidden="true"/>
        <span>{worker.attentionQuestion}</span>
      </div>
    )}
    <div className="sa-row sa-worker-progress">
      <span className="sa-turn-meter" data-status={status} aria-hidden="true">
        {Array.from({length: 12}, (_, i) => <i key={i} className={i < blocks ? 'filled' : ''}/>)}
      </span>
      <small>{tr('{n}回合', '{n}t').replace('{n}', String(worker.turns))}</small>
      {phase && <small className="sa-muted">· {phase}</small>}
      {showDeps && <small className="sa-muted sa-dep">← <code>{worker.dependsOn.join(', ')}</code></small>}
    </div>
    {showActivity && <small className="sa-muted sa-activity" title={worker.lastActivity}>{worker.lastActivity}</small>}
    {showFollowupBox && canFollowup && (
      <form className="sa-followup-form" onSubmit={submitFollowup}>
        <input
          className="dsw-input sa-followup-input"
          value={replyText}
          maxLength={2000}
          disabled={busy}
          onChange={e => setReplyText(e.target.value)}
          placeholder={awaitingAnswer ? tr('回复以继续执行', 'Answer to resume') : tr('追问或返工指令', 'Follow-up or rework')}
          aria-label={awaitingAnswer ? tr('回复待确认问题', 'Reply to attention question') : tr('追问 Worker', 'Follow up with worker')}
        />
        <button type="submit" className="dsw-btn-primary sa-btn-xs" disabled={busy || !replyText.trim()}>
          <Send size={12}/>{awaitingAnswer ? tr('回复', 'Reply') : tr('发送', 'Send')}
        </button>
      </form>
    )}
    <div className="sa-row sa-card-actions">
      <button type="button" className="dsw-btn-secondary sa-btn-xs" onClick={() => actions.open(worker.workerId)}>
        <FileText size={13}/>{tr('详情', 'Details')}{worker.changeCount > 0 && ` · ${worker.changeCount}`}
      </button>
      {needsReview && <button type="button" className="dsw-btn-secondary sa-btn-xs sa-review-btn" disabled={busy} onClick={() => actions.act(worker.workerId, 'review')}>
        <Check size={13}/>{tr('确认', 'Approve')}
      </button>}
      {canFollowup && !awaitingAnswer && <button type="button" className="dsw-btn-secondary sa-btn-xs" disabled={busy} onClick={() => setReplyOpen(v => !v)}>
        <MessageSquarePlus size={13}/>{tr('追问', 'Follow up')}
      </button>}
      {worker.status === 'running' && active && <button type="button" className="dsw-btn-secondary sa-btn-xs" disabled={busy} onClick={() => actions.act(worker.workerId, 'inspect')}>
        <Eye size={13}/>{tr('查岗', 'Inspect')}
      </button>}
      {(active || awaitingAnswer) && <button type="button" className="dsw-btn-secondary sa-btn-xs sa-stop" disabled={busy} onClick={() => actions.act(worker.workerId, 'stop')}>
        <Square size={12}/>{tr('终止', 'Stop')}
      </button>}
      {worker.clearable && <button type="button" className="dsw-btn-secondary sa-btn-xs" disabled={busy} onClick={() => actions.act(worker.workerId, 'remove')}>
        <Trash2 size={13}/>{tr('移除', 'Remove')}
      </button>}
    </div>
  </article>
}

function defaultStageOpen(groups: [number, WorkerRow[]][]): Set<number> {
  if (groups.length <= 1) return new Set(groups.map(([stage]) => stage))
  const open = new Set<number>()
  for (const [stage, group] of groups) {
    const summary = summarizeStage(group)
    if (summary.hasActive || summary.hasBlocked || summary.hasAttention) open.add(stage)
  }
  if (open.size === 0) {
    const firstPending = groups.find(([, group]) => !summarizeStage(group).allDone)
    open.add((firstPending ?? groups[groups.length - 1])[0])
  }
  return open
}

export function StageWorkers({workers, actions, stageOverrides, onToggleStage}: {
  workers: WorkerRow[]
  actions: CardActions
  stageOverrides?: Record<number, boolean>
  onToggleStage?: (stage: number, nextOpen: boolean) => void
}) {
  const [localOpen, setLocalOpen] = useState<Record<number, boolean>>({})
  const groups = stageGroups(workers)
  const autoOpen = defaultStageOpen(groups)
  const overrides = stageOverrides ?? localOpen
  const toggle = (stage: number, isOpen: boolean) => {
    if (onToggleStage) onToggleStage(stage, !isOpen)
    else setLocalOpen(prev => ({...prev, [stage]: !isOpen}))
  }

  return <>
    {groups.map(([stage, group]) => {
      const summary = summarizeStage(group)
      const isOpen = Object.hasOwn(overrides, stage) ? overrides[stage] : autoOpen.has(stage)
      return <div className="sa-stage" key={stage}>
        <button type="button" className="sa-stage-toggle" aria-expanded={isOpen} title={stageName(stage)} onClick={() => toggle(stage, isOpen)}>
          {isOpen ? <ChevronDown size={14}/> : <ChevronRight size={14}/>}
          <span className={`sa-stage-chip sa-tone-${summary.tone}`}>
            {summary.allDone ? <Check size={11} aria-hidden="true"/> : <i aria-hidden="true"/>}
            {stageShort(stage)}
          </span>
          <ProgressBar counts={summary} size="sm"/>
          <span className="sa-stage-ratio">{summary.done}/{summary.total}</span>
          {summary.blocked > 0 && <span className="sa-mini-pill sa-tone-danger">!{summary.blocked}</span>}
          {!isOpen && <span className="sa-stage-preview">
            {group.map(w => <span key={w.workerId} className={`sa-dot-chip sa-tone-${workerTone(w)}`} title={`${w.name}: ${w.task}`}>
              <i aria-hidden="true"/>{w.name}
            </span>)}
          </span>}
        </button>
        {isOpen && <div className="sa-grid">{group.map(worker => <WorkerCard key={worker.workerId} worker={worker} actions={actions}/>)}</div>}
      </div>
    })}
  </>
}

function BatchStats({batch}: {batch: BatchRow}) {
  return <div className="sa-row sa-muted sa-batch-stats">
    <span>{batch.workerCount} Workers</span>
    {batch.counts.running > 0 && <span>{tr('运行', 'Running')} {batch.counts.running}</span>}
    {batch.counts.queued > 0 && <span>{tr('排队', 'Queued')} {batch.counts.queued}</span>}
    <span>{tr('完成', 'Done')} {batch.counts.done}</span>
    {batch.counts.failed > 0 && <span>{tr('受阻', 'Blocked')} {batch.counts.failed}</span>}
    {batch.counts.aborted > 0 && <span>{tr('已终止', 'Stopped')} {batch.counts.aborted}</span>}
    {batch.requiredChecks > 0 && <span>{tr('验收', 'Checks')} {batch.verifiedCount}/{batch.requiredChecks}</span>}
    {batch.createdAt > 0 && batch.finishedAt >= batch.createdAt && <span>
      {formatDuration(batch.finishedAt - batch.createdAt)}
    </span>}
  </div>
}

export function BatchCards({batch, workers, actions, openReport, retryReport, retrying, defaultCollapsed = false}: {
  batch: BatchRow; workers: WorkerRow[]; actions: CardActions; openReport: () => void
  retryReport: () => void; retrying: boolean; defaultCollapsed?: boolean
}) {
  const [expanded, setExpanded] = useState(!defaultCollapsed)
  const [stageOverrides, setStageOverrides] = useState<Record<number, boolean>>({})
  const groups = stageGroups(workers)
  const progress = summarizeBatchProgress(batch, workers)
  const folder = shortFolderName(batch.cwd)
  const elapsed = batch.createdAt > 0 && batch.finishedAt >= batch.createdAt
    ? formatDuration(batch.finishedAt - batch.createdAt)
    : ''
  const goalSummary = summarizeGoal(batch.userGoal) || tr('未命名任务', 'Untitled task')
  const autoOpen = defaultStageOpen(groups)

  function toggleStageFromPipeline(stage: number) {
    if (!expanded) {
      setExpanded(true)
      setStageOverrides(prev => ({...prev, [stage]: true}))
      return
    }
    const current = Object.hasOwn(stageOverrides, stage) ? stageOverrides[stage] : autoOpen.has(stage)
    setStageOverrides(prev => ({...prev, [stage]: !current}))
  }

  return <section className={`sa-batch ${expanded ? '' : 'is-collapsed'}`} aria-label={goalSummary}>
    <header className="dsw-surface-card sa-batch-head">
      <div className="sa-row sa-batch-top">
        <button type="button" className="sa-batch-toggle" aria-expanded={expanded}
          title={batch.userGoal} onClick={() => setExpanded(v => !v)}>
          {expanded ? <ChevronDown size={15}/> : <ChevronRight size={15}/>}
          <strong className="sa-batch-goal">{goalSummary}</strong>
        </button>
        <BoardStatus status={batch.status}/>
        <div className="sa-row sa-batch-meta">
          {folder && <span className="sa-chip-muted" title={batch.cwd}><Folder size={12} aria-hidden="true"/>{folder}</span>}
          {elapsed && <span className="sa-chip-muted">{elapsed}</span>}
          {batch.requiredChecks > 0 && <span className="sa-chip-muted" title={tr('验收检查', 'Verification checks')}>
            <Check size={12} aria-hidden="true"/>{batch.verifiedCount}/{batch.requiredChecks}
          </span>}
          {(batch.hasReport || batch.hasRouterNote) && <button type="button" className="dsw-btn-secondary sa-btn-xs" onClick={openReport}>
            <FileText size={13}/>{tr('报告', 'Report')}
          </button>}
          {batch.status === 'save_failed' && <button type="button" className="dsw-btn-secondary sa-btn-xs" disabled={retrying} onClick={retryReport}>
            {tr('重试保存', 'Retry save')}
          </button>}
        </div>
      </div>

      <div className="sa-row sa-batch-visual">
        <ProgressBar counts={progress}/>
        <span className="sa-batch-ratio">{progress.done}/{progress.total}</span>
        {progress.running > 0 && <span className="sa-mini-pill sa-tone-active">▶ {progress.running}</span>}
        {(progress.awaitingAnswer ?? 0) > 0 && <span className="sa-mini-pill sa-tone-warn">? {progress.awaitingAnswer}</span>}
        {progress.blocked > 0 && <span className="sa-mini-pill sa-tone-danger">! {progress.blocked}</span>}
        {groups.length > 0 && <nav className="sa-pipeline" aria-label={tr('阶段进度', 'Stage pipeline')}>
          {groups.map(([stage, group], idx) => {
            const s = summarizeStage(group)
            const stageOpen = expanded && (Object.hasOwn(stageOverrides, stage) ? stageOverrides[stage] : autoOpen.has(stage))
            return <span className="sa-pipeline-item" key={stage}>
              {idx > 0 && <span className="sa-pipeline-line" aria-hidden="true"/>}
              <button type="button" className={`sa-pipe-node sa-tone-${s.tone} ${stageOpen ? 'is-open' : ''}`}
                title={`${stageName(stage)} · ${s.done}/${s.total}`}
                onClick={() => toggleStageFromPipeline(stage)}>
                {s.allDone ? <Check size={10} aria-hidden="true"/> : <i aria-hidden="true"/>}
                <span>{stageShort(stage)}</span>
                <small>{s.done}/{s.total}</small>
              </button>
            </span>
          })}
        </nav>}
      </div>
    </header>
    {expanded && workers.length > 0 && <StageWorkers workers={workers} actions={actions}
      stageOverrides={stageOverrides}
      onToggleStage={(stage, nextOpen) => setStageOverrides(prev => ({...prev, [stage]: nextOpen}))}/>}
  </section>
}

function PlainText({text}: {text: string}) { return <pre className="sa-plain">{text}</pre> }

export function WorkerDetailsDialog({worker, close, actions}: {worker: WorkerRow; close: () => void; actions?: CardActions}) {
  const [msg, setMsg] = useState('')
  const {data, error} = useBoardData<WorkerDetail>(`${boardUrl}/workers/${encodeURIComponent(worker.workerId)}`,
    worker.verifiedCount ?? 0, isActiveWorker(worker) ? 1500 : 0)
  const status = workerStatus(worker)
  const awaitingAnswer = status === 'awaiting_answer'
  const needsReview = status === 'done' && Boolean(worker.needsReview)
  const busy = actions?.busy(worker.workerId) ?? false

  async function sendFollowup(e: FormEvent) {
    e.preventDefault()
    if (!msg.trim() || !actions?.followup || busy) return
    if (await actions.followup(worker.workerId, msg.trim())) setMsg('')
  }

  return <PixDialog title={`${tr('Worker 详情', 'Worker details')} — ${worker.name}`} onClose={close}>
    <div className="sa-dialog-content">
      <div className="sa-row">
        <BoardStatus status={status}/>
        <span>{stageName(worker.stage)} · {phaseName(worker.phase)} · {tr('{n}回合', '{n} turns').replace('{n}', String(worker.turns))}</span>
        {actions && (worker.status === 'failed' || worker.status === 'aborted') && !worker.retryBatchId && (
          <button type="button" className="dsw-btn-secondary sa-btn-xs" disabled={busy} onClick={() => actions.act(worker.workerId, 'retry')}>
            {tr('仅重试此节点', 'Retry this node only')}
          </button>
        )}
        {worker.retryBatchId && actions?.openRetry && <button type="button" className="dsw-btn-secondary sa-btn-xs"
          onClick={() => actions.openRetry?.(worker)}>{tr('查看返工批次', 'Open retry batch')}</button>}
        {actions && (isActiveWorker(worker) || awaitingAnswer) && (
          <button type="button" className="dsw-btn-secondary sa-btn-xs sa-stop" disabled={busy} onClick={() => actions.act(worker.workerId, 'stop')}>
            <Square size={13}/>{tr('停止', 'Stop')}
          </button>
        )}
        {needsReview && actions && (
          <button type="button" className="dsw-btn-secondary sa-btn-xs sa-review-btn" style={{marginLeft: 'auto'}}
            disabled={busy} onClick={() => actions.act(worker.workerId, 'review')}>
            <Check size={13}/>{tr('确认已审阅', 'Approve review')}
          </button>
        )}
      </div>
      {awaitingAnswer && worker.attentionQuestion && (
        <div className="sa-attention-box" role="status">
          <HelpCircle size={14} aria-hidden="true"/>
          <span>{worker.attentionQuestion}</span>
        </div>
      )}
      <WorkerEvidence row={worker} detail={data}/>
      {actions?.followup && !worker.retryBatchId && worker.status !== 'queued' && (
        <form className="sa-followup-form" onSubmit={sendFollowup}>
          <input
            className="dsw-input sa-followup-input"
            value={msg}
            maxLength={10000}
            disabled={busy}
            onChange={e => setMsg(e.target.value)}
            placeholder={awaitingAnswer
              ? tr('输入答复，立即恢复该 Worker 继续执行', 'Reply to resume this worker')
              : tr('原地追问 / 追加修改意见，复用当前上下文续跑', 'Follow up or request rework in place')}
          />
          <button type="submit" className="dsw-btn-primary sa-btn-xs" disabled={busy || !msg.trim()}>
            <Send size={13}/>{awaitingAnswer ? tr('回复并继续', 'Reply & resume') : tr('原地追问', 'Follow up')}
          </button>
        </form>
      )}
      <div className="sa-muted">{tr('最近事件', 'Last event')}: {worker.lastEventType || '—'} · <BoardTime ts={worker.lastEventAt}/></div>
      <div className="sa-muted">{tr('最近进展', 'Last progress')}: <BoardTime ts={worker.lastProgressAt}/></div>
      {worker.finishedAt > 0 && <div className="sa-muted">{tr('结束时间', 'Finished at')}: <BoardTime ts={worker.finishedAt}/></div>}
      {worker.lastDeliveryStatus && <div className="sa-muted">{tr('投递', 'Delivery')}: {worker.lastDeliveryStatus} {worker.lastDeliveryError}</div>}
      {worker.lastActivity && <PlainText text={worker.lastActivity}/>}
      {worker.error && worker.error !== worker.lastActivity && <div className="sa-error"><PlainText text={worker.error}/></div>}
      <section><h3>{tr('任务目标', 'Worker goal')}</h3><PlainText text={data?.task ?? worker.task}/></section>
      {error && <p role="alert" className="sa-error">{error}</p>}
      {data ? <>
        <section><h3>{tr('最近工具调用', 'Recent tool calls')} · {data.toolCalls.length}</h3>
          {data.toolCalls.length ? <ul className="sa-tool-log">{data.toolCalls.map((call, i) => <li key={i}><BoardTime ts={call.at}/> <code>{call.text}</code></li>)}</ul> : <small className="sa-muted">—</small>}
        </section>
        <section><h3>{tr('已更改文件', 'Changed files')} · {data.changedFiles.length}</h3>
          {data.changedFiles.length > 0 && <ul>{data.changedFiles.map(file => <li key={file.path}><code>{file.path}</code> · {file.status}</li>)}</ul>}
          {data.changeCount > 0 && <small className="sa-muted">{tr('变更检查点', 'Change checkpoints')}: {data.changeCount}</small>}
          {data.changedFiles.length === 0 && data.changeCount === 0 && <small className="sa-muted">—</small>}
        </section>
        <section><h3>{tr('最新输出内容', 'Latest output')}</h3><PlainText text={data.result || tr('尚无输出', 'No output yet')}/></section>
        {data.workspacePath && <section><h3>{tr('隔离副本', 'Isolated workspace')}</h3><PlainText text={data.workspacePath}/></section>}
        {worker.workspaceMerge && <small className="sa-muted">{tr('合并状态', 'Merge status')}: {worker.workspaceMerge}</small>}
      </> : !error && <p role="status">{tr('正在读取', 'Loading')}</p>}
    </div>
  </PixDialog>
}

export function BatchReportDialog({batch, close}: {batch: BatchRow; close: () => void}) {
  const {data, error} = useBoardData<BatchReport>(`${boardUrl}/batches/${encodeURIComponent(batch.batchId)}/report`)
  return <PixDialog title={tr('批次报告', 'Batch report')} onClose={close}>
    <div className="sa-dialog-content">
      <div className="sa-row"><BoardStatus status={batch.status}/><code>{batch.batchId}</code></div>
      <BatchStats batch={batch}/>
      <BatchTotals batch={batch}/>
      <section><h3>{tr('总任务目标', 'Batch goal')}</h3><PlainText text={batch.userGoal}/></section>
      {error && <p role="alert" className="sa-error">{error}</p>}
      {data ? <section><h3>{data.text ? tr('汇总报告', 'Summary report') : tr('Router 记录', 'Router note')}</h3>
        <PlainText text={data.text || data.routerNote}/>
      </section> : !error && <p role="status">{tr('正在读取', 'Loading')}</p>}
    </div>
  </PixDialog>
}
