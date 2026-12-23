import { memo, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type RefObject } from 'react'
import { tr } from '../i18n'
import { railExcerpt, sameRailEntries, turnAnchorId, type TurnRailEntry } from './turnRailData'
import { useTurnRailScroll } from './useTurnRailScroll'
import './TurnRail.css'

interface TurnRailProps {
  entries: TurnRailEntry[]
  viewport: RefObject<HTMLDivElement | null>
  content: RefObject<HTMLDivElement | null>
  follow: RefObject<boolean>
  locale: string
  scrollToBottomRef?: RefObject<(() => void) | null>
  onScrollBottomChange?: (visible: boolean) => void
}

function reveal(track: HTMLElement, tick: HTMLElement) {
  const top = tick.offsetTop
  if (top < track.scrollTop) track.scrollTop = top
  else if (top + tick.offsetHeight > track.scrollTop + track.clientHeight) {
    track.scrollTop = top + tick.offsetHeight - track.clientHeight
  }
}

function title(entry: TurnRailEntry) {
  const firstLine = entry.prompt.trimStart().split(/\r?\n/, 1)[0]
  return railExcerpt(firstLine, 48) || (entry.attachment ? tr('截图附件', 'Screenshot attachment') : tr('空消息', 'Empty message'))
}

export const TurnRail = memo(function TurnRail({
  entries,
  viewport,
  content,
  follow,
  locale,
  scrollToBottomRef,
  onScrollBottomChange,
}: TurnRailProps) {
  const { activeId, jump, scrollToBottom, canScrollBottom } = useTurnRailScroll(entries, viewport, content, follow)
  useEffect(() => {
    if (scrollToBottomRef) scrollToBottomRef.current = scrollToBottom
    return () => {
      if (scrollToBottomRef && scrollToBottomRef.current === scrollToBottom) scrollToBottomRef.current = null
    }
  })
  useEffect(() => {
    onScrollBottomChange?.(canScrollBottom)
  }, [canScrollBottom, onScrollBottomChange])
  const rail = useRef<HTMLElement>(null)
  const track = useRef<HTMLDivElement>(null)
  const card = useRef<HTMLDivElement>(null)
  const tooltipId = useId()
  const [hovered, setHovered] = useState<string>()
  const [focused, setFocused] = useState<string>()
  const [dismissed, setDismissed] = useState(false)
  const indexById = useMemo(() => new Map(entries.map((entry, index) => [entry.id, index])), [entries])
  const labels = useMemo(() => entries.map((entry, index) =>
    tr('第 {n} 轮：{title}', 'Turn {n}: {title}').replace('{n}', String(index + 1)).replace('{title}', () => title(entry))
  ), [entries, locale])
  const selected = hovered ?? focused
  const previewIndex = dismissed || !selected ? -1 : indexById.get(selected) ?? -1
  const preview = entries[previewIndex]
  const current = activeId && indexById.has(activeId) ? activeId : entries.at(-1)?.id
  const tabbable = focused && indexById.has(focused) ? focused : current

  useLayoutEffect(() => {
    if (!current) return
    const list = track.current, button = list?.children.item(indexById.get(current)!)
    if (list && button instanceof HTMLElement && !list.matches(':hover, :focus-within')) reveal(list, button)
  }, [indexById, current])

  useLayoutEffect(() => {
    if (!preview) return
    const host = rail.current, list = track.current, tooltip = card.current
    const tick = list?.children.item(previewIndex)
    if (!host || !list || !tooltip || !tick) return
    function position() {
      const { top, height } = host!.getBoundingClientRect()
      const bounds = list!.getBoundingClientRect()
      const target = tick!.getBoundingClientRect()
      const y = target.top + target.height / 2
      tooltip!.style.visibility = y >= bounds.top && y <= bounds.bottom ? 'visible' : 'hidden'
      tooltip!.style.top = `${Math.max(4, Math.min(height - tooltip!.offsetHeight - 4, y - top - tooltip!.offsetHeight / 2))}px`
    }
    const observer = new ResizeObserver(position)
    observer.observe(host)
    observer.observe(tooltip)
    position()
    list.addEventListener('scroll', position, { passive: true })
    const escape = (event: globalThis.KeyboardEvent) => {
      if (event.key === 'Escape' && !event.defaultPrevented) setDismissed(true)
    }
    document.addEventListener('keydown', escape)
    return () => {
      observer.disconnect()
      list.removeEventListener('scroll', position)
      document.removeEventListener('keydown', escape)
    }
  }, [preview, previewIndex])

  function navigate(event: KeyboardEvent<HTMLDivElement>) {
    const button = (event.target as HTMLElement).closest<HTMLButtonElement>('button[data-turn-id]')
    const index = indexById.get(button?.dataset.turnId ?? '')
    if (index === undefined) return
    const next = ({ ArrowUp: index - 1, ArrowDown: index + 1, Home: 0, End: entries.length - 1 })[event.key]
    if (next === undefined) return
    event.preventDefault()
    const targetIndex = Math.min(entries.length - 1, Math.max(0, next))
    const target = event.currentTarget.children.item(targetIndex)
    if (!(target instanceof HTMLElement)) return
    reveal(event.currentTarget, target)
    target.focus({ preventScroll: true })
    setHovered(undefined)
    setFocused(entries[targetIndex].id)
    setDismissed(false)
  }

  if (!entries.length) return null
  return <nav className="turn-rail" aria-label={tr('对话轮次导航', 'Conversation turns')} ref={rail}>
    <div className="turn-rail-track" ref={track} onKeyDown={navigate} onPointerLeave={() => setHovered(undefined)}>
      {entries.map((entry, index) => <button key={entry.id} type="button" className="turn-rail-tick"
        data-turn-id={entry.id} tabIndex={entry.id === tabbable ? 0 : -1}
        aria-label={labels[index]}
        aria-current={entry.id === current ? 'location' : undefined}
        aria-controls={turnAnchorId(entry.id)} aria-describedby={entry.id === preview?.id ? tooltipId : undefined}
        onPointerEnter={event => {
          if (event.pointerType !== 'touch') { setHovered(entry.id); setDismissed(false) }
        }} onPointerLeave={() => setHovered(id => id === entry.id ? undefined : id)}
        onFocus={event => {
          if (event.currentTarget.matches(':focus-visible')) { setFocused(entry.id); setDismissed(false) }
        }} onBlur={() => setFocused(undefined)} onClick={() => jump(entry.id)}/>) }
    </div>
    {preview && <div className="turn-rail-preview" role="tooltip" id={tooltipId} ref={card}>
      <strong>{title(preview)}</strong>
      <span>{preview.busy ? tr('进行中', 'In progress') :
        railExcerpt(preview.answer, 140) || tr('暂无最终回答', 'No final answer')}</span>
    </div>}
  </nav>
}, (previous, next) => previous.locale === next.locale && previous.viewport === next.viewport &&
  previous.content === next.content && previous.follow === next.follow &&
  previous.scrollToBottomRef === next.scrollToBottomRef &&
  previous.onScrollBottomChange === next.onScrollBottomChange && sameRailEntries(previous.entries, next.entries))
