import { advisorUsageFrom, guidedMessage, assistantError, assistantParts, contentText, extractChangeIds, extractUsage, isIntermediate, newTool, resultContent, timestamp,
  type AssistantMessage, type AssistantPart, type ChatMessage, type LiveActivity, type TextMessage, type TextPart } from './chat'

/** Port of native Pix `_extract_streaming_tool_name`: supports toolName, toolCall.name, and partial.content[idx].name. */
export function extractStreamingToolName(ev: any): string {
  const direct = typeof ev?.toolName === 'string' ? ev.toolName.trim() : ''
  if (direct) return direct
  const tcName = typeof ev?.toolCall?.name === 'string' ? ev.toolCall.name.trim() : ''
  if (tcName) return tcName
  const list = ev?.partial?.content
  if (Array.isArray(list)) {
    const idx = ev?.contentIndex
    if (Number.isInteger(idx) && idx >= 0 && idx < list.length) {
      const blk = list[idx]
      if (blk && typeof blk.name === 'string' && blk.name.trim()) return blk.name.trim()
    }
    for (let i = list.length - 1; i >= 0; i--) {
      const blk = list[i]
      if (blk?.type === 'toolCall' && typeof blk.name === 'string' && blk.name.trim()) return blk.name.trim()
    }
  }
  return ''
}

export function formatToolCallBytes(chars: number): string {
  return chars >= 1024 ? `${(chars / 1024).toFixed(1)} KB` : `${Math.max(0, Math.floor(chars))} B`
}

function positiveInt(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0 ? value : undefined
}

function finalError(rec: any): string | undefined {
  return (typeof rec.finalError === 'string' && rec.finalError.trim()) || undefined
}

/** Only target assistant items in the current user turn, including over inline notices. */
function assistantIndex(messages: ChatMessage[], toolId?: string): number {
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i]
    if (m.role === 'user' && !m.steering) break
    if (m.role === 'assistant' && (!toolId || m.parts.some(p => p.kind === 'tool' && p.id === toolId))) return i
  }
  return -1
}

function finishParts(live: AssistantPart[], declared: AssistantPart[]): AssistantPart[] {
  // Canonical message_end order, with runtime output and any event-only steps kept.
  const kinds = new Set(declared.map(p => p.kind))
  const liveTools = new Map(live.filter(p => p.kind === 'tool').map(p => [p.id, p]))
  const declaredTools = new Set(declared.filter(p => p.kind === 'tool').map(p => p.id))
  const merged = declared.map(part => {
    const previous = part.kind === 'tool' ? liveTools.get(part.id) : undefined
    return previous && part.kind === 'tool'
      ? { ...part, ...previous, name: part.name === 'tool' ? previous.name : part.name, args: part.args ?? previous.args }
      : part
  })
  // Keep event-only steps after their last reported neighbor, not before all recorded thinking.
  let cursor = 0
  for (const part of live) {
    const omitted = part.kind === 'tool' ? !declaredTools.has(part.id) : !kinds.has(part.kind)
    if (omitted) merged.splice(cursor++, 0, part)
    else {
      const pos = merged.findIndex(p => p.kind === part.kind && p.id === part.id)
      if (pos >= cursor) cursor = pos + 1
    }
  }
  return merged
}

function matchesPrompt(rendered: TextMessage, engineText: string): boolean {
  const text = rendered.text.split('\n📎 ')[0].trim()
  return text ? engineText === text || engineText.includes(text) : !!rendered.imagePreviews?.length
}

/** Queued/remote send notifications can arrive on either side of the Pi user echo. */
export function announceLiveUser(prev: ChatMessage[], announced: TextMessage): ChatMessage[] {
  for (let i = prev.length - 1; i >= 0; i--) {
    const message = prev[i]
    if (message.role !== 'user') continue
    if (message.engineEcho && !message.entryId && Math.abs((message.at ?? 0) - (announced.at ?? 0)) <= 10_000 &&
        matchesPrompt(announced, message.text)) {
      return prev.map((m, j) => j === i ? { ...message, engineEcho: false, text: announced.text,
        steering: message.steering || announced.steering, imagePreviews: announced.imagePreviews ?? message.imagePreviews } : m)
    }
    break
  }
  return [...prev, announced]
}

