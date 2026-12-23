import { useLayoutEffect, useRef, type RefObject } from 'react'

type Anchor = { node: HTMLElement; offset: number }

/** Prepend whole turns without moving the reader. Measure document-relative offsets:
 * scrolling while a slow page is in flight must not be undone by the correction. */
export function useEarlierHistory(viewport: RefObject<HTMLDivElement | null>, follow: RefObject<boolean>,
  conversation: number, firstId: string | undefined, more: boolean, loading: boolean, request?: () => void) {
  const anchor = useRef<Anchor | null>(null)
  const attempted = useRef<string | undefined>(undefined)
  const lastTop = useRef(Infinity)
  const release = useRef<() => void>(() => {})

  useLayoutEffect(() => {
    attempted.current = undefined
    // Bottom positioning on mount may be coalesced with the first user scroll.
    lastTop.current = Infinity
    return () => release.current()
  }, [conversation])

  function load(automatic = false) {
    const el = viewport.current
    if (!el || loading || !request || !more || !firstId) return
    // A failed page stays manually retryable, never retried on every scroll event.
    if (automatic && attempted.current === firstId) return
    attempted.current = firstId
    release.current()
    const edge = el.getBoundingClientRect().top
    const node = Array.from(el.querySelectorAll<HTMLElement>('[data-turn-key]'))
      .find(item => item.getBoundingClientRect().bottom > edge)
    if (node) {
      follow.current = false
      // Do not let Chromium apply another correction on top of ours.
      el.style.overflowAnchor = 'none'
      anchor.current = { node, offset: node.getBoundingClientRect().top - edge + el.scrollTop }
      release.current = () => { anchor.current = null; el.style.removeProperty('overflow-anchor') }
    }
    request()
  }

  useLayoutEffect(() => {
    const el = viewport.current, saved = anchor.current
    if (loading || !el || !saved) return
    if (!saved.node.isConnected || follow.current) { release.current(); return }
    const compensate = () => {
      if (anchor.current !== saved) return
      if (follow.current || !saved.node.isConnected) { release.current(); return }
      const next = saved.node.getBoundingClientRect().top - el.getBoundingClientRect().top + el.scrollTop
      const delta = next - saved.offset
      saved.offset = next
      if (Math.abs(delta) > 0.5) el.scrollTop += delta
      lastTop.current = el.scrollTop
    }
    compensate()
    // Keep compensating late layout (images, code, change cards) briefly, then hand
    // anchoring back to the browser. Explicit navigation always wins.
    const observer = new ResizeObserver(compensate)
    observer.observe(saved.node.parentElement!)
    const reset = release.current
    const stop = () => {
      observer.disconnect()
      window.clearTimeout(timer)
      el.removeEventListener('pointerdown', stop)
      el.removeEventListener('keydown', stop)
      reset()
    }
    const timer = window.setTimeout(stop, 1500)
    el.addEventListener('pointerdown', stop)
    el.addEventListener('keydown', stop)
    release.current = stop
  }, [loading, firstId, more, conversation, viewport, follow])

  function onScroll() {
    const el = viewport.current
    if (!el) return
    const top = el.scrollTop, prev = lastTop.current
    lastTop.current = top
    if (top < prev && top < Math.max(320, el.clientHeight * 1.25) &&
        el.scrollHeight - el.clientHeight - top > 64) load(true)
  }
  return { loadEarlier: () => load(), onScroll }
}
