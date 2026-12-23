import type { ToolPart } from './chat'

const statuses = ['pending', 'in_progress', 'completed', 'blocked', 'skipped'] as const
export type PlanStatus = typeof statuses[number]
export type PlanStep = { title: string; status: PlanStatus }

export function taskPlanFromTool(tool: ToolPart): PlanStep[] | undefined {
  return taskPlanDetailsFromTool(tool)?.steps
}

export function taskPlanDetailsFromTool(tool: ToolPart): { steps: PlanStep[]; suggestBlueprint?: boolean } | undefined {
  if (!tool.done || tool.isError || tool.name !== 'pix_update_plan') return
  const plan = (tool.details as { pixTaskPlan?: { version?: unknown; steps?: unknown; suggestBlueprint?: unknown } } | undefined)?.pixTaskPlan
  if (plan?.version !== 1 || !Array.isArray(plan.steps) || !plan.steps.length || plan.steps.length > 16) return
  const steps: PlanStep[] = []
  for (const step of plan.steps) {
    if (!step || typeof step.title !== 'string' || !step.title.trim() || step.title.length > 180 || !statuses.includes(step.status)) return
    steps.push({ title: step.title, status: step.status })
  }
  return { steps, suggestBlueprint: typeof plan.suggestBlueprint === 'boolean' ? plan.suggestBlueprint : undefined }
}

export const planStepDone = (step: PlanStep) => step.status === 'completed' || step.status === 'skipped'
