import { useState, type FormEvent } from 'react'
import { Bot, Check, ChevronDown, ChevronRight, Clock, FileText, Folder, HelpCircle, RotateCcw, Send, Square, Trash2 } from 'lucide-react'
import { tr } from '../i18n'
import { BatchTotals } from './WorkerEvidence'
import { ProgressBar, type CardActions } from './WorkerBoardCards'
import { formatDuration, shortFolderName, stageGroups, summarizeBatchProgress, summarizeGoal, workerStatus, type BatchRow, type WorkerRow } from './workerBoardData'

const COMPACT: Record<string, [string, string, string]> = {
  planning: ['规划中', 'Planning', 'warn'],
  running: ['运行中', 'Running', 'active'],
  queued: ['排队', 'Queued', 'muted'],
  waiting_stage: ['待前序', 'Pending', 'muted'],
  waiting_dependency: ['待前置', 'Waiting', 'muted'],
  awaiting_answer: ['需要你', 'Needs you', 'warn'],
  done: ['完成', 'Done', 'accent'],
  failed: ['受阻', 'Blocked', 'danger'],
  aborted: ['已停止', 'Stopped', 'muted'],
  interrupted: ['已中断', 'Interrupted', 'warn'],
  completed: ['已完成', 'Completed', 'accent'],
  partial: ['部分完成', 'Partial', 'warn'],
  blocked: ['受阻', 'Blocked', 'danger'],
  unverified: ['未验证', 'Unverified', 'warn'],
  save_failed: ['汇总失败', 'Save failed', 'danger'],
}

export function compactStatus(status: string): [string, string, string] {
  return COMPACT[status] || [status, status, 'muted']
}

export function SaStatus({status}: {status: string}) {
  const [zh, en, tone] = compactStatus(status)
  return <span className={`sa2-status sa2-tone-${tone}`}><i aria-hidden="true"/>{tr(zh, en)}</span>
}

export function humanLabel(reason?: string): string {
  switch (reason) {
    case 'answer': return tr('等待你的回答', 'Needs your answer')
    case 'review': return tr('等待确认结果', 'Needs review')
    case 'failed': return tr('需要重试', 'Needs retry')
    case 'delivery': return tr('消息投递失败', 'Input delivery failed')
    case 'merge': return tr('合并冲突', 'Merge conflict')
    default: return tr('需要你处理', 'Needs you')
  }
}

function workerTurns(worker: WorkerRow): string {
  return tr('{n} 轮', '{n}t').replace('{n}', String(worker.turns || 0))
}

