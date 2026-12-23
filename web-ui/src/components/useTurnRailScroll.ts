import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react'
import { turnAnchorId, turnAtReadingLine, type TurnRailEntry } from './turnRailData'

type ElementRef = RefObject<HTMLDivElement | null>
const FOLLOW_DISTANCE = 64

export function useTurnRailScroll(entries: TurnRailEntry[], viewport: ElementRef, content: ElementRef,
  follow: RefObject<boolean>) {
  const [activeId, setActiveId] = useState<string>()
  const [canScrollBottom, setCanScrollBottom] = useState(false)
  const shown = useRef<string | undefined>(undefined)
  const shownScrollBtn = useRef(false)
  const current = useRef(entries)
  const schedule = useRef<() => void>(() => {})
  const requested = useRef<{ id: string; top: number; moving: boolean } | null>(null)
  const toBottom = useRef<{ timer: number } | null>(null)

  function show(id?: string) {
    if (shown.current === id) return
    shown.current = id
    setActiveId(id)
  }

  function showScrollBtn(next: boolean) {
    if (shownScrollBtn.current === next) return
    shownScrollBtn.current = next
    setCanScrollBottom(next)
  }

  useLayoutEffect(() => {
    current.current = entries
    const jump = requested.current
    if (jump && !entries.some(entry => entry.id === jump.id)) requested.current = null
    schedule.current()
  }, [entries])

  useEffect(() => {
    const el = viewport.current, inner = content.current
    if (!el || !inner) return
    follow.current = true
    toBottom.current = null
    showScrollBtn(false)
    let frame = 0
    let lastScrollTop = el.scrollTop
    const maxScroll = () => Math.max(0, el!.scrollHeight - el!.clientHeight)
    const remaining = () => el!.scrollHeight - el!.clientHeight - el!.scrollTop

    function syncScrollBtn() {
      const dist = remaining()
      const max = maxScroll()
      showScrollBtn(!follow.current && !toBottom.current && dist > 60 && max > 60)
    }

    function update() {
      frame = 0
      const turns = current.current
      syncScrollBtn()
      if (requested.current) return
      if (!turns.length || follow.current) return show(turns.at(-1)?.id)
      const rect = el!.getBoundingClientRect()
      const index = turnAtReadingLine(turns.length, rect.top + rect.height * .55, i =>
        document.getElementById(turnAnchorId(turns[i].id))?.getBoundingClientRect().top ?? Infinity)
      show(turns[index]?.id)
    }

    function scheduleUpdate() {
      if (!frame) frame = requestAnimationFrame(update)
    }

    function clearToBottom(snap = false) {
      const pending = toBottom.current
      if (!pending) return
      window.clearTimeout(pending.timer)
      toBottom.current = null
      if (snap && follow.current) {
        el!.scrollTop = el!.scrollHeight
        lastScrollTop = el!.scrollTop
      }
    }

    function syncSize() {
      // ResizeObserver runs after layout, so no forced layout on token updates.
      if (follow.current) {
        if (toBottom.current && remaining() > FOLLOW_DISTANCE) {
          el!.scrollTo({ top: el!.scrollHeight, behavior: 'smooth' })
        } else {
          clearToBottom(false)
          el!.scrollTop = el!.scrollHeight
          lastScrollTop = el!.scrollTop
        }
      }
      scheduleUpdate()
    }

    function onScroll() {
      const curTop = el!.scrollTop
      if (toBottom.current) {
        lastScrollTop = curTop
        syncScrollBtn()
        return
      }
      const jump = requested.current
      if (jump && (jump.moving || Math.abs(curTop - jump.top) <= 1)) {
        if (Math.abs(curTop - jump.top) <= 1) jump.moving = false
        lastScrollTop = curTop
        syncScrollBtn()
        return
      }
      requested.current = null
      if (remaining() < FOLLOW_DISTANCE) {
        follow.current = true
      } else if (curTop < lastScrollTop - 1) {
        follow.current = false
      }
      lastScrollTop = curTop
      scheduleUpdate()
    }

    function stopTrackingJump() {
      requested.current = null
      clearToBottom(false)
    }

    function onScrollEnd() {
      lastScrollTop = el!.scrollTop
      if (toBottom.current) {
        clearToBottom(true)
        scheduleUpdate()
        return
      }
      // The browser can clamp the requested offset after a resize or scroll anchoring.
      if (requested.current?.moving) {
        requested.current.moving = false
        requested.current.top = el!.scrollTop
      }
      syncScrollBtn()
    }

    function onWheel(event: WheelEvent) {
      stopTrackingJump()
      if (event.deltaY < 0) {
        if (remaining() >= FOLLOW_DISTANCE) follow.current = false
        syncScrollBtn()
      } else if (event.deltaY > 0 && remaining() <= 1) {
        follow.current = true
        scheduleUpdate()
      }
    }

    function onKeyDown(event: KeyboardEvent) {
      if (event.target === el && ['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '].includes(event.key)) {
        stopTrackingJump()
        if (['ArrowUp', 'PageUp', 'Home'].includes(event.key) && remaining() >= FOLLOW_DISTANCE) {
          follow.current = false
          syncScrollBtn()
        } else if (['End', 'PageDown', 'ArrowDown'].includes(event.key) && remaining() <= 1) {
          follow.current = true
          scheduleUpdate()
        }
      }
    }

    schedule.current = scheduleUpdate
    const observer = new ResizeObserver(syncSize)
    observer.observe(el)
    observer.observe(inner)
    el.addEventListener('scroll', onScroll, { passive: true })
    el.addEventListener('scrollend', onScrollEnd)
    el.addEventListener('wheel', onWheel, { passive: true })
    el.addEventListener('pointerdown', stopTrackingJump)
    el.addEventListener('keydown', onKeyDown)
    el.scrollTop = el.scrollHeight
    lastScrollTop = el.scrollTop
    update()
    return () => {
      observer.disconnect()
      cancelAnimationFrame(frame)
      clearToBottom(false)
      schedule.current = () => {}
      requested.current = null
      el.removeEventListener('scroll', onScroll)
      el.removeEventListener('scrollend', onScrollEnd)
      el.removeEventListener('wheel', onWheel)
      el.removeEventListener('pointerdown', stopTrackingJump)
      el.removeEventListener('keydown', onKeyDown)
    }
  }, [viewport, content, follow])

  function jump(id: string) {
    const el = viewport.current
    const anchor = document.getElementById(turnAnchorId(id))
    if (!el || !anchor || !el.contains(anchor)) return
    if (toBottom.current) {
      window.clearTimeout(toBottom.current.timer)
      toBottom.current = null
    }
    const inset = parseFloat(getComputedStyle(el).paddingTop) || 0
    const top = Math.max(0, Math.min(el.scrollHeight - el.clientHeight,
      el.scrollTop + anchor.getBoundingClientRect().top - el.getBoundingClientRect().top - inset))
    const smooth = !window.matchMedia('(prefers-reduced-motion: reduce)').matches && Math.abs(el.scrollTop - top) > 1
    follow.current = false
    requested.current = { id, top, moving: smooth }
    show(id)
    el.scrollTo({ top, behavior: smooth ? 'smooth' : 'instant' })
    showScrollBtn(el.scrollHeight - el.clientHeight - top > 60 && el.scrollHeight - el.clientHeight > 60)
  }

  function scrollToBottom() {
    const el = viewport.current
    if (!el) return
    requested.current = null
    follow.current = true
    showScrollBtn(false)
    if (current.current.length) show(current.current.at(-1)?.id)
    if (toBottom.current) window.clearTimeout(toBottom.current.timer)
    const dist = el.scrollHeight - el.clientHeight - el.scrollTop
    const smooth = !window.matchMedia('(prefers-reduced-motion: reduce)').matches && dist > 1
    if (smooth) {
      const timer = window.setTimeout(() => {
        toBottom.current = null
        if (follow.current && viewport.current) {
          viewport.current.scrollTop = viewport.current.scrollHeight
        }
      }, 650)
      toBottom.current = { timer }
      el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' })
    } else {
      toBottom.current = null
      el.scrollTop = el.scrollHeight
    }
  }

  return { activeId, jump, scrollToBottom, canScrollBottom }
}
