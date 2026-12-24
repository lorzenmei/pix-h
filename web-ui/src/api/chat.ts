import { parseGuidedPlan, type GuidedPlan } from './taskPlan'

/** The same ordered content is used for live Pi events and restored history. */
export interface TextPart {
  kind: 'text' | 'thinking' | 'info'
  id: string
  text: string
  title?: string
  journalId?: string
}

export interface ToolPart {
  kind: 'tool'
  id: string
  name: string
  args: unknown
  output: string
  diff?: string
  clipped?: boolean
  done: boolean
  isError: boolean
  details?: unknown
}

export interface TokenUsageSummary {
  total: number
  input: number
  output: number
  cacheRead: number
  cacheWrite: number
  cost?: number
  partialCost?: boolean
}

export interface LiveActivity {
  kind: 'waiting' | 'thinking' | 'toolcall' | 'tool_exec' | 'responding' | 'compacting' | 'retrying'
  toolName?: string
  toolBytes?: number
  attempt?: number
  maxAttempts?: number
  delayMs?: number
}

export type AssistantPart = TextPart | ToolPart
export interface AssistantMessage {
  id: string
  role: 'assistant'
  at?: number
  /** Journal checkpoint (never a synthetic render key). */
  entryId?: string
  checkpointId?: string
  nativeAt?: number
  runStartedAt?: number
  ended?: number
  elapsedMs?: number
  durationKnown?: boolean
  settled?: boolean
  parts: AssistantPart[]
  streaming: boolean
  intermediate?: boolean
  /** Journal model result, not an advisor/compaction card. */
  journalResponse?: boolean
  /** The latest attempt's error is not public until the run settles. */
  pendingError?: string
  error?: string
  liveActivity?: LiveActivity
  usage?: TokenUsageSummary
  /** 执行该消息的模型（Pi 在 assistant 消息上回报 provider/model/thinkingLevel）。 */
  provider?: string
  model?: string
  thinkingLevel?: string
}

function posNum(v: unknown): number {
  return typeof v === 'number' && Number.isFinite(v) && v > 0 ? v : 0
}

export function extractUsage(raw: any): TokenUsageSummary | undefined {
  if (!raw || typeof raw !== 'object') return undefined
  const input = posNum(raw.input ?? raw.inputTokens ?? raw.prompt_tokens)
  const output = posNum(raw.output ?? raw.outputTokens ?? raw.completion_tokens)
  const cacheRead = posNum(raw.cacheRead ?? raw.cache_read_input_tokens)
  const cacheWrite = posNum(raw.cacheWrite ?? raw.cache_creation_input_tokens)
  const explicitTotal = posNum(raw.totalTokens ?? raw.total_tokens ?? raw.total)
  const summed = input + output + cacheRead + cacheWrite
  const total = explicitTotal > 0 ? explicitTotal : summed
  // Pi uses a zeroed cost breakdown even when a custom model has no price table.
  const cost = typeof raw.cost === 'object' && raw.cost?.total === 0 ? undefined
    : knownNumber(typeof raw.cost === 'object' ? raw.cost?.total : raw.cost)
  if (total <= 0 && !cost) return undefined
  return { total, input, output, cacheRead, cacheWrite, cost }
}

export interface TextMessage {
  id: string
  role: 'user' | 'notice'
  at?: number
  entryId?: string
  checkpointId?: string
  nativeAt?: number
  steering?: boolean
  engineEcho?: boolean
  compaction?: { summary: string; elapsedMs?: number }
  text: string
  /** Raw base64 (live PNG screenshots) or a full `data:image/...;base64,...` URL (history). */
  imagePreviews?: string[]
}

export interface ChangeMessage {
  id: string
  entryId?: string
  role: 'turn_changes'
  at?: number
  changeIds: string[]
  imagePreviews?: never
}