export function AttentionCard({worker, batch, actions, onOpenBatch}: {
  worker: WorkerRow
  batch?: BatchRow
  actions: CardActions
  onOpenBatch: (id: string) => void
}) {
  const [replyOpen, setReplyOpen] = useState(false)
  const [text, setText] = useState('')
  const busy = actions.busy(worker.workerId)
  const reason = worker.humanReason
  const question = worker.attentionQuestion || worker.reportSummary || worker.error || worker.lastActivity
  const title = batch?.userGoal ? summarizeGoal(batch.userGoal) : worker.task

  async function submit(e: FormEvent) {
    e.preventDefault()
    const value = text.trim()
    if (!value || !actions.followup || busy) return
    if (await actions.followup(worker.workerId, value)) {
      setText('')
      setReplyOpen(false)
    }
  }

  return <article className="sa2-card sa2-attention" aria-label={worker.name}>
    <div className="sa2-attention-head">
      <SaStatus status={workerStatus(worker)}/>
      <strong className="sa2-attention-title" title={title}>{title}</strong>
      <span className="sa2-attention-worker"><Bot size={12}/>{worker.name}</span>
    </div>
    <p className="sa2-question"><HelpCircle size={14} aria-hidden="true"/>{question || humanLabel(reason)}</p>
    {(reason === 'answer' || replyOpen) && actions.followup ? (
      <form className="sa2-reply" onSubmit={submit}>
        <input className="dsw-input" value={text} autoFocus={reason === 'answer'} maxLength={2000}
          onChange={e => setText(e.target.value)} placeholder={tr('输入回答，恢复执行', 'Answer to resume')} aria-label={tr('回答', 'Answer')}/>
        <button type="submit" className="dsw-btn-primary sa2-btn-sm" disabled={busy || !text.trim()}><Send size={12}/>{tr('回复', 'Reply')}</button>
      </form>
    ) : (
      <div className="sa2-card-actions">
        {reason === 'review' && <button type="button" className="dsw-btn-primary sa2-btn-sm" disabled={busy}
          onClick={() => actions.act(worker.workerId, 'review')}><Check size={13}/>{tr('确认完成', 'Approve')}</button>}
        {reason === 'failed' && <button type="button" className="dsw-btn-primary sa2-btn-sm" disabled={busy}
          onClick={() => actions.act(worker.workerId, 'retry')}><RotateCcw size={13}/>{tr('重试', 'Retry')}</button>}
        {reason === 'delivery' && <button type="button" className="dsw-btn-primary sa2-btn-sm" disabled
          title={tr('消息已在后台自动重试', 'The message retries in the background')}>{tr('自动重试中', 'Retrying')}</button>}
        {reason === 'merge' && <button type="button" className="dsw-btn-secondary sa2-btn-sm"
          onClick={() => actions.open(worker.workerId)}><FileText size={13}/>{tr('查看冲突', 'View conflict')}</button>}
        <button type="button" className="dsw-btn-secondary sa2-btn-sm" onClick={() => actions.open(worker.workerId)}>
          <FileText size={13}/>{tr('详情', 'Details')}
        </button>
        {batch && <button type="button" className="dsw-btn-secondary sa2-btn-sm" onClick={() => onOpenBatch(batch.batchId)}>
          {tr('批次报告', 'Batch report')}
        </button>}
      </div>
    )}
    {replyOpen && reason !== 'answer' && <small className="sa2-muted">{workerTurns(worker)} · {question}</small>}
  </article>
}

export function WorkerLine({worker, actions}: {worker: WorkerRow; actions: CardActions}) {
  const status = workerStatus(worker)
  return <div className={`sa2-worker-line${worker.needsHuman ? ' is-attention' : ''}`}>
    <SaStatus status={status}/>
    <strong className="sa2-worker-name" title={worker.name}>{worker.name}</strong>
    <span className="sa2-worker-task" title={worker.task}>{worker.task}</span>
    <span className="sa2-worker-meta">{workerTurns(worker)}</span>
    <button type="button" className="sa2-link" onClick={() => actions.open(worker.workerId)}>{tr('详情', 'Details')}</button>
  </div>
}

