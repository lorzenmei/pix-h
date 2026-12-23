import { apiGet } from './client'
import type { ChatMessage } from './chat'

export interface HistoryPage {
  messages: any[]
  has_more?: boolean
  next_before?: string | null
  invalid_cursor?: boolean
}

export function fetchHistoryPage(file: string, before = ''): Promise<HistoryPage> {
  const params = new URLSearchParams({ file })
  if (before) params.set('before', before)
  return apiGet<HistoryPage>(`/api/session/messages?${params}`)
}

export function nextHistoryCursor(page: HistoryPage): string {
  if (!page.has_more) return ''
  return page.next_before || page.messages?.[0]?.entry_id || ''
}

function entryOf(m: ChatMessage): string | undefined {
  return ('entryId' in m ? m.entryId : undefined) || (m.id.startsWith('hist-') ? m.id.slice(5) : undefined)
}

function nativeKey(m: ChatMessage): string | undefined {
  return 'nativeAt' in m && m.nativeAt !== undefined ? `${m.role}:${m.nativeAt}` : undefined
}

/** Upgrade the persisted tail without replacing older pages or re-keying visible live bubbles. */
export function mergeHistoryTail(current: ChatMessage[], journal: ChatMessage[]): ChatMessage[] {
  if (!journal.length) return current
  if (!current.length) return journal
  const byEntry = new Map<string, number>()
  const byNativeTime = new Map<string, number[]>()
  current.forEach((m, i) => {
    const entry = entryOf(m)
    const key = nativeKey(m)
    if (entry) byEntry.set(entry, i)
    else if (key) byNativeTime.set(key, [...(byNativeTime.get(key) || []), i])
  })
  const used = new Set<number>()
  const journalIds = new Set(journal.map(entryOf))
  const stripEmbedded = (m: ChatMessage): ChatMessage => {
    if (m.role !== 'assistant') return m
    const parts = m.parts.filter(part => part.kind === 'tool' || !part.journalId || !journalIds.has(part.journalId))
    return parts.length === m.parts.length ? m : { ...m, parts }
  }
  let firstMatch = Infinity
  let lastModelMatch = -1
  const upgraded = journal.map(saved => {
    const entry = entryOf(saved)
    const key = nativeKey(saved)
    const match = (entry ? byEntry.get(entry) : undefined) ?? (key ? byNativeTime.get(key)?.find(i => !used.has(i)) : undefined)
    if (match === undefined) return saved
    used.add(match)
    firstMatch = Math.min(firstMatch, match)
    const old = current[match]
    if (saved.role === 'assistant' && old.role === 'assistant') {
      if (saved.journalResponse) lastModelMatch = Math.max(lastModelMatch, match)
      if (old.streaming) return stripEmbedded({ ...old, entryId: saved.entryId, checkpointId: saved.checkpointId })
      const residual = old.parts.filter(part => part.kind !== 'tool' && part.journalId && !journalIds.has(part.journalId))
      const sameModel = !saved.model || (saved.model === old.model && (!saved.provider || saved.provider === old.provider))
      return { ...saved, id: old.id, parts: residual.length ? [...saved.parts, ...residual] : saved.parts,
        ...(sameModel ? { model: saved.model ?? old.model, provider: saved.provider ?? old.provider,
          thinkingLevel: saved.thinkingLevel ?? old.thinkingLevel } : {}),
        // A journal message records an attempt, not the native retry/settlement outcome.
        ...(old.settled ? { ended: old.ended ?? saved.ended, runStartedAt: old.runStartedAt, elapsedMs: old.elapsedMs,
          settled: true, error: old.error } : 'pendingError' in old || old.liveActivity?.kind === 'retrying'
          ? { pendingError: old.pendingError, error: undefined, intermediate: old.intermediate,
              liveActivity: old.liveActivity, runStartedAt: old.runStartedAt } : {}) }
    }
    if (saved.role === 'user' && old.role === 'user') return { ...saved, id: old.id, text: old.text,
      steering: saved.steering || old.steering, imagePreviews: saved.imagePreviews || old.imagePreviews }
    return { ...saved, id: old.id }
  })
  const earliest = journal[0].at
  const older: ChatMessage[] = []
  const live: ChatMessage[] = []
  current.forEach((m, i) => {
    if (used.has(i)) return
    // Pi's projection can omit a failed attempt. Don't put it back after the newer result.
    if (i < lastModelMatch && m.role === 'assistant' && m.pendingError !== undefined) return
    if (entryOf(m)) {
      if (i < firstMatch && (Number.isFinite(firstMatch) || (earliest !== undefined && m.at !== undefined && m.at < earliest))) older.push(m)
      else if (m.id.startsWith('advisor-') || m.id.startsWith('changes-')) live.push(m)
    } else live.push(stripEmbedded(m))
  })
  return [...older, ...upgraded, ...live]
}

export function prependHistoryPage(current: ChatMessage[], earlier: ChatMessage[]): ChatMessage[] {
  const existing = new Set(current.map(m => entryOf(m) ?? m.id))
  return [...earlier.filter(m => !existing.has(entryOf(m) ?? m.id)), ...current]
}
