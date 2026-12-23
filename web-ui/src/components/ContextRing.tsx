import { useEffect, useId, useRef, useState } from 'react'
import { tr, useLanguage } from '../i18n'
import { formatContextTokens, resolveContextWindow } from './sidebarTime'
import './ContextRing.css'

export { formatContextTokens, resolveContextWindow }

export interface ContextRingProps {
  usedTokens: number
  contextWindow: number
  canCompact?: boolean
  onCompact?: () => void
}

const RADIUS = 7
const CIRCUMFERENCE = 2 * Math.PI * RADIUS

export function ContextRing({ usedTokens, contextWindow, canCompact = false, onCompact }: ContextRingProps) {
  useLanguage()
  const [open, setOpen] = useState(false)
  const [pinned, setPinned] = useState(false)
  const wrapRef = useRef<HTMLDivElement>(null)
  const hideTimer = useRef<number | null>(null)
  const cardId = useId()

  const win = Math.max(1, Math.round(contextWindow || 200_000))
  const used = Math.max(0, Math.round(usedTokens || 0))
  const rawPct = Math.min(100, Math.max(0, (used / win) * 100))
  let pctUsed = Math.min(100, Math.max(0, Math.round(rawPct)))
  if (used > 0 && pctUsed === 0) pctUsed = 1
  const pctLeft = Math.max(0, 100 - pctUsed)
  const visibleArcPct = rawPct > 0.1 ? Math.max(3.4, rawPct) : 0
  const dashOffset = CIRCUMFERENCE * (1 - visibleArcPct / 100)
  const level = rawPct >= 85 ? 'high' : rawPct > 0.1 ? 'active' : 'idle'

  const clearHide = () => {
    if (hideTimer.current !== null) {
      window.clearTimeout(hideTimer.current)
      hideTimer.current = null
    }
  }
  const show = () => {
    clearHide()
    setOpen(true)
  }
  const scheduleHide = () => {
    if (pinned) return
    clearHide()
    hideTimer.current = window.setTimeout(() => setOpen(false), 160)
  }

  useEffect(() => {
    if (!open && !pinned) return
    const onPointerDown = (e: PointerEvent) => {
      if (!wrapRef.current?.contains(e.target as Node)) {
        setPinned(false)
        setOpen(false)
      }
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setPinned(false)
        setOpen(false)
      }
    }
    document.addEventListener('pointerdown', onPointerDown)
    window.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [open, pinned])

  useEffect(() => () => clearHide(), [])

  const pctLine = tr('已用 {used}%（剩余 {left}%）', '{used}% used ({left}% left)')
    .replace('{used}', String(pctUsed))
    .replace('{left}', String(pctLeft))
  const tokLine = tr('已用 {used} / {total} tokens', '{used} / {total} tokens used')
    .replace('{used}', formatContextTokens(used))
    .replace('{total}', formatContextTokens(win))
  const ariaLabel = tr('上下文窗口:', 'Context window:') + ' ' + pctLine + ' · ' + tokLine

  return (
    <div
      ref={wrapRef}
      className="ctx-ring-wrap"
      onMouseEnter={show}
      onMouseLeave={scheduleHide}
    >
      <button
        type="button"
        className="ctx-ring"
        aria-label={ariaLabel}
        aria-expanded={open}
        aria-controls={open ? cardId : undefined}
        data-ctx-pct={pctUsed}
        onFocus={show}
        onBlur={e => {
          if (!wrapRef.current?.contains(e.relatedTarget as Node)) scheduleHide()
        }}
        onClick={() => {
          clearHide()
          if (pinned) {
            setPinned(false)
            setOpen(false)
          } else {
            setPinned(true)
            setOpen(true)
          }
        }}
      >
        <svg width="22" height="22" viewBox="0 0 22 22" aria-hidden="true">
          <circle className="ctx-ring-track" cx="11" cy="11" r={RADIUS} />
          {visibleArcPct > 0 && (
            <circle
              className="ctx-ring-arc"
              data-level={level}
              cx="11"
              cy="11"
              r={RADIUS}
              strokeDasharray={CIRCUMFERENCE}
              strokeDashoffset={dashOffset}
              transform="rotate(-90 11 11)"
            />
          )}
        </svg>
      </button>
      {open && (
        <div
          id={cardId}
          className="ctx-hover-card"
          role="tooltip"
          onMouseEnter={show}
          onMouseLeave={scheduleHide}
        >
          <span className="ctx-hover-title">{tr('上下文窗口:', 'Context window:')}</span>
          <span className="ctx-hover-pct">{pctLine}</span>
          <span className="ctx-hover-tok">{tokLine}</span>
          {onCompact && (
            <button
              type="button"
              className="ctx-hover-compact"
              disabled={!canCompact || used <= 0}
              onClick={() => {
                setPinned(false)
                setOpen(false)
                onCompact()
              }}
            >
              {tr('压缩上下文', 'Compact context')}
            </button>
          )}
        </div>
      )}
    </div>
  )
}
