import { createContext, useContext, useRef, useState, type ReactNode } from 'react'
import { tr } from '../i18n'
import { PixDialog } from './PixDialog'
import './removal.css'

type Kind = 'chat' | 'plugin'
type Finish = () => void
type Confirm = (kind: Kind, subject: string) => Promise<Finish | null>
const RemovalContext = createContext<Confirm>(async () => null)
export const useRemoval = () => useContext(RemovalContext)

// The editor can be remounted when leaving the market or changing chats. Do not
// steal focus from a search box, another dialog or a control the user selected.
export function focusIdleComposer() {
  if (document.activeElement !== document.body || document.querySelector('dialog[open]')) return
  document.querySelector<HTMLElement>('.composer-textarea .cm-content')?.focus({ preventScroll: true })
}

// A DOM dialog keeps Electron's native window/IME focus intact. Only confirmation
// is modal; the progress indicator survives navigation away from the market.
export function RemovalProvider({ children }: { children: ReactNode }) {
  const [prompt, setPrompt] = useState<{ kind: Kind; subject: string } | null>(null)
  const answer = useRef<((finish: Finish | null) => void) | null>(null)
  const [pending, setPending] = useState<Map<string, Kind>>(() => new Map())
  const confirm: Confirm = (kind, subject) => new Promise(resolve => {
    if (answer.current || pending.has(`${kind}:${subject}`)) return resolve(null)
    answer.current = resolve
    setPrompt({ kind, subject })
  })
  function decide(yes: boolean) {
    if (!prompt || !answer.current) return
    const resolve = answer.current
    answer.current = null
    setPrompt(null)
    const { kind, subject } = prompt
    if (kind === 'chat') requestAnimationFrame(focusIdleComposer)
    if (!yes) return resolve(null)
    const key = `${kind}:${subject}`
    setPending(prev => new Map(prev).set(key, kind))
    resolve(() => setPending(prev => {
      const next = new Map(prev)
      next.delete(key)
      return next
    }))
  }
  const chat = prompt?.kind === 'chat'
  const title = chat ? tr('移入回收站', 'Move to trash') : tr('卸载插件', 'Uninstall plugin')
  return <RemovalContext.Provider value={confirm}>
    {children}
    {prompt && <PixDialog title={title} onClose={() => decide(false)}>
      <div className="pix-removal-confirm">
        <p>{chat ? tr('将此对话移入回收站？之后可在「对话管理 → 回收站」中恢复。', 'Move this chat to trash? You can restore it from Manage → Trash.')
          : tr(`确定卸载 ${prompt.subject}？`, `Uninstall ${prompt.subject}?`)}</p>
        <div className="pix-market-controls">
          <button className="dsw-btn-secondary" type="button" onClick={() => decide(false)}>{tr('取消', 'Cancel')}</button>
          <button className="dsw-btn-primary" type="button" data-confirm-removal onClick={() => decide(true)}>{title}</button>
        </div>
      </div>
    </PixDialog>}
    {pending.size > 0 && <div className="pix-removal-progress" role="status">
      {Array.from(new Set(pending.values())).map(kind => <span key={kind}>{kind === 'chat'
        ? tr('正在将对话移入回收站并刷新列表', 'Moving chat to trash and refreshing list')
        : tr('正在卸载并刷新插件', 'Uninstalling and refreshing plugins')}</span>)}
      <progress aria-label={tr('操作进行中', 'Working')} />
    </div>}
  </RemovalContext.Provider>
}
