import type { AssistantPart } from '../api/chat'

export const ADVISOR_STEP_TITLE = '顾问介入'
export const ADVISOR_ADOPTED_TITLE = '已采纳'
export const ADVISOR_ADOPTION_TOOL = 'advisor_adopted'
export const ADVISOR_CHECKPOINT_TOOL = 'advisor_checkpoint'

export function isAdvisorAdvicePart(part: AssistantPart): boolean {
  if (part.kind === 'tool') return part.name === 'advisor' || part.name === 'pix_advisor'
  return part.kind === 'info' && (part.title || '').startsWith(ADVISOR_STEP_TITLE)
}

export function isAdvisorAdoptionTool(part: AssistantPart): boolean {
  return part.kind === 'tool' && part.name === ADVISOR_ADOPTION_TOOL
}

export function isAdvisorAdoptedPart(part: AssistantPart): boolean {
  if (part.kind === 'tool') {
    return isAdvisorAdoptionTool(part) &&
      Boolean(part.details && typeof part.details === 'object' &&
        (part.details as { adopted?: unknown }).adopted === true)
  }
  return part.kind === 'info' && (part.title || '').startsWith(ADVISOR_ADOPTED_TITLE)
}

export function isAdvisorCheckpointTool(part: AssistantPart): boolean {
  return part.kind === 'tool' && part.name === ADVISOR_CHECKPOINT_TOOL
}

export function isAdvisorPart(part: AssistantPart): boolean {
  return isAdvisorAdvicePart(part) || isAdvisorAdoptionTool(part) || isAdvisorCheckpointTool(part) ||
    (part.kind === 'info' && (part.title || '').startsWith(ADVISOR_ADOPTED_TITLE))
}