function advisoryPart(text: string, kind: unknown, model: unknown): AssistantPart {
  const modelText = typeof model === 'string' && model ? ` · ${model}` : ''
  const title = typeof kind === 'string' && kind === 'initial' ? `顾问介入 · 任务总览${modelText}`
    : typeof kind === 'string' && kind === 'periodic_initial' ? `顾问介入 · 任务规划${modelText}`
      : `顾问介入${modelText}`
  return { kind: 'info', id: 'advisor', text, title }
}

export interface AdvisorInterventionMessage {
  entryId?: string
  guided?: GuidedPlan
  id: string
  role: 'advisor_intervention'
  at?: number
  text: string
  kind?: string
  model?: string
}

export interface AdvisorUsage extends Partial<Omit<TokenUsageSummary, 'total'>> {
  tokens: number
  model: string
}

export interface AdvisorUsageMessage extends AdvisorUsage {
  id: string
  entryId?: string
  role: 'advisor_usage'
  at?: number
}

function knownNumber(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : undefined
}

export function advisorUsageFrom(data: any): AdvisorUsage | undefined {
  const tokens = Number(data.tokens)
  if (!Number.isSafeInteger(tokens) || tokens <= 0) return
  const usage: AdvisorUsage = { tokens, model: typeof data.model === 'string' ? data.model : '' }
  for (const key of ['input', 'output', 'cacheRead', 'cacheWrite', 'cost'] as const) {
    const n = knownNumber(data[key])
    if (n !== undefined) usage[key] = n
  }
  return usage
}

// A guided snapshot must keep its own journal identity, even during a streaming response.
export function guidedMessage(data: any, id: string, entryId?: string, at?: number): AdvisorInterventionMessage | undefined {
  const guided = parseGuidedPlan(data.guided)
  if (!guided) return
  return { role: 'advisor_intervention', id, entryId, at, guided,
    text: data.quiet === true ? '' : contentText(data.content ?? data.text).trim(),
    model: typeof data.model === 'string' ? data.model : '', kind: data.kind }
}

export type ChatMessage = AssistantMessage | TextMessage | ChangeMessage | AdvisorUsageMessage | AdvisorInterventionMessage

export function extractChangeIds(raw: any): string[] {
  const ids: string[] = []
  const push = (value: unknown) => {
    if (typeof value === 'string') {
      const id = value.trim()
      if (id && !ids.includes(id)) ids.push(id)
    }
  }
  push(raw?.change_id)
  push(raw?.changeId)
  if (Array.isArray(raw?.change_ids)) raw.change_ids.forEach(push)
  if (Array.isArray(raw?.changeIds)) raw.changeIds.forEach(push)
  return ids
}

export function timestamp(value: unknown): number | undefined {
  if (typeof value === 'string') {
    const t = Number(value)
    if (value.trim() && Number.isFinite(t)) return timestamp(t)
    const date = Date.parse(value)
    return Number.isFinite(date) ? date : undefined
  }
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) return
  const ms = value < 1e11 ? value * 1000 : value
  return ms <= 8.64e15 ? ms : undefined
}

export function contentText(content: any): string {
  if (typeof content === 'string') return content
  return Array.isArray(content) ? content.filter(b => b?.type === 'text').map(b => b.text || '').join('\n') : ''
}

export function newTool(id: string, name = 'tool', args: unknown = undefined): ToolPart {
  return { kind: 'tool', id, name, args, output: '', done: false, isError: false }
}

export function resultContent(result: any): Pick<ToolPart, 'output' | 'diff' | 'clipped' | 'details'> {
  const limit = 24000
  const output = contentText(result?.content ?? result)
  const diff = typeof result?.details?.diff === 'string' ? result.details.diff : ''
  return { output: output.slice(-limit), diff: diff.slice(0, limit) || undefined,
    clipped: output.length > limit || diff.length > limit,
    details: result?.details && typeof result.details === 'object' ? result.details : undefined }
}

