import type { conversationTimeline } from '../api/turns'

export interface TurnRailEntry {
  id: string
  prompt: string
  answer: string
  busy: boolean
  attachment: boolean
}

export function turnRailEntries(timeline: ReturnType<typeof conversationTimeline>, busyId?: string): TurnRailEntry[] {
  const entries: TurnRailEntry[] = []
  for (const turn of timeline) {
    if (turn.kind !== 'turn' || !turn.user) continue
    const busy = turn.id === busyId
    entries.push({ id: turn.id, prompt: turn.user.text, answer: busy ? '' : turn.reply,
      busy, attachment: !!turn.user.imagePreviews?.length })
  }
  return entries
}

export function sameRailEntries(a: TurnRailEntry[], b: TurnRailEntry[]): boolean {
  return a.length === b.length && a.every((entry, i) => {
    const next = b[i]
    return entry.id === next.id && entry.prompt === next.prompt && entry.answer === next.answer &&
      entry.busy === next.busy && entry.attachment === next.attachment
  })
}

export function railExcerpt(text: string, limit: number): string {
  // Bound work before stripping common Markdown decorations; render all previews as plain text.
  const cleaned = text.trimStart().slice(0, 2048)
    .replace(/^\s*(?:#{1,6}|>+|[-+*])\s+/gm, '')
    .replace(/!?\[([^\]]+)\]\([^\n)]*\)/g, '$1')
    .replace(/\*\*|`/g, '').replace(/\s+/g, ' ').trim()
  const chars = Array.from(cleaned)
  return chars.length > limit ? chars.slice(0, limit).join('') + '…' : cleaned
}

/** Last turn beginning before the viewport's reading line. Only inspect O(log n) anchors. */
export function turnAtReadingLine(count: number, line: number, topAt: (index: number) => number): number {
  let lo = 0, hi = count
  while (lo < hi) {
    const mid = (lo + hi) >>> 1
    if (topAt(mid) <= line) lo = mid + 1
    else hi = mid
  }
  return count ? Math.max(0, lo - 1) : -1
}

export function turnAnchorId(id: string) { return `task-${id}` }
