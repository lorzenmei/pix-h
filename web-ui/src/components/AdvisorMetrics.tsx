import type { TokenUsageSummary } from '../api/chat'
import type { GuidedPlan } from '../api/taskPlan'
import { formatTokens, type ChatTurn } from '../api/turns'
import { tr } from '../i18n'

function phaseLabel(status: GuidedPlan['status']) {
  switch (status) {
    case 'investigate': return tr('调查中', 'Investigating')
    case 'execute': return tr('执行中', 'Executing')
    case 'correct': return tr('纠错中', 'Correcting')
    case 'paused': return tr('已暂停', 'Paused')
    case 'approved': return tr('已通过', 'Approved')
    case 'handoff': return tr('主模型已接管', 'Handed off to executor')
    case 'independent': return tr('主模型独立答复，未经顾问验收', 'Independent reply, not advisor-reviewed')
    case 'verify': return tr('核验中', 'Verifying')
    case 'unverified': return tr('未核验', 'Unverified')
  }
}

function usageText(tokens: number, usage: Partial<TokenUsageSummary>) {
  const { cost, partialCost } = usage
  const usd = cost === undefined ? tr('费用未知', 'Cost unknown')
    : `${partialCost ? tr('已知费用 ', 'Known cost ') : ''}$${Number(cost.toPrecision(6))}`
  return `${formatTokens(tokens)} · ${usd}`
}

function breakdown(tokens: number, usage: Partial<TokenUsageSummary>) {
  return [
    `${tokens.toLocaleString()} tok`,
    usage.input !== undefined && `${tr('输入', 'In')}: ${usage.input.toLocaleString()}`,
    usage.output !== undefined && `${tr('输出', 'Out')}: ${usage.output.toLocaleString()}`,
    usage.cacheRead !== undefined && `${tr('缓存读取', 'Cache read')}: ${usage.cacheRead.toLocaleString()}`,
    usage.cacheWrite !== undefined && `${tr('缓存写入', 'Cache write')}: ${usage.cacheWrite.toLocaleString()}`,
  ].filter(Boolean).join(' · ')
}

export function AdvisorMetrics({ turn, open }: { turn: ChatTurn; open: boolean }) {
  const { guided, usage, advisorUsage } = turn
  return <div className="work-advisor-metrics">
    {guided && <div className="work-guided-status" data-status={guided.status}>
      <strong>{tr('顾问指导', 'Guided')} · {phaseLabel(guided.status)}</strong>
      {(guided.calls > guided.maxCalls || guided.tokens > guided.maxTokens) &&
        <span className="work-guided-overage">{tr('已超出提醒阈值', 'Over budget reminder')}</span>}
      <span>{tr('指导调用', 'Guidance calls')} {guided.calls}/{guided.maxCalls}</span>
      {guided.style && <span>{guided.style === 'autonomous' ? tr('自主协作', 'Autonomous') : tr('严格指挥', 'Supervised')}</span>}
      <span>{tr('纠错', 'Corrections')} {guided.corrections}</span>
      {!!guided.redirects && <span>{tr('调整方案', 'Redirects')} {guided.redirects}</span>}
      <span>{tr('预算用量', 'Budget used')} {guided.tokens.toLocaleString()}/{guided.maxTokens.toLocaleString()} tok</span>
    </div>}
    {usage && <div title={breakdown(usage.total, usage)}>
      {tr('主模型：', 'Main: ')}{usageText(usage.total, usage)}
      {open && <small>{breakdown(usage.total, usage)}</small>}
    </div>}
    {!!advisorUsage?.length && <div className="work-advisor-usage">
      {advisorUsage.map(item => <div key={item.model} title={breakdown(item.tokens, item)}>
        {tr('顾问：', 'Advisor: ')}{item.model || tr('未知模型', 'Unknown model')} · {usageText(item.tokens, item)}
        {open && <small>{breakdown(item.tokens, item)}</small>}
      </div>)}
    </div>}
  </div>
}
