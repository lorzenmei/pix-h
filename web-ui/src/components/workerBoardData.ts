import { useEffect, useState } from 'react'
import { tr } from '../i18n'

export const boardUrl = '/api/superagent'

export type WorkerUsage = Partial<Record<'input' | 'output' | 'cacheRead' | 'cacheWrite' | 'totalTokens', number>>
export interface WorkerMetrics {
  usage?: WorkerUsage | null
  elapsedSeconds?: number | null
}
export interface WorkerRow extends WorkerMetrics {
  waitReason?: string
  requiredChecks?: number
  verifiedCount?: number
  retryBatchId?: string
  retryOf?: string
  workerId: string
  batchId: string
  name: string
  task: string
  cwd: string
  status: string
  phase: string
  stage: number
  taskKey: string
  dependsOn: string[]
  turns: number
  interrupted: boolean
  clearable: boolean
  changeCount: number
  lastActivity: string
  lastProgressAt: number
  phaseStartedAt: number
  lastEventAt: number
  lastEventType: string
  lastDeliveryStatus: string
  lastDeliveryError: string
  finishedAt: number
  error: string
  workspaceMerge: string
  attentionQuestion?: string
  needsReview?: boolean
  followupRounds?: number
  reportState?: string
  reportSummary?: string
  needsHuman?: boolean
  humanReason?: string
}

export interface BatchRow {
  maxParallel?: number | null
  reportedTokens?: number | null
  reportingWorkers?: number
  batchId: string
  userGoal: string
  cwd: string
  status: string
  workerCount: number
  counts: Record<'queued' | 'running' | 'done' | 'failed' | 'aborted', number> & {
    awaitingAnswer?: number
    needsReview?: number
    needsHuman?: number
  }
  humanReasons?: Record<string, number>
  createdAt: number
  finishedAt: number
  verifiedCount: number
  requiredChecks: number
  hasReport: boolean
  hasRouterNote: boolean
}

export interface BoardSummary {
  needsHuman: number
  running: number
  queued: number
  blocked: number
  done: number
  total: number
  capacityUsed: number
  capacityLimit: number
  paused: boolean
}

export interface BoardHealthProblem {
  kind: string
  label: string
  labelEn?: string
  failures: number
  lastError: string
  at: number
}

export interface BoardSnapshot {
  workers: WorkerRow[]
  batches: BatchRow[]
  capacity: [number, number]
  events: {text: string; ts: number}[]
  enabled: boolean
  planning: boolean
  paused?: boolean
  attention?: WorkerRow[]
  summary?: BoardSummary
  health?: BoardHealthProblem[]
}

export interface WorkerCheck {
  command: string
  state: 'missing' | 'observed' | 'stale' | 'isolated' | 'verified'
  startedAt?: number | null
  exitCode?: number | null
}
export interface WorkerDetail extends WorkerMetrics {
  checks?: WorkerCheck[]
  writePaths?: string[] | null
  repairAttempts?: number
  task: string
  toolCalls: { text: string; at: number }[]
  changedFiles: { path: string; status: string }[]
  changeCount: number
  result: string
  workspacePath: string
}

export interface BatchReport { text: string; routerNote: string }

export function workerStatus(worker: WorkerRow) {
  if (worker.interrupted) return 'interrupted'
  if (worker.status === 'queued' && ['waiting_stage', 'waiting_dependency'].includes(worker.phase)) return worker.phase
  return worker.status
}

export function isActiveWorker(worker: WorkerRow) {
  return !worker.interrupted && (worker.status === 'queued' || worker.status === 'running')
}

