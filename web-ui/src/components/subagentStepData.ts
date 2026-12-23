import type { ToolPart } from '../api/chat'

const CODEMODE_SUBAGENT_RE = /\btools\.(?:subagent_run|subagent_spawn|subagent_send|subagent_wait|subagent_close|dispatch_subagent|spawn_worker)\b/
const AGENT_ID_RE = /\b(?:sub_\d+_[a-z0-9]+|sa-[a-f0-9]{6,12}|w-[a-f0-9]{6,12})\b/gi
const KV_JSON_RE = /["']?(?:agent_id|name|worker)["']?\s*:\s*(?:"([^"]+)"|'([^']+)')/gi
const KV_EQ_RE = /\b(?:agent_id|name|worker)=([A-Za-z0-9_.-]+)/gi

export function isSubagentTool(tool: Pick<ToolPart, 'name' | 'args'>): boolean {
  const low = (tool.name || '').trim().toLowerCase()
  if (
    low.startsWith('subagent_') ||
    low.startsWith('mcp__pix_subagent__') ||
    low.startsWith('mcp__pix_superagent__') ||
    ['dispatch_subagent', 'spawn_worker', 'list_workers', 'list_subagents', 'send_to_worker'].includes(low)
  ) {
    return true
  }
  if (low === 'codemode' || low.startsWith('codemode')) {
    const raw = typeof tool.args === 'string' ? tool.args : JSON.stringify(tool.args ?? '')
    return CODEMODE_SUBAGENT_RE.test(raw)
  }
  return false
}

export function extractSubagentCandidateIds(tool: Pick<ToolPart, 'name' | 'args' | 'output'>): string[] {
  const argsText = typeof tool.args === 'string' ? tool.args : JSON.stringify(tool.args ?? '')
  const combined = `${tool.name}\n${argsText}\n${tool.output || ''}`
  const seen = new Set<string>()
  const out: string[] = []
  const add = (val: string | undefined) => {
    const clean = (val || '').trim()
    if (clean && !seen.has(clean)) {
      seen.add(clean)
      out.push(clean)
    }
  }
  for (const m of combined.matchAll(AGENT_ID_RE)) add(m[0])
  for (const m of combined.matchAll(KV_JSON_RE)) add(m[1] || m[2])
  for (const m of combined.matchAll(KV_EQ_RE)) add(m[1])
  return out
}

export function formatSubagentStepTitle(
  tool: Pick<ToolPart, 'name' | 'args' | 'done'>,
  busy: boolean,
  tr: (zh: string, en?: string) => string,
): string {
  const low = (tool.name || '').trim().toLowerCase()
  const running = !tool.done && busy
  const argsText = typeof tool.args === 'string' ? tool.args : JSON.stringify(tool.args ?? '')
  const roleM = /"(?:role|expert)"\s*:\s*"([^"]+)"/.exec(argsText)
  const nameM = /"(?:name|worker|label)"\s*:\s*"([^"]+)"/.exec(argsText)
  const taskM = /"(?:task|message)"\s*:\s*"([^"]+)"/.exec(argsText)
  const roleS = roleM?.[1] || (low.includes('superagent') ? 'worker' : 'subagent')
  const nameS = nameM?.[1]?.trim().slice(0, 32) || ''
  const taskS = taskM?.[1]?.replace(/\\n/g, ' ').trim().slice(0, 40) || ''
  const tagPart = ` [${nameS || roleS}]` + (taskS ? ` · ${taskS}` : '')

  if (low.startsWith('subagent_spawn') || low.includes('dispatch_subagent') || low.includes('spawn_worker')) {
    return (running ? tr('正在启动子智能体{s}', 'Starting subagent{s}') : tr('已派发子智能体{s}', 'Dispatched subagent{s}')).replace('{s}', tagPart)
  }
  if (low.startsWith('subagent_run')) {
    return (running ? tr('子智能体正在执行{s}', 'Running subagent{s}') : tr('子智能体已完成{s}', 'Subagent finished{s}')).replace('{s}', tagPart)
  }
  if (low.startsWith('subagent_wait') || low.includes('list_workers') || low.includes('list_subagents')) {
    return running ? tr('正在等待子智能体完成', 'Waiting for subagents') : tr('已收集子智能体结果', 'Collected subagent results')
  }
  if (low.startsWith('subagent_send') || low.includes('send_to_worker')) {
    return (running ? tr('正在向子智能体发送追问{s}', 'Sending follow-up to subagent{s}') : tr('已向子智能体发送追问{s}', 'Sent follow-up to subagent{s}')).replace('{s}', tagPart)
  }
  if (low.startsWith('subagent_close')) {
    return tr('已关闭并回收子智能体', 'Closed and reclaimed subagent')
  }
  if (low.startsWith('codemode')) {
    return running ? tr('子智能体编排执行中', 'Running subagent workflow') : tr('已收集子智能体结果', 'Collected subagent results')
  }
  return tool.name
}
