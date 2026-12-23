import { AlertTriangle, X } from 'lucide-react'
import { tr } from '../i18n'
import { formatContextTokens } from './sidebarTime'
import './TaskCompletionCards.css'
import './ContextHintCard.css'

export type ContextHintVariant = 'compact' | 'new-session'

export interface ContextHint {
  variant: ContextHintVariant
  /** Used context divided by window capacity at evaluation time. */
  ratio: number
  tokens: number
}

interface HintCopy {
  title: string
  body: string
  action: string
}

export const CONTEXT_HINT_THRESHOLDS = { compact: 0.8, newSession: 0.5, newSessionTokens: 250_000 }

function copyFor(variant: ContextHintVariant): HintCopy {
  if (variant === 'compact') {
    return {
      title: tr('当前对话上下文已接近窗口上限', 'This chat is near its context-window limit'),
      body: tr('继续当前任务可先压缩历史；如果要换任务，可以在当前工程新开对话。',
        'Compact the history to continue this task, or start a new chat in this project for a different task.'),
      action: tr('压缩上下文', 'Compact context'),
    }
  }
  return {
    title: tr('本对话已积累较多上下文', 'This chat has accumulated a lot of context'),
    body: tr('如果接下来是新任务，建议在当前工程新开对话，避免继续携带这段历史。',
      'If your next task is unrelated, start a new chat in this project to avoid carrying this history forward.'),
    action: tr('新开对话', 'New chat'),
  }
}

interface CardProps {
  hint: ContextHint
  busy?: boolean
  onDismiss: () => void
  onCompact?: () => void
  onNewSession?: () => void
}

export function ContextHintCard({ hint, busy = false, onDismiss, onCompact, onNewSession }: CardProps) {
  const { title, body, action } = copyFor(hint.variant)
  const percent = Math.round(hint.ratio * 100)
  const act = (callback?: () => void) => {
    if (busy || !callback) return
    onDismiss()
    callback()
  }
  const busyTitle = busy ? tr('等待当前任务结束', 'Waiting for the current task to finish') : undefined
  return <li className="task-completion-card context-hint-card" data-variant={hint.variant}>
    <AlertTriangle className="task-completion-check" size={18} aria-hidden="true" />
    <div className="task-completion-copy">
      <div role="status">
        <strong>{title}</strong>
        <span className="context-hint-body">{formatContextTokens(hint.tokens)} token · {percent}%</span>
        <span className="context-hint-body">{body}</span>
      </div>
      <div className="context-hint-actions">
        {hint.variant === 'compact' && <button type="button" className="task-completion-view"
          onClick={() => act(onCompact)} disabled={busy || !onCompact} title={busyTitle}>{action}</button>}
        <button type="button" className="task-completion-view"
          onClick={() => act(onNewSession)} disabled={busy || !onNewSession} title={busyTitle}>
          {hint.variant === 'new-session' ? action : tr('新开对话', 'New chat')}
        </button>
      </div>
    </div>
    <button type="button" className="dsw-icon-btn task-completion-close" onClick={onDismiss}
      aria-label={tr('关闭上下文提示', 'Dismiss context hint')}>
      <X size={14} aria-hidden="true" />
    </button>
  </li>
}