export function summarizeWorkers(workers: WorkerRow[]) {
  const stats = {
    queued: 0, planned: 0, done: 0, blocked: 0, stopped: 0,
    awaitingAnswer: 0, needsReview: 0, total: workers.length,
  }
  for (const worker of workers) {
    switch (workerStatus(worker)) {
      case 'waiting_stage': stats.planned++; break
      case 'queued': case 'waiting_dependency': stats.queued++; break
      case 'awaiting_answer': stats.awaitingAnswer++; break
      case 'done':
        stats.done++
        if (worker.needsReview) stats.needsReview++
        break
      case 'failed': stats.blocked++; break
      case 'aborted': case 'interrupted': stats.stopped++; break
    }
  }
  return stats
}

export function stageGroups(workers: WorkerRow[]) {
  const groups = new Map<number, WorkerRow[]>()
  for (const worker of workers) {
    if (!groups.has(worker.stage)) groups.set(worker.stage, [])
    groups.get(worker.stage)!.push(worker)
  }
  return [...groups].sort(([a], [b]) => a - b)
}

export interface ProgressCounts {
  done: number
  running: number
  queued: number
  blocked: number
  stopped: number
  awaitingAnswer?: number
  total: number
}

export interface StageSummary extends ProgressCounts {
  awaitingAnswer: number
  needsReview: number
  tone: 'accent' | 'active' | 'danger' | 'warn' | 'muted'
  allDone: boolean
  hasActive: boolean
  hasBlocked: boolean
  hasAttention: boolean
}

export function summarizeStage(workers: WorkerRow[]): StageSummary {
  let done = 0, running = 0, queued = 0, blocked = 0, stopped = 0, awaitingAnswer = 0, needsReview = 0
  for (const worker of workers) {
    switch (workerStatus(worker)) {
      case 'done':
        done++
        if (worker.needsReview) needsReview++
        break
      case 'running': running++; break
      case 'awaiting_answer': awaitingAnswer++; break
      case 'failed': blocked++; break
      case 'aborted': case 'interrupted': stopped++; break
      default: queued++; break
    }
  }
  const total = workers.length
  const allDone = total > 0 && done === total
  const hasActive = running > 0
  const hasBlocked = blocked > 0
  const hasAttention = awaitingAnswer > 0
  const tone = hasBlocked ? 'danger' : hasAttention ? 'warn' : hasActive ? 'active' : allDone ? 'accent' : stopped > 0 ? 'warn' : 'muted'
  return {done, running, queued, blocked, stopped, awaitingAnswer, needsReview, total, tone, allDone, hasActive, hasBlocked, hasAttention}
}

export function summarizeBatchProgress(batch: BatchRow, workers: WorkerRow[] = []): ProgressCounts {
  if (workers.length > 0) {
    const s = summarizeStage(workers)
    return {done: s.done, running: s.running, queued: s.queued, blocked: s.blocked, stopped: s.stopped, awaitingAnswer: s.awaitingAnswer, total: s.total}
  }
  const c = batch.counts
  const awaitingAnswer = c.awaitingAnswer ?? 0
  const total = Math.max(batch.workerCount, c.done + c.running + c.queued + c.failed + c.aborted + awaitingAnswer)
  return {done: c.done, running: c.running, queued: c.queued, blocked: c.failed, stopped: c.aborted, awaitingAnswer, total}
}