export function assistantParts(content: any): AssistantPart[] {
  if (typeof content === 'string') return content ? [{ kind: 'text', id: 'block-0', text: content }] : []
  if (!Array.isArray(content)) return []
  const parts: AssistantPart[] = []
  content.forEach((block, i) => {
    const id = 'block-' + i
    if (block?.type === 'toolCall' || block?.type === 'tool_use') {
      parts.push(newTool(String(block.id || 'tool-' + i), String(block.name || 'tool'), block.arguments ?? block.input))
    } else if (block?.type === 'text' && typeof block.text === 'string' && block.text) {
      parts.push({ kind: 'text', id, text: block.text })
    } else if (block?.type === 'thinking' && typeof block.thinking === 'string' && block.thinking.trim()) {
      let step = block.pre_parsed_step
      if (!step && block.thinking.trimStart().startsWith('{') && block.thinking.includes('"pix_step"')) {
        try { step = JSON.parse(block.thinking) } catch { /* It is ordinary reasoning text. */ }
      }
      if (step?.pix_step && step.pix_step !== 'cot') {
        // Legacy Pix records may carry raw HTML; render only their textual fields.
        parts.push({ kind: 'info', id, text: String(step.body || ''), title: String(step.title || step.pix_step) })
      } else {
        parts.push({ kind: 'thinking', id, text: String(step?.body ?? block.thinking),
          title: typeof step?.title === 'string' ? step.title : undefined })
      }
    }
  })
  return parts
}

export function isIntermediate(stopReason: string | undefined, parts: AssistantPart[]): boolean {
  return stopReason === 'toolUse' || parts.some(p => p.kind === 'tool')
}

export function assistantError(message: any): string | undefined {
  if (message?.stopReason === 'aborted') return undefined
  const text = typeof message?.errorMessage === 'string' ? message.errorMessage.trim() : ''
  return text || (message?.stopReason === 'error' ? '' : undefined)
}

/** An aborted in-flight request (Pi aborted / session shutdown), not a provider failure. */
export function isCancelledError(text: string | undefined): boolean {
  if (!text) return false
  return /^\s*(?:(?:request|retry)\s+cancel(?:l)?ed|(?:this|the)\s+operation\s+was\s+aborted)\s*\.?\s*$/i.test(text)
}

/** History images may be PNG screenshots or JPEG/WebP attachments; keep every supported one. */
const HISTORY_IMAGE_MIMES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif', 'image/bmp'])
const HISTORY_IMAGE_MAX_BYTES = 15 * 1024 * 1024

function historyImagePreview(block: any): string | undefined {
  if (!block || block.type !== 'image') return undefined
  const mime = String(block.mimeType || block.mediaType || '').split(';', 1)[0].trim().toLowerCase()
  if (!HISTORY_IMAGE_MIMES.has(mime)) return undefined
  let data = typeof block.data === 'string' ? block.data.trim() : ''
  if (!data) return undefined
  if (data.startsWith('data:')) {
    const match = /^data:(image\/[a-z0-9.+-]+);base64,([A-Za-z0-9+/=\r\n]+)$/i.exec(data)
    if (!match) return undefined
    data = match[2].replace(/[\r\n]/g, '')
  }
  if (data.length > 4 * Math.ceil(HISTORY_IMAGE_MAX_BYTES / 3)) return undefined
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(data)) return undefined
  return `data:${mime};base64,${data}`
}

