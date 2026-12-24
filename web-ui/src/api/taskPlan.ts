import type { ToolPart } from './chat'

const statuses = ['pending', 'in_progress', 'completed', 'blocked', 'skipped'] as const
export type PlanStatus = typeof statuses[number]
export type PlanStep = { id?: string; title: string; status: PlanStatus }

export function taskPlanFromTool(tool: ToolPart): PlanStep[] | undefined {
  return taskPlanDetailsFromTool(tool)?.steps
}

export function taskPlanDetailsFromTool(tool: ToolPart): { steps: PlanStep[]; suggestBlueprint?: boolean } | undefined {
  if (!tool.done || tool.isError || tool.name !== 'pix_update_plan') return
  const plan = (tool.details as { pixTaskPlan?: { version?: unknown; steps?: unknown; suggestBlueprint?: unknown } } | undefined)?.pixTaskPlan
  if (plan?.version !== 1) return
  const steps = parseSteps(plan.steps)
  if (!steps?.length) return
  return { steps, suggestBlueprint: typeof plan.suggestBlueprint === 'boolean' ? plan.suggestBlueprint : undefined }
}

function parseSteps(raw: unknown, guided = false): PlanStep[] | undefined {
  if (!Array.isArray(raw) || raw.length > 16) return
  const steps: PlanStep[] = []
  for (const step of raw) {
    if (!step || typeof step.title !== 'string' || !step.title.trim() || step.title.length > 180 || !statuses.includes(step.status)) return
    if (guided && (typeof step.id !== 'string' || !step.id.trim())) return
    steps.push({ title: step.title, status: step.status, ...(guided ? { id: step.id } : {}) })
  }
  return steps
}

export const planStepDone = (step: PlanStep) => step.status === 'completed' || step.status === 'skipped'

const phases = ['investigate', 'execute', 'correct', 'paused', 'approved', 'verify', 'unverified', 'handoff', 'independent'] as const
export interface GuidedPlan {
  taskId: string
  executorId: 'primary'
  status: typeof phases[number]
  steps: PlanStep[]
  calls: number
  maxCalls: number
  tokens: number
  maxTokens: number
  corrections: number
  style?: 'autonomous' | 'supervised'
  redirects?: number
  checkpoints?: number
}

export function parseGuidedPlan(raw: any): GuidedPlan | undefined {
  if (typeof raw?.taskId !== 'string' || !raw.taskId.trim() || raw.executorId !== 'primary' || !phases.includes(raw.status)) return
  const { taskId, status, calls, maxCalls, tokens, maxTokens, corrections } = raw
  if (![calls, maxCalls, tokens, maxTokens, corrections].every(n => Number.isSafeInteger(n) && n >= 0)) return
  const steps = parseSteps(raw.steps, true)
  if (steps) return { taskId, executorId: 'primary', status, steps, calls, maxCalls, tokens, maxTokens, corrections,
    ...(['autonomous', 'supervised'].includes(raw.style) ? { style: raw.style } : {}),
    ...(Number.isSafeInteger(raw.checkpoints) && raw.checkpoints >= 0 ? { checkpoints: raw.checkpoints } : {}),
    ...(Number.isSafeInteger(raw.redirects) && raw.redirects >= 0 ? { redirects: raw.redirects } : {}),
  }
}
