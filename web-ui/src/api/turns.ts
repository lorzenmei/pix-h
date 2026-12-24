import type { AdvisorUsage, AssistantPart, ChatMessage, LiveActivity, TextMessage, TokenUsageSummary } from './chat'
import { taskPlanDetailsFromTool, type GuidedPlan, type PlanStep } from './taskPlan'

export interface WorkStep {
  id: string
  part: AssistantPart
  reasoningLive: boolean
}

export interface ChatTurn {
  kind: 'turn'
  id: string
  user?: TextMessage
  steers?: TextMessage[]
  replyCheckpoint?: string
  steps: WorkStep[]
  reply: string
  plan?: PlanStep[]
  suggestBlueprint?: boolean
  changeIds: string[]
  error?: string
  startedAt?: number
  endedAt?: number
  elapsedMs?: number
  durationKnown?: boolean
  hasAssistant: boolean
  liveActivity?: LiveActivity
  usage?: TokenUsageSummary
  /** 完成这一轮的模型（取该轮最后一条 assistant 消息，便于逐轮查看）。 */
  provider?: string
  model?: string
  thinkingLevel?: string
  advisorUsage?: AdvisorUsage[]
  guided?: GuidedPlan
}

// Keep the known subtotal when only some calls report prices. Never infer free calls.
function combineCost(a: Partial<TokenUsageSummary>, b: Partial<TokenUsageSummary>) {
  if (a.cost === undefined && b.cost === undefined) return {}
  const partial = a.partialCost || b.partialCost || a.cost === undefined || b.cost === undefined
  return { cost: (a.cost ?? 0) + (b.cost ?? 0), ...(partial ? { partialCost: true } : {}) }
}