export function BatchCard({batch, workers, actions, expanded, onToggle, onReport, onRetrySummary, retrying, onBlueprint}: {
  batch: BatchRow
  workers: WorkerRow[]
  actions: CardActions
  expanded: boolean
  onToggle: () => void
  onReport: () => void
  onBlueprint?: () => void
  onRetrySummary?: () => void
  retrying?: boolean
}) {
  const progress = summarizeBatchProgress(batch, workers)
  const folder = shortFolderName(batch.cwd)
  const elapsed = batch.createdAt > 0 && batch.finishedAt >= batch.createdAt ? formatDuration(batch.finishedAt - batch.createdAt) : ''
  const goal = summarizeGoal(batch.userGoal) || tr('未命名任务', 'Untitled task')
  const needs = workers.filter(w => w.needsHuman).length
  const running = workers.filter(w => workerStatus(w) === 'running').length
  const queued = workers.filter(w => workerStatus(w) === 'queued' || workerStatus(w).startsWith('waiting_')).length
  const done = workers.filter(w => workerStatus(w) === 'done').length
  const groups = stageGroups(workers)
  const attention = workers.filter(w => w.needsHuman)
  const active = workers.filter(w => !w.needsHuman && ['running', 'queued', 'waiting_stage', 'waiting_dependency'].includes(workerStatus(w)))
  const shown = [...attention, ...active].slice(0, 4)
  const state = needs > 0 ? 'awaiting_answer' : running > 0 ? 'running' : queued > 0 ? 'queued' : batch.status

  return <article className={`sa2-card sa2-batch${expanded ? ' is-open' : ''}`} aria-label={goal}>
    <header className="sa2-batch-head">
      <button type="button" className="sa2-batch-toggle" aria-expanded={expanded} onClick={onToggle}>
        {expanded ? <ChevronDown size={15}/> : <ChevronRight size={15}/>}
        <SaStatus status={state}/>
        <strong className="sa2-batch-goal" title={batch.userGoal}>{goal}</strong>
      </button>
      <div className="sa2-batch-meta">
        {folder && <span className="sa2-chip"><Folder size={11}/>{folder}</span>}
        {elapsed && <span className="sa2-chip"><Clock size={11}/>{elapsed}</span>}
        {needs > 0 && <span className="sa2-chip sa2-tone-warn">{tr('需要你', 'Needs you')} {needs}</span>}
        {running > 0 && <span className="sa2-chip sa2-tone-active">{tr('运行', 'Running')} {running}</span>}
        {queued > 0 && <span className="sa2-chip">{tr('排队', 'Queued')} {queued}</span>}
        {done > 0 && <span className="sa2-chip">{tr('完成', 'Done')} {done}/{workers.length || batch.workerCount}</span>}
        <span className="sa2-chip">{batch.workerCount} Workers</span>
        <BatchTotals batch={batch}/>
      </div>
    </header>
    <div className="sa2-batch-progress"><ProgressBar counts={progress} size="sm"/></div>
    {expanded && (
      <div className="sa2-batch-body">
        {shown.length > 0 ? (
          <div className="sa2-worker-list">
            {groups.map(([stage, group]) => {
              const rows = group.filter(w => shown.includes(w))
              if (!rows.length) return null
              return <div className="sa2-stage-group" key={stage}>
                <span className="sa2-stage-chip">{`S${stage}`}</span>
                {rows.map(worker => <WorkerLine key={worker.workerId} worker={worker} actions={actions}/>)}
              </div>
            })}
            {workers.length > shown.length && <small className="sa2-muted">{tr('其余 {n} 个 Worker 请在批次报告中查看', '{n} more workers in the batch report').replace('{n}', String(workers.length - shown.length))}</small>}
          </div>
        ) : <p className="sa2-muted">{tr('暂无活跃 Worker', 'No active workers')}</p>}
      </div>
    )}
    <footer className="sa2-batch-actions">
      {onBlueprint && <button type="button" className="sa2-link" onClick={onBlueprint}>{tr('查看蓝图', 'Blueprint')}</button>}
      <button type="button" className="dsw-btn-secondary sa2-btn-sm" onClick={onReport}><FileText size={13}/>{tr('报告', 'Report')}</button>
      {batch.status === 'save_failed' && onRetrySummary && <button type="button" className="dsw-btn-secondary sa2-btn-sm" disabled={retrying} onClick={onRetrySummary}>{tr('重试汇总', 'Retry summary')}</button>}
      <span className="sa2-grow"/>
      <button type="button" className="dsw-btn-secondary sa2-btn-sm" onClick={onToggle}>{expanded ? tr('收起', 'Collapse') : tr('展开', 'Expand')}</button>
    </footer>
  </article>
}

export function CompletedRow({batch, onReport, onBlueprint}: {batch: BatchRow; onReport: () => void; onBlueprint?: () => void}) {
  const goal = summarizeGoal(batch.userGoal) || tr('未命名任务', 'Untitled task')
  const elapsed = batch.createdAt > 0 && batch.finishedAt >= batch.createdAt ? formatDuration(batch.finishedAt - batch.createdAt) : ''
  return <div className="sa2-completed-row">
    <SaStatus status={batch.status}/>
    <span className="sa2-completed-goal" title={batch.userGoal}>{goal}</span>
    <span className="sa2-muted">{batch.counts.done ?? 0}/{batch.workerCount}</span>
    {elapsed && <span className="sa2-muted">{elapsed}</span>}
    {onBlueprint && <button type="button" className="sa2-link" onClick={onBlueprint}>{tr('查看蓝图', 'Blueprint')}</button>}
    <button type="button" className="sa2-link" onClick={onReport}>{tr('报告', 'Report')}</button>
  </div>
}
