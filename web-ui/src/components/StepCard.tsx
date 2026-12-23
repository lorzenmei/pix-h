import { Bot, Check, ChevronRight, FileText, ShieldCheck, Sparkles, Terminal, X } from 'lucide-react'
import type { ToolPart } from '../api/chat'
import type { WorkStep } from '../api/turns'
import { tr } from '../i18n'
import { diffClass } from './markdown'
import { MarkdownBlock } from './ReplyBody'
import { extractSubagentCandidateIds, formatSubagentStepTitle, isSubagentTool } from './subagentStepData'
import { isAdvisorAdoptedPart, isAdvisorAdoptionTool, isAdvisorAdvicePart, isAdvisorCheckpointTool, isAdvisorPart } from './advisorStep'

function argPreview(args: unknown): string {
  if (typeof args === 'string') return args
  if (!args || typeof args !== 'object') return ''
  const values = args as Record<string, unknown>
  for (const key of ['change', 'command', 'cmd', 'path', 'file_path', 'query', 'url', 'code', 'script']) {
    const value = values[key]
    if (typeof value === 'string' && value.trim()) return value
  }
  return ''
}

function ToolBody({ tool }: { tool: ToolPart }) {
  const args = typeof tool.args === 'string' ? tool.args : JSON.stringify(tool.args, null, 2) || ''
  return <>
    {!!args && <><div className="step-caption">{tr('参数')}</div><pre>{args.slice(0, 8000)}{args.length > 8000 && '\n'}</pre></>}
    {!!tool.output && <pre>{tool.output}</pre>}
    {!!tool.diff && <pre className="pix-diff">{tool.diff.split('\n').map((line, i) =>
      <span key={i} className={diffClass(line)}>{line}{'\n'}</span>)}</pre>}
    {tool.clipped && <small>{tr('工具输出过长，已截断。')}</small>}
  </>
}

export function StepCard({ step, open, busy, toggle, onOpenSubagent }: {
  step: WorkStep; open: boolean; busy: boolean; toggle: () => void; onOpenSubagent?: (candidateIds: string[]) => void
}) {
  const part = step.part
  const isSubagent = part.kind === 'tool' && isSubagentTool(part)
  const isAdvisor = isAdvisorPart(part)
  const isAdoptionTool = isAdvisorAdoptionTool(part)
  const isCheckpoint = isAdvisorCheckpointTool(part)
  const isAdopted = isAdvisorAdoptedPart(part)
  const adoptionRefused = isAdoptionTool && part.kind === 'tool' && part.done && !isAdopted
  const isAdvice = isAdvisorAdvicePart(part)
  const title = part.kind === 'tool'
    ? (isCheckpoint ? tr('顾问核验', 'Advisor verification')
      : isAdoptionTool
      ? (isAdopted ? tr('已采纳 · 顾问介入', 'Adopted advisor advice')
        : part.done ? tr('顾问采纳未记录', 'Advisor adoption not recorded')
          : tr('顾问采纳（等待确认）', 'Advisor adoption (pending)'))
      : isAdvice ? tr('顾问介入', 'Advisor advice')
        : isSubagent ? formatSubagentStepTitle(part, busy, tr) : part.name)
    : part.title || tr(part.kind === 'thinking' ? '思考过程' : '中间说明')
  const preview = part.kind === 'tool'
    ? (isCheckpoint ? (argPreview(part.args) || part.output)
      : isAdoptionTool ? (argPreview(part.args) || part.output)
      : isAdvice ? (part.output || argPreview(part.args))
        : isSubagent ? '' : argPreview(part.args))
    : part.text.trim().split('\n', 1)[0].replace(/^#{1,6}\s+/, '').replace(/[*`]/g, '')
  const subtitle = preview.replace(/\s+/g, ' ').trim().slice(0, 140)
  const candidateIds = isSubagent && part.kind === 'tool' ? extractSubagentCandidateIds(part) : []
  const statusNode = part.kind !== 'tool' ? null
    : part.done
      ? part.isError
        ? <span className="step-status-icon step-status-err" title={tr('失败', 'Failed')} aria-label={tr('失败', 'Failed')}><X size={13} strokeWidth={2.4} aria-hidden="true"/></span>
        : <span className="step-status-icon step-status-ok" title={tr('已完成', 'Done')} aria-label={tr('已完成', 'Done')}><Check size={13} strokeWidth={2.4} aria-hidden="true"/></span>
      : busy
        ? <span className="step-status-icon" title={tr('执行中', 'Running')} aria-label={tr('执行中', 'Running')}><span className="run-ring step-status-ring" aria-hidden="true"/></span>
        : <span className="step-state">{tr('未完成', 'Incomplete')}</span>
  return <div className={`work-step${isAdvisor ? ' work-step-advisor' : ''}${isAdopted ? ' work-step-adopted' : ''}${adoptionRefused ? ' work-step-advisor-refused' : ''}${isCheckpoint ? ' work-step-advisor-checkpoint' : ''}`}>
    <div className="step-head-row">
      <button type="button" className="step-toggle" aria-expanded={open} onClick={toggle}>
        <ChevronRight className="fold-chevron" size={13}/>
        {isCheckpoint ? <ShieldCheck size={13}/> : isAdvisor ? <Sparkles size={13}/> : part.kind === 'tool' ? (isSubagent ? <Bot size={13}/> : <Terminal size={13}/>) : <FileText size={13}/>}
        <span className={isSubagent ? 'step-title step-title-wide' : 'step-title'} title={title}>{title}</span>
        {subtitle && <span className="step-preview" title={subtitle}>{subtitle}</span>}
      </button>
      {isSubagent && onOpenSubagent && (
        <button
          type="button"
          className="step-subagent-btn"
          onClick={() => onOpenSubagent(candidateIds)}
        >
          {tr('查看子智能体 ↗', 'Inspect subagent ↗')}
        </button>
      )}
      {isAdoptionTool && part.kind === 'tool' && part.done && !isAdopted
        ? <span className="step-state">{tr('未记录', 'Not recorded')}</span>
        : statusNode}
    </div>
    {open && <div className="step-body">
      {part.kind === 'tool' ? <ToolBody tool={part}/> : <MarkdownBlock text={part.text} className="step-prose"/>}
    </div>}
  </div>
}