export function summarizeGoal(text: string, maxLen = 78) {
  const first = (text || '')
    .split(/\r?\n/)
    .map(line => line.replace(/^#+\s*/, '').trim())
    .find(Boolean) ?? ''
  if (first.length <= maxLen) return first
  return first.slice(0, maxLen - 1).trimEnd() + '…'
}

export function shortFolderName(cwd: string) {
  const trimmed = (cwd || '').replace(/[\\/]+$/, '')
  if (!trimmed) return ''
  const parts = trimmed.split(/[\\/]/).filter(Boolean)
  return parts[parts.length - 1] || trimmed
}

export function formatDuration(seconds: number) {
  if (!Number.isFinite(seconds) || seconds < 0) return ''
  const s = Math.round(seconds)
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  const rem = s % 60
  if (m < 60) return rem ? `${m}m ${rem}s` : `${m}m`
  const h = Math.floor(m / 60)
  const remM = m % 60
  return remM ? `${h}h ${remM}m` : `${h}h`
}

export function targetProject(paths: string[], chosen: string, active: string) {
  return paths.includes(chosen) ? chosen : paths.includes(active) ? active : paths[0] ?? ''
}

const errorLabels: Record<string, [string, string]> = {
  invalid_request: ['请求格式无效', 'Invalid request'],
  disabled: ['SuperAgent 尚未启用', 'SuperAgent is disabled'],
  invalid_goal: ['目标不能为空或超过 10000 字符', 'Enter a goal of up to 10,000 characters'],
  invalid_project: ['请选择已登记工程', 'Select a registered project'],
  invalid_workspace: ['工作目录不存在', 'The working directory does not exist'],
  model_missing: ['请在登录密钥中配置可用的默认文本模型。', 'Configure an available default text model in Credentials.'],
  model_request_failed: ['Router 模型请求失败', 'The Router model request failed'],
  invalid_plan: ['Router 没有返回可执行的工程计划', 'The Router did not return a runnable plan'],
  planning: ['Router 正在制定计划', 'The Router is already planning'],
  plan_cancelled: ['规划已取消', 'Planning was cancelled'],
  plan_closed: ['批次不存在、已经登记，或已通过旧接口派工', 'This batch no longer accepts assignments'],
  plan_save_failed: ['批次计划无法落盘，未启动 Worker', 'The plan could not be saved; no workers were started'],
  worker_unavailable: ['未找到 pi CLI', 'Pi CLI was not found'],
  worker_inactive: ['Worker 不在运行或排队中', 'This worker is no longer active or queued'],
  worker_not_found: ['未找到 Worker', 'Worker not found'],
  worker_queued: ['Worker 尚在排队等待启动，请稍候', 'Worker is still queued; wait until it starts'],
  invalid_message: ['追问或回复内容不能为空或超过 10000 字符', 'Enter a follow-up message of up to 10,000 characters'],
  deliver_failed: ['无法向运行中的 Worker 投递追问', 'Could not deliver the follow-up to the running worker'],
  worker_protected: ['无法清理此 Worker；批次可能仍在运行', 'Cannot clear this worker while its batch is still being processed'],
  batch_not_found: ['未找到批次', 'Batch not found'],
  report_unavailable: ['批次报告不可用', 'The batch report is unavailable'],
  report_not_retryable: ['没有需要重试保存的报告', 'This report is not pending a retry'],
  report_save_failed: ['汇总保存失败', 'Report could not be saved'],
}

export async function boardRequest<T>(url: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch(url, options)
  const data = await response.json().catch(() => null)
  if (!response.ok || !data) {
    if (data?.errorCode === 'model_request_failed' && typeof data?.error === 'string' && data.error.trim()) {
      throw new Error(tr(data.error.trim(), 'The Router model request failed'))
    }
    const label = Object.hasOwn(errorLabels, data?.errorCode) ? errorLabels[data.errorCode] : undefined
    throw new Error(label ? tr(...label) : data?.error || `HTTP ${response.status}`)
  }
  return data
}

export function useBoardData<T>(url: string, revision = 0, interval = 0) {
  const [state, setState] = useState<{url: string; data?: T; error?: string}>({url})
  useEffect(() => {
    if (!url) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function load() {
      try {
        const data = await boardRequest<T>(url, {signal: controller.signal})
        if (!controller.signal.aborted) setState({url, data})
      } catch (error) {
        if (!controller.signal.aborted) setState(previous => ({url, data: previous.url === url ? previous.data : undefined,
          error: error instanceof Error ? error.message : String(error)}))
      } finally {
        if (interval && !controller.signal.aborted) timer = setTimeout(load, interval)
      }
    }
    void load()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [url, revision, interval])
  return state.url === url ? state : {url}
}
