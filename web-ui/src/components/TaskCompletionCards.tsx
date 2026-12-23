import { useEffect, type ReactNode } from 'react'
import { Check, X } from 'lucide-react'
import { tr, useLanguage } from '../i18n'
import './TaskCompletionCards.css'

export interface CompletionTarget {
  project: string
  sessionFile: string
}

export interface TaskCompletion extends CompletionTarget {
  id: string
  projectName: string
  title: string
  elapsedMs: number
  background: boolean
}

export function hasCompletionTarget(value: unknown): value is CompletionTarget {
  if (!value || typeof value !== 'object') return false
  const { project, sessionFile } = value as Partial<CompletionTarget>
  return typeof project === 'string' && !!project.trim() && typeof sessionFile === 'string' && !!sessionFile.trim()
}

export function formatElapsed(elapsedMs: number, locale: string) {
  const seconds = Math.max(0, elapsedMs) / 1000
  const sec = new Intl.NumberFormat(locale, { style: 'unit', unit: 'second', maximumFractionDigits: seconds < 10 ? 1 : 0 })
  const wholeSeconds = Math.floor(seconds)
  if (wholeSeconds < 60) return sec.format(seconds < 10 ? seconds : wholeSeconds)
  const min = new Intl.NumberFormat(locale, { style: 'unit', unit: 'minute' })
  return `${min.format(Math.floor(wholeSeconds / 60))} ${sec.format(wholeSeconds % 60)}`
}

interface CardProps {
  onDismiss: (id: string) => void
  onView: (card: TaskCompletion) => void
}

function CompletionCard({ card, onDismiss, onView, locale }: CardProps & { card: TaskCompletion; locale: string }) {
  const { id, projectName, title, elapsedMs, background } = card
  useEffect(() => {
    if (background) return
    const timer = window.setTimeout(() => onDismiss(id), 6500)
    return () => window.clearTimeout(timer)
  }, [background, id, onDismiss])

  return <li className="task-completion-card">
    <Check className="task-completion-check" size={18} aria-hidden="true" />
    <div className="task-completion-copy" role="status">
      <strong>{tr('任务已完成', 'Task completed')}{projectName ? ` · ${projectName}` : ''}</strong>
      <span className="task-completion-title" title={title}>{title || tr('对话任务', 'Chat task')}</span>
      <span className="task-completion-elapsed">{tr('用时 {duration}', 'Elapsed: {duration}').replace('{duration}', formatElapsed(elapsedMs, locale))}</span>
    </div>
    {background && hasCompletionTarget(card) && <button type="button" className="task-completion-view" onClick={() => onView(card)}>{tr('查看', 'View')}</button>}
    <button type="button" className="dsw-icon-btn task-completion-close" onClick={() => onDismiss(id)}
      aria-label={tr('关闭任务完成通知', 'Dismiss task completion notification')}>
      <X size={14} aria-hidden="true" />
    </button>
  </li>
}

export function TaskCompletionCards({ cards, children, ...actions }: CardProps & { cards: TaskCompletion[]; children?: ReactNode }) {
  const locale = useLanguage()
  if (!cards.length && !children) return null
  return <ul className="task-completion-stack">
    {children}
    {cards.map(card => <CompletionCard key={card.id} card={card} locale={locale} {...actions} />)}
  </ul>
}
