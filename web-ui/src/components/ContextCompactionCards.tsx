import { useEffect, useState } from 'react'
import { AlertTriangle, Check, CircleSlash, LoaderCircle, X } from 'lucide-react'
import { tr, useLanguage } from '../i18n'
import { formatElapsed, hasCompletionTarget, type CompletionTarget } from './TaskCompletionCards'
import './ContextCompactionCards.css'

export interface ContextCompaction extends CompletionTarget {
  id: string
  title: string
  status: 'running' | 'done' | 'failed' | 'cancelled'
  phase?: 'preparing' | 'queued' | 'summarizing' | 'retrying' | 'saving' | 'cancelling'
  retryAttempt?: number
  maxRetryAttempts?: number
  retryDelayMs?: number
  startedAt: number
  finishedAt?: number
  error?: string
}

export function isContextCompaction(value: unknown): value is ContextCompaction {
  if (!hasCompletionTarget(value)) return false
  const job = value as Partial<ContextCompaction>
  return typeof job.id === 'string' && !!job.id && typeof job.title === 'string' && Number.isFinite(job.startedAt) &&
    (job.status === 'running' || ((job.status === 'done' || job.status === 'failed' || job.status === 'cancelled') &&
      Number.isFinite(job.finishedAt) && (job.error === undefined || typeof job.error === 'string')))
}

const LONG_WAIT_MS = 3 * 60 * 1000

function phaseText(job: ContextCompaction, locale: string) {
  switch (job.phase) {
    case 'preparing': return tr('正在准备', 'Preparing')
    case 'queued': return tr('正在排队', 'Queued')
    case 'summarizing': return tr('正在生成摘要', 'Summarizing')
    case 'saving': return tr('正在确认摘要已写入', 'Confirming saved summary')
    case 'cancelling': return tr('正在取消', 'Cancelling')
    case 'retrying': {
      const { retryAttempt, maxRetryAttempts, retryDelayMs } = job
      let text = tr('正在重试', 'Retrying')
      if (Number.isInteger(retryAttempt) && (retryAttempt ?? 0) > 0) {
        text += ` ${retryAttempt}`
        if (Number.isInteger(maxRetryAttempts) && (maxRetryAttempts ?? 0) > 0) text += `/${maxRetryAttempts}`
      }
      if (retryDelayMs !== undefined && Number.isFinite(retryDelayMs) && retryDelayMs >= 0) {
        text += ' · ' + tr('重试间隔：{duration}', 'Retry delay: {duration}').replace('{duration}', formatElapsed(retryDelayMs, locale))
      }
      return text
    }
    default: return ''
  }
}

export function ContextCompactionCards({ jobs, isCurrent, onView, onRetry, onCancel, canRetry }: {
  jobs: ContextCompaction[]
  isCurrent: (job: ContextCompaction) => boolean
  onView: (job: ContextCompaction) => void
  onRetry: () => void
  onCancel: (job: ContextCompaction) => void
  canRetry: boolean
}) {
  const locale = useLanguage()
  const [dismissed, setDismissed] = useState<string[]>([])
  const [now, setNow] = useState(() => Date.now())
  const key = (job: ContextCompaction) => `${job.id}:${job.status}`
  const visible = jobs.filter(job => !dismissed.includes(key(job)) &&
    (job.status !== 'done' || now - (job.finishedAt ?? now) < 9000))
  const ticking = visible.some(job => job.status === 'running' || job.status === 'done')
  useEffect(() => {
    if (!ticking) return
    setNow(Date.now())
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [ticking])

  return <>{visible.map(job => {
    const pending = job.status === 'running'
    const failed = job.status === 'failed'
    const cancelled = job.status === 'cancelled'
    const Icon = pending ? LoaderCircle : failed ? AlertTriangle : cancelled ? CircleSlash : Check
    const title = job.title || tr('对话', 'Chat')
    const phase = pending ? phaseText(job, locale) : ''
    const elapsed = (pending ? now : job.finishedAt ?? now) - job.startedAt
    return <li key={job.id} className="task-completion-card context-compaction-card" data-status={job.status}>
      <Icon className="task-completion-check" size={18} aria-hidden="true" />
      <div className="task-completion-copy">
        <div className="context-compaction-status" role="status">
          <strong>{pending ? tr('正在压缩上下文', 'Compacting context') : failed
            ? tr('上下文压缩失败', 'Context compaction failed') : cancelled
            ? tr('上下文压缩已取消', 'Context compaction cancelled') : tr('上下文压缩已完成', 'Context compacted')}</strong>
          {phase && <span className="context-compaction-phase">{phase}</span>}
        </div>
        <span className="task-completion-title" title={title}>{title}</span>
        <span className="task-completion-elapsed">{tr('用时 {duration}', 'Elapsed: {duration}')
          .replace('{duration}', formatElapsed(elapsed, locale))}</span>
        {pending && elapsed >= LONG_WAIT_MS && <span className="context-compaction-hint">{tr('压缩耗时比平时更长，仍在进行。', 'This is taking longer than usual, but is still running.')}</span>}
        {failed && job.error && <span className="context-compaction-error">{job.error}</span>}
      </div>
      <div className="context-compaction-actions">
        {failed && isCurrent(job)
          ? <button type="button" className="task-completion-view" disabled={!canRetry} onClick={onRetry}>{tr('重试', 'Retry')}</button>
          : <button type="button" className="task-completion-view" onClick={() => onView(job)}>{tr('查看对话', 'View chat')}</button>}
        {pending && <button type="button" className="task-completion-view context-compaction-cancel"
          aria-label={tr('取消压缩：{title}', 'Cancel compaction for {title}').replace('{title}', () => title)}
          disabled={job.phase === 'cancelling'} onClick={() => onCancel(job)}>{tr('取消压缩', 'Cancel')}</button>}
      </div>
      <button type="button" className="dsw-icon-btn task-completion-close" aria-label={tr('隐藏压缩通知', 'Hide compaction notification')}
        onClick={() => setDismissed(prev => [...prev.slice(-127), key(job)])}><X size={14} aria-hidden="true" /></button>
    </li>
  })}</>
}