/** Format token count identically to native Pix `_fmt_tokens`: tok / K / M / B. */
export function formatTokens(n: number): string {
  const v = Number.isFinite(n) && n > 0 ? n : 0
  if (v >= 1_000_000_000) return `${(v / 1_000_000_000).toFixed(v < 10_000_000_000 ? 2 : 1)}B tok`
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(v < 10_000_000 ? 2 : 1)}M tok`
  if (v >= 1_000) return `${(v / 1_000).toFixed(1)}K tok`
  return `${Math.round(v)} tok`
}

export function turnModelLabel(turn: Pick<ChatTurn, 'model' | 'provider'>): string {
  return turn.model ? turn.model + (turn.provider ? ` · ${turn.provider}` : '') : ''
}

export function turnElapsed(turn: Pick<ChatTurn, 'startedAt' | 'endedAt' | 'elapsedMs' | 'durationKnown'>, now?: number): number | undefined {
  if (now === undefined && turn.elapsedMs !== undefined) return turn.elapsedMs
  if (now === undefined && turn.durationKnown === false) return undefined
  const end = now ?? turn.endedAt
  return turn.startedAt !== undefined && end !== undefined && end >= turn.startedAt ? end - turn.startedAt : undefined
}

export function formatElapsed(ms: number | undefined): string {
  if (ms === undefined || !Number.isFinite(ms) || ms < 0) return ''
  const secs = Math.floor(ms / 1000)
  return `${secs >= 60 ? Math.floor(secs / 60) + 'm ' : ''}${secs % 60}s`
}

type TimelineItem = ChatTurn | { kind: 'notice'; id: string; text: string; compaction?: TextMessage['compaction'] }

/** A user task has one work group and one answer, even after several model/tool phases. */
export function conversationTimeline(messages: ChatMessage[]): TimelineItem[] {
  const timeline: TimelineItem[] = []
  let turn: ChatTurn | undefined
  for (const m of messages) {
    if (m.role === 'notice') {
      timeline.push({ kind: 'notice', id: m.id, text: m.text, compaction: m.compaction })
      continue
    }
    if (m.role === 'advisor_intervention') {
      if (!turn) {
        turn = { kind: 'turn', id: m.id, steps: [], reply: '', changeIds: [], startedAt: m.at, hasAssistant: false }
        timeline.push(turn)
      }
      turn.hasAssistant = true
      turn.startedAt ??= m.at
      if (m.at !== undefined) turn.endedAt = Math.max(m.at, turn.endedAt ?? 0)
      if (m.guided) {
        // Each event is a complete snapshot, not an additional plan or billable usage.
        turn.guided = m.guided
        turn.plan = m.guided.steps.length ? m.guided.steps : undefined
        turn.suggestBlueprint = false
      }
      if (!m.text) continue
      const kindLabel = m.kind === 'initial' ? '顾问介入 · 任务总览'
        : m.kind === 'periodic_initial' ? '顾问介入 · 任务规划' : '顾问介入'
      turn.steps.push({
        id: `${m.id}:info:advisor`,
        part: { kind: 'info', id: 'advisor', text: m.text,
          title: m.model ? `${kindLabel} · ${m.model}` : kindLabel },
        reasoningLive: false,
      })
      continue
    }
    if (m.role === 'advisor_usage') {
      if (!turn) {
        turn = { kind: 'turn', id: m.id, steps: [], reply: '', changeIds: [], startedAt: m.at, hasAssistant: false }
        timeline.push(turn)
      }
      const usage = turn.advisorUsage ??= []
      const model = m.model || ''
      const existing = usage.find(item => item.model === model)
      if (!existing) {
        const item: AdvisorUsage = { model, tokens: m.tokens }
        for (const key of ['input', 'output', 'cacheRead', 'cacheWrite', 'cost'] as const) {
          if (m[key] !== undefined) item[key] = m[key]
        }
        usage.push(item)
      } else {
        existing.tokens += m.tokens
        Object.assign(existing, combineCost(existing, m))
        for (const key of ['input', 'output', 'cacheRead', 'cacheWrite'] as const) {
          if (existing[key] !== undefined && m[key] !== undefined) existing[key] += m[key]
          else delete existing[key]
        }
      }
      continue
    }
    if (m.role === 'user' && m.steering && turn?.user) {
      ;(turn.steers ??= []).push(m)
      continue
    }
    if (m.role === 'user' || !turn) {
      turn = { kind: 'turn', id: m.id, steps: [], reply: '', changeIds: [], startedAt: m.at, hasAssistant: false }
      timeline.push(turn)
    }
    if (m.role === 'user') { turn.user = m; continue }
    if (m.role === 'turn_changes') {
      // These entries are appended when a turn *finishes*, which can be after the user already sent
      // the next prompt (that turn is then streaming and has no assistant message yet). Attach to
      // the newest turn that actually produced an assistant message, otherwise the card jumps onto
      // the running turn and disappears while it streams.
      let target: ChatTurn | undefined
      for (let i = timeline.length - 1; i >= 0; i--) {
        const item = timeline[i]
        if (item.kind === 'turn' && item.hasAssistant) { target = item; break }
      }
      target ??= turn
      for (const cid of m.changeIds) {
        if (cid && !target.changeIds.includes(cid)) target.changeIds.push(cid)
      }
      continue
    }
    if (m.role !== 'assistant') continue

    turn.hasAssistant = true
    if (m.runStartedAt !== undefined) turn.startedAt = m.runStartedAt
    else turn.startedAt ??= m.at
    if (m.elapsedMs !== undefined) turn.elapsedMs = m.elapsedMs
    if (m.usage) {
      turn.usage = turn.usage
        ? {
            total: turn.usage.total + m.usage.total,
            input: turn.usage.input + m.usage.input,
            output: turn.usage.output + m.usage.output,
            cacheRead: turn.usage.cacheRead + m.usage.cacheRead,
            cacheWrite: turn.usage.cacheWrite + m.usage.cacheWrite,
            ...combineCost(turn.usage, m.usage),
          }
        : { ...m.usage }
    }
    if (m.settled) turn.liveActivity = undefined
    else if (m.liveActivity) turn.liveActivity = m.liveActivity
    // Terminal server time takes precedence over receipt times for earlier model/tool phases.
    if (m.ended !== undefined) turn.endedAt = m.settled ? m.ended : Math.max(m.ended, turn.endedAt ?? 0)
    if (m.durationKnown !== undefined && !m.intermediate) turn.durationKnown = m.durationKnown
    // A newer model result or settlement supersedes an earlier failure, even when it has no error.
    // Synthetic work cards (e.g. advisor interventions) don't change the model result.
    if (m.settled || m.journalResponse || m.streaming || m.liveActivity?.kind === 'retrying' || m.error !== undefined) {
      turn.error = m.error
    }
    const reply: string[] = []
    for (const part of m.parts) {
      if (part.kind === 'tool') {
        const plan = taskPlanDetailsFromTool(part)
        if (plan && turn.guided) continue
        if (plan) { turn.plan = plan.steps; turn.suggestBlueprint = plan.suggestBlueprint; continue }
      }
      if (part.kind !== 'tool' && !part.text.trim() && !part.title) continue
      if (part.kind === 'text' && !m.intermediate) reply.push(part.text)
      else turn.steps.push({
        id: `${m.id}:${part.kind}:${part.id}`,
        part,
        reasoningLive: part.kind === 'thinking' && m.streaming && part === m.parts.at(-1),
      })
    }
    if (reply.length || m.model) {
      const sameModel = m.model === turn.model && (!m.provider || m.provider === turn.provider)
      turn.provider = m.provider ?? (sameModel ? turn.provider : undefined)
      turn.model = m.model
      turn.thinkingLevel = m.thinkingLevel ?? (sameModel ? turn.thinkingLevel : undefined)
    }
    if (reply.length) {
      turn.reply = [turn.reply, reply.join('\n').trim()].filter(Boolean).join('\n\n')
      turn.replyCheckpoint = m.checkpointId
    }
  }
  return timeline
}

export function activeToolName(messages: ChatMessage[]): string | undefined {
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i]
    if (m.role === 'user') return
    if (m.role !== 'assistant') continue
    for (let p = m.parts.length - 1; p >= 0; p--) {
      const part = m.parts[p]
      if (part.kind === 'tool' && !part.done) return part.name
    }
  }
}