export function liveMessages(prev: ChatMessage[], rec: any, now = Date.now()): ChatMessage[] {
  const et = rec.type
  if (et === 'entry_appended') {
    const entry = rec.entry
    const journalId = typeof entry?.id === 'string' && entry.id ? `synthetic:${entry.id}#0` : undefined
    if (journalId && prev.some(m => 'entryId' in m && m.entryId === journalId)) return prev
    if (entry?.customType === 'pix-advisor-usage') {
      const data = entry.data || {}
      const usage = advisorUsageFrom(data)
      if (!usage) return prev
      const id = entry.id ? 'advisor-usage-' + String(entry.id) : crypto.randomUUID()
      return [...prev, { id, entryId: journalId, role: 'advisor_usage', at: now, ...usage }]
    }
    if (entry?.customType === 'pix-advisor-adopted') {
      const data = entry.data || {}
      const text = typeof data.text === 'string' ? data.text.trim() : ''
      if (!text) return prev
      const id = entry.id ? 'advisor-adopted-' + String(entry.id) : crypto.randomUUID()
      const part: TextPart = { kind: 'info', id, text, journalId, title: '已采纳 · 顾问介入' }
      const index = assistantIndex(prev)
      if (index >= 0) {
        const message = prev[index] as AssistantMessage
        if (message.parts.some(existing => existing.id === id)) return prev
        const next = [...prev]
        next[index] = { ...message, parts: [...message.parts, part] }
        return next
      }
      return [...prev, { id, entryId: journalId, role: 'assistant', at: now, parts: [part], streaming: false }]
    }
    if (entry?.customType === 'pix-advisor') {
      const data = entry.data || {}
      const id = entry.id ? 'advisor-' + String(entry.id) : crypto.randomUUID()
      const guided = guidedMessage(data, id, journalId, now)
      if (guided) return [...prev, guided]
      if (data.quiet === true) return prev
      const text = typeof data.text === 'string' ? data.text.trim() : ''
      if (!text) return prev
      const prefix = data.kind === 'initial' ? '顾问介入 · 任务总览'
        : data.kind === 'periodic_initial' ? '顾问介入 · 任务规划' : '顾问介入'
      const part: TextPart = {
        kind: 'info', id, text, journalId,
        title: `${prefix}${typeof data.model === 'string' && data.model ? ` · ${data.model}` : ''}`,
      }
      const index = assistantIndex(prev)
      if (index >= 0) {
        const message = prev[index] as AssistantMessage
        if (message.parts.some(existing => existing.id === id)) return prev
        const next = [...prev]
        next[index] = { ...message, parts: [...message.parts, part] }
        return next
      }
      return [...prev, { id, entryId: journalId, role: 'assistant', at: now, parts: [part], streaming: false }]
    }
    if (entry?.customType !== 'pix-turn-changes') return prev
    const changeIds = extractChangeIds(entry.data)
    if (!changeIds.length) return prev
    const id = entry.id ? 'changes-' + String(entry.id) : crypto.randomUUID()
    return [...prev, { id, entryId: journalId, role: 'turn_changes', at: now, changeIds }]
  }
  if (et === 'message_end' && rec.message?.role === 'user') {
    const nativeAt = timestamp(rec.message.timestamp)
    if (nativeAt === undefined) return prev
    const text = contentText(rec.message.content).trim()
    // Pair the engine echo with the renderer's optimistic send without changing its key or presentation.
    let i = prev.length - 1
    for (; i >= 0; i--) {
      const m = prev[i]
      if (m.role !== 'user') continue
      if (!m.entryId && m.nativeAt === undefined && Math.abs((m.at ?? 0) - nativeAt) <= 120_000 && matchesPrompt(m, text)) break
      if (m.nativeAt !== undefined || m.entryId) { i = -1; break }
    }
    if (i >= 0) return prev.map((m, j) => j === i && m.role === 'user' ? { ...m, nativeAt, steering: m.steering || rec.pixSteering === true } : m)
    if (prev.some(m => m.role === 'user' && m.nativeAt === nativeAt)) return prev
    if (!text) return prev
    return [...prev, { id: crypto.randomUUID(), role: 'user', at: nativeAt, nativeAt, text, engineEcho: true,
      steering: rec.pixSteering === true }]
  }
  const toolEvent = ['tool_execution_start', 'tool_execution_update', 'tool_execution_end'].includes(et)
  const retryEvent = et === 'auto_retry_start' || et === 'auto_retry_end'
  const statusEvent = retryEvent || et === 'auto_compaction_start' || et === 'auto_compaction_end'
  if (!toolEvent && !statusEvent && !['agent_start', 'message_start', 'message_update', 'message_end', 'agent_settled', 'assistant_snapshot'].includes(et)) return prev
  if (['message_start', 'message_end'].includes(et) && rec.message?.role !== 'assistant') return prev
  const ev = rec.assistantMessageEvent
  const handledUpdate = ['text_delta', 'thinking_start', 'thinking_delta', 'toolcall_start', 'toolcall_delta', 'toolcall_end']
  if (et === 'message_update' && !handledUpdate.includes(ev?.type)) return prev
  const toolId = toolEvent ? String(rec.toolCallId ?? '') : ''
  if (toolEvent && !toolId) return prev

  let i = toolId ? assistantIndex(prev, toolId) : -1
  if (i === -1) i = assistantIndex(prev)
  const last = i >= 0 ? prev[i] as AssistantMessage : undefined
  if (last?.settled && (et === 'agent_settled' || retryEvent)) return prev
  if (et === 'agent_settled' && !last && rec.outcome !== 'error' && !finalError(rec)) return prev
  const reuse = last && (toolEvent || statusEvent || et === 'agent_settled' || last.streaming)
  const m: AssistantMessage = reuse ? { ...last } : {
    id: crypto.randomUUID(), role: 'assistant', parts: [], streaming: !toolEvent && !statusEvent, at: now,
  }
  if (et === 'agent_start' || et === 'message_start') {
    if (et === 'agent_start') m.runStartedAt = timestamp(rec.runStartedAt) ?? m.runStartedAt
    m.liveActivity = { kind: 'waiting' }
  } else if (et === 'assistant_snapshot') {
    if (!Array.isArray(rec.parts)) return prev
    m.runStartedAt = timestamp(rec.runStartedAt) ?? m.runStartedAt
    const parts = [...m.parts]
    for (const part of rec.parts) {
      if (!part || (part.kind !== 'text' && part.kind !== 'thinking') || typeof part.id !== 'string' || typeof part.text !== 'string') continue
      const index = parts.findIndex(p => p.kind === part.kind && p.id === part.id)
      if (index < 0) parts.push(part)
      else parts[index] = part
    }
    m.parts = parts
    if (!m.liveActivity || m.liveActivity.kind === 'waiting') {
      const tail = parts.at(-1)
      m.liveActivity = { kind: tail?.kind === 'text' ? 'responding' : tail?.kind === 'thinking' ? 'thinking' : 'waiting' }
    }
  } else if (et === 'message_update') {
    const usage = extractUsage(rec.usage)
    if (usage) m.usage = usage
    const evType = ev.type
    if (evType === 'thinking_start') {
      m.liveActivity = { kind: 'thinking' }
    } else if (evType === 'toolcall_start') {
      const toolName = extractStreamingToolName(ev)
      m.liveActivity = { kind: 'toolcall', toolName, toolBytes: 0 }
    } else if (evType === 'toolcall_delta') {
      const deltaLen = typeof ev.delta === 'string' ? ev.delta.length : String(ev.delta ?? '').length
      const prevAct: LiveActivity | undefined = m.liveActivity
      const prevBytes = prevAct?.kind === 'toolcall' ? (prevAct.toolBytes ?? 0) : 0
      const toolName = extractStreamingToolName(ev) || (prevAct?.kind === 'toolcall' ? (prevAct.toolName || '') : '')
      m.liveActivity = { kind: 'toolcall', toolName, toolBytes: prevBytes + deltaLen }
    } else if (evType === 'toolcall_end') {
      const prevAct: LiveActivity | undefined = m.liveActivity
      const toolName = extractStreamingToolName(ev) || (prevAct?.kind === 'toolcall' ? (prevAct.toolName || '') : '')
      m.liveActivity = { kind: 'toolcall', toolName }
    } else {
      const kind = evType === 'text_delta' ? 'text' : 'thinking'
      const parts = [...m.parts]
      const tail = parts.at(-1)
      const id = Number.isInteger(ev.contentIndex) ? 'block-' + ev.contentIndex
        : tail?.kind === kind ? tail.id : 'block-' + parts.length
      const p = parts.findIndex(part => part.id === id && part.kind === kind)
      if (p < 0) parts.push({ kind, id, text: ev.delta || '' })
      else {
        const old = parts[p]
        if (old.kind !== 'tool') parts[p] = { ...old, text: old.text + (ev.delta || '') }
      }
      m.parts = parts
      m.liveActivity = { kind: kind === 'text' ? 'responding' : 'thinking' }
    }
  } else if (et === 'message_end') {
    const declared = assistantParts(rec.message.content)
    m.parts = finishParts(m.parts, declared)
    m.pendingError = assistantError(rec.message)
    m.intermediate = rec.message.pixGuidedInterim === true || m.pendingError !== undefined || isIntermediate(rec.message.stopReason, declared)
    const usage = extractUsage(rec.message?.usage ?? rec.usage)
    if (usage) m.usage = usage
    m.ended = now
    m.nativeAt = timestamp(rec.message.timestamp)
    m.streaming = false
    if (!m.intermediate || m.pendingError !== undefined) m.liveActivity = undefined
    // Which model actually produced this message (may change mid-conversation).
    if (typeof rec.message.provider === 'string' && rec.message.provider) m.provider = rec.message.provider
    if (typeof rec.message.model === 'string' && rec.message.model) m.model = rec.message.model
    if (typeof rec.message.thinkingLevel === 'string' && rec.message.thinkingLevel) m.thinkingLevel = rec.message.thinkingLevel
  } else if (et === 'agent_settled') {
    // Accept only an integral millisecond timestamp on the local clock; don't coerce seconds or strings.
    const settledAt: unknown = rec.settledAt
    m.ended = typeof settledAt === 'number' && Number.isInteger(settledAt) &&
      settledAt <= now && timestamp(settledAt) === settledAt ? settledAt : now
    if (typeof rec.elapsedMs === 'number' && Number.isFinite(rec.elapsedMs) && rec.elapsedMs >= 0) m.elapsedMs = rec.elapsedMs
    m.error = rec.outcome === 'success' || rec.outcome === 'aborted' || rec.aborted === true
      ? undefined : finalError(rec) ?? m.pendingError ?? m.error ?? (rec.outcome === 'error' ? '' : undefined)
    m.pendingError = undefined
    m.settled = true
    m.streaming = false
    m.liveActivity = undefined
  } else if (et === 'auto_compaction_start') {
    m.liveActivity = { kind: 'compacting' }
  } else if (et === 'auto_compaction_end') {
    m.liveActivity = { kind: 'waiting' }
  } else if (et === 'auto_retry_end') {
    if (rec.success === true) m.pendingError = undefined
    else if (rec.success === false) m.pendingError = finalError(rec) ?? m.pendingError ?? ''
    if (m.liveActivity?.kind === 'retrying') m.liveActivity = undefined
  } else if (et === 'auto_retry_start') {
    m.pendingError ??= m.error
    m.error = undefined
    m.streaming = false
    m.intermediate = true
    m.liveActivity = { kind: 'retrying', attempt: positiveInt(rec.attempt),
      maxAttempts: positiveInt(rec.maxAttempts), delayMs: positiveInt(rec.delayMs) }
  } else if (toolEvent) {
    const parts = [...m.parts]
    const p = parts.findIndex(part => part.kind === 'tool' && part.id === toolId)
    const old = parts[p]
    const tool = old?.kind === 'tool' ? { ...old } : newTool(toolId)
    if (rec.toolName) tool.name = rec.toolName
    if (rec.args !== undefined) tool.args = rec.args
    const result = resultContent(rec.result ?? rec.partialResult)
    const done = et === 'tool_execution_end'
    if (!tool.done || done) {
      if (result.output) tool.output = result.output
      if (result.diff) tool.diff = result.diff
      if (result.details !== undefined) tool.details = result.details
      if (result.output || result.diff) tool.clipped = result.clipped
      tool.done = done
      tool.isError = !!rec.isError
    }
    if (p < 0) parts.push(tool); else parts[p] = tool
    m.parts = parts
    if (done) {
      if (!m.settled) m.ended = now
      let remaining: AssistantPart | undefined
      for (let k = parts.length - 1; k >= 0; k--) {
        const part = parts[k]
        if (part.kind === 'tool' && !part.done) { remaining = part; break }
      }
      m.liveActivity = remaining && remaining.kind === 'tool'
        ? { kind: 'tool_exec', toolName: remaining.name }
        : { kind: 'waiting' }
    } else if (et === 'tool_execution_start') {
      m.liveActivity = { kind: 'tool_exec', toolName: tool.name }
    }
  }
  if (!reuse) {
    if (last?.liveActivity?.kind !== 'retrying') return [...prev, m]
    // When Pi starts the next attempt, the previous attempt is no longer in backoff.
    const next = [...prev, m]
    next[i] = { ...last, liveActivity: undefined }
    return next
  }
  const next = [...prev]
  next[i] = m
  return next
}