export function normalizeHistoryMessages(raw: any[]): ChatMessage[] {
  const messages: ChatMessage[] = []
  const tools = new Map<string, { part: ToolPart; message: AssistantMessage }>()
  raw.forEach((m, i) => {
    const entryAt = timestamp(m?.entry_timestamp)
    const nativeAt = timestamp(m?.timestamp)
    const at = nativeAt ?? entryAt
    const entryId = typeof m?.entry_id === 'string' ? m.entry_id : undefined
    const checkpointId = typeof m?.checkpoint_id === 'string' ? m.checkpoint_id : undefined
    const identity = { entryId, checkpointId, nativeAt }
    const id = 'hist-' + (entryId || i)
    if (m?.role === 'user') {
      const steering = m.steering === true
      if (!steering) tools.clear()
      const text = contentText(m.content).trim()
      const blocks: any[] = Array.isArray(m.content) ? m.content : []
      const images = blocks.map(historyImagePreview).filter((src): src is string => !!src).slice(0, 6)
      if (text || images.length) messages.push({ role: 'user', id, at, text, imagePreviews: images.length ? images : undefined, ...identity, steering })
    } else if (m?.role === 'assistant') {
      const parts = assistantParts(m.content)
      if (m.standalone_compaction === true && parts[0]?.kind === 'info') {
        const elapsed = m.compaction_elapsed_ms
        messages.push({ role: 'notice', id, at, ...identity, text: parts[0].title || 'Context compacted',
          compaction: { summary: parts[0].text, elapsedMs: Number.isSafeInteger(elapsed) && elapsed >= 0 ? elapsed : undefined } })
        return
      }
      const error = assistantError(m)
      const journalResponse = error !== undefined || parts.some(part => part.kind !== 'info') ||
        (typeof m.stopReason === 'string' && !!m.stopReason && m.stopReason !== 'toolUse')
      if (!parts.length && !journalResponse) return
      const duration = typeof m.durationMs === 'number' && Number.isFinite(m.durationMs) && m.durationMs >= 0 ? m.durationMs : undefined
      const durationEnd = at !== undefined && duration !== undefined ? timestamp(at + duration) : undefined
      const ended = entryAt !== undefined && (at === undefined || entryAt >= at) ? entryAt : (durationEnd ?? at)
      const message: AssistantMessage = { role: 'assistant', id, at, ended, parts, error, ...identity,
        durationKnown: durationEnd !== undefined || (entryAt !== undefined && (at === undefined || entryAt >= at)),
        streaming: false, journalResponse, intermediate: m.pixGuidedInterim === true || error !== undefined || isIntermediate(m.stopReason, parts),
        usage: extractUsage(m.usage),
        ...(typeof m.provider === 'string' && m.provider ? { provider: m.provider } : {}),
        ...(typeof m.model === 'string' && m.model ? { model: m.model } : {}),
        ...(typeof m.thinkingLevel === 'string' && m.thinkingLevel ? { thinkingLevel: m.thinkingLevel } : {}) }
      messages.push(message)
      for (const part of parts) if (part.kind === 'tool') tools.set(part.id, { part, message })
    } else if (m?.role === 'toolResult') {
      const tool = tools.get(String(m.toolCallId))
      if (!tool) return
      Object.assign(tool.part, resultContent(m), { done: true, isError: !!m.isError })
      const resultAt = Math.max(at ?? 0, entryAt ?? 0)
      if (resultAt) tool.message.ended = Math.max(resultAt, tool.message.ended ?? resultAt)
    } else if (m?.role === 'pix_turn_changes') {
      const changeIds = extractChangeIds(m)
      if (changeIds.length) messages.push({ role: 'turn_changes', id, entryId, at, changeIds })
    } else if (m?.role === 'notice') {
      const text = contentText(m.content ?? m.text).trim()
      if (text) messages.push({ role: 'notice', id, at, text })
    } else if (m?.role === 'advisor_usage') {
      const usage = advisorUsageFrom(m)
      if (usage) messages.push({ role: 'advisor_usage', id, entryId, at, ...usage })
    } else if (m?.role === 'advisor_intervention') {
      const guided = guidedMessage(m, id, entryId, at)
      if (guided) { messages.push(guided); return }
      if (m.quiet === true) return
      const text = contentText(m.content ?? m.text).trim()
      if (text) messages.push({
        id, entryId, role: 'assistant', at, parts: [advisoryPart(text, m.kind, m.model)], streaming: false,
      })
    }
  })
  return messages
}
