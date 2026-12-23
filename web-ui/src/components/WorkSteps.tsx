import { useEffect, useRef, useState } from 'react'
import { Timer, ChevronRight } from 'lucide-react'
import type { LiveActivity } from '../api/chat'
import { formatToolCallBytes } from '../api/live'
import { formatElapsed, formatTokens, turnElapsed, turnModelLabel, type ChatTurn } from '../api/turns'
import { tr } from '../i18n'
import { QUOTES } from '../kernel/quotes'
import { StepCard } from './StepCard'
import { TaskPlanChecklist } from './TaskPlanChecklist'
import { isAdvisorAdoptedPart, isAdvisorAdvicePart, isAdvisorCheckpointTool } from './advisorStep'

const quips=[
  "老板正在背后巡视，小pix快马加鞭赶工中",
  "别催了，小pix已经是您的牛马中的牛码了…牛来！",
  "您有什么乐色话想对小pix说，小pix再忙也不会脱发",
  "小pix正在疯狂敲键盘，咖啡因浓度急速上升",
  "代码在编译，头发在燃烧，小pix在坚持",
  "正在召唤 token 精灵，请稍候",
  "您的需求已收到，小pix正在上演速度与激情",
  "这不是卡顿，是小pix在斟酌措辞的艺术",
  "小pix正在与 bug 大军激战，胜利在望",
  "键盘微微冒烟，小pix毫发无损，继续输出",
  "正在为您打磨智慧的结晶，请多给小pix一点时间",
  "小pix的 token 余额在哭泣，但牛马不言放弃",
  "灵感正在路上，堵车中…马上就到！",
  "小pix正在逐行雕琢代码，像绣花一样认真",
  "正在申请调集更多算力，老板请稍安勿躁",
  "小pix目测了一下需求：问题不大！",
  "正在把咖啡转化为代码，转化率百分百",
  "小pix正在翻阅祖传代码秘籍",
  "偷瞄了一眼答案——是从未来发来的完美实现",
  "小pix打出「深思熟虑」，效果拔群！",
  "状态：满血；进度：飞速推进中",
  "你先出去走走，小pix替你盯会儿屏幕",
  "别人还在缓冲，小pix已经遥遥领先",
  "尊啝假啝？小pix已经在敲代码了，尊啝！",
  "卷王模式已拉满，小pix今天也是卷动力十足",
  "打工人打工魂，小pix敲码格外有精神",
  "小pix是你的赛博搭子：搭子出手，代码我有",
  "泼天的富贵轮到小pix了，正在稳稳接住",
  "小pix已被这段代码硬控三十秒",
  "这不是班味，这是纯正的代码味",
  "主打一个靠谱：小pix正在认真搓代码",
  "包的包的，这个需求小pix拿捏得死死的",
  "六边形战士小pix上线：能写、能查、能改",
  "家人们谁懂啊，小pix写的代码把自己都感动了",
  "小pix正在敲电子木鱼：功德+1，bug-1",
  "小丑竟是那个bug，不是小pix",
  "对bug说：退！退！退！",
  "小pix一度红温，现已满血复活",
  "奥利给！小pix已经进入冲刺状态",
  "重启能解决 99% 的问题，小pix正在核对剩下 1%",
  "小pix正在面向玄学编程，木鱼已就位",
  "小pix偏不复制粘贴，坚持现场手搓",
  "Stack Overflow 已阅，小pix正在融会贯通",
  "小pix相信光，也相信这个需求马上就好",
  "集齐七段代码，召唤一个完美功能",
  "转发这条小pix，代码永不报错（玄学向）",
  "小pix的水逆已退散，锦鲤正在上班",
  "一整个拿捉住了！小pix对需求了如指掌",
  "在线等，挺急的——小pix正在火速生成",
  "什么是快乐星球？写完代码就是快乐星球",
  "小pix不当显眼包，专治各种显眼bug",
  "小pix已切换特种兵模式：高速高效高能",
  "city不city？小pix的代码丝滑得很",
  "键盘敲出火星子，小pix依旧稳如老狗",
  "小pix：那咋了？需求再难也要冲！",
  "代码虐小pix千百遍，小pix待它如初恋",
  "一根网线一杯水，小pix今日产出已拉满"
]
const STEP_PAGE = 40

const retryLabel = () => tr('自动重试', 'Retrying')

export function formatLiveActivity(activity?: LiveActivity, finishing = false): string {
  if (activity?.kind === 'retrying') {
    const { attempt, maxAttempts, delayMs } = activity
    const count = attempt ? ` ${attempt}${maxAttempts && attempt <= maxAttempts ? `/${maxAttempts}` : ''}` : ''
    const delay = delayMs ? ` · ${tr('退避', 'Backoff')} ${delayMs / 1000}s` : ''
    return `${retryLabel()}${count}${delay}`
  }
  if (finishing) return tr('正在收尾', 'Finishing up')
  if (!activity) return tr('执行中', 'Working')
  if (activity.kind === 'waiting') return tr('等待模型响应', 'Waiting for model')
  if (activity.kind === 'thinking') return tr('思考中', 'Thinking')
  if (activity.kind === 'toolcall') {
    const base = tr('准备工具', 'Preparing tool')
    const head = activity.toolName ? `${base}: ${activity.toolName}` : base
    return activity.toolBytes && activity.toolBytes > 0
      ? `${head} (${formatToolCallBytes(activity.toolBytes)})`
      : `${head}`
  }
  if (activity.kind === 'tool_exec') {
    const base = tr('执行工具', 'Running tool')
    return activity.toolName ? `${base} ${activity.toolName}` : `${base}`
  }
  if (activity.kind === 'compacting') return tr('上下文压缩中', 'Compacting context')
  return tr('正在回复', 'Responding')
}

export function WorkSteps({ turn, busy, finishing = false, follow, expandByDefault, onOpenSubagent }: {
  turn: ChatTurn; busy: boolean; finishing?: boolean; follow: boolean; expandByDefault: boolean
  onOpenSubagent?: (candidateIds: string[]) => void
}) {
  const { steps, liveActivity, usage, advisorUsage } = turn
  const [now, clock] = useState(() => Date.now())
  const quip = useRef(Math.floor(Math.random() * quips.length))
  // 名人名言与俏皮话错位轮换（每 20 秒），从整个库中不重复地抽取
  const quote = useRef(Math.floor(Math.random() * QUOTES.length))
  const defaultOpen = busy || expandByDefault
  const [fold, setFold] = useState({ busy, expandByDefault, open: defaultOpen })
  const [thoughtsOpen, setThoughtsOpen] = useState<boolean | null>(null)
  const [manualSteps, setManualSteps] = useState<Record<string, boolean>>({})
  const [visible, setVisible] = useState(STEP_PAGE)
  const preferenceChanged = fold.expandByDefault !== expandByDefault
  const modeChanged = fold.busy !== busy || preferenceChanged
  const open = modeChanged ? (preferenceChanged ? expandByDefault : defaultOpen) : fold.open
  if (modeChanged) setFold({ busy, expandByDefault, open })

  useEffect(() => {
    if (!busy) return
    clock(Date.now())
    const timer = setInterval(() => clock(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [busy])
  if (!busy && !steps.length && !turn.plan) return null

  const thoughts = steps.filter(s => s.part.kind === 'thinking').length
  const tools = steps.filter(s => s.part.kind === 'tool').length
  const advisorSteps = steps.filter(s => isAdvisorAdvicePart(s.part)).length
  const adoptedSteps = steps.filter(s => isAdvisorAdoptedPart(s.part)).length
  const checkpointSteps = steps.filter(s => isAdvisorCheckpointTool(s.part)).length
  const elapsedMs = turnElapsed(turn, busy ? now : undefined)
  const secs = elapsedMs === undefined ? undefined : Math.floor(elapsedMs / 1000)
  const elapsed = formatElapsed(elapsedMs)
  const retrying = liveActivity?.kind === 'retrying'
  const summary = [busy ? retrying ? retryLabel() : finishing ? tr('正在收尾', 'Finishing up') : tr('执行中') : tr('已思考并执行')]
  if (thoughts) summary.push(tr('{n} 段思考').replace('{n}', String(thoughts)).replace(' ', '\u00A0'))
  if (tools) summary.push(tr('{n} 次工具').replace('{n}', String(tools)).replace(' ', '\u00A0'))
  if (elapsed) summary.push(elapsed.replace(' ', '\u00A0'))
  if (!busy && usage && usage.total > 0) summary.push(`⇅ ${formatTokens(usage.total).replace(' ', '\u00A0')}`)
  const usageTip = !busy && usage && usage.total > 0
    ? [
        `${tr('总消耗', 'Total')}: ${Math.round(usage.total).toLocaleString()} tok`,
        usage.input > 0 ? `${tr('输入', 'In')}: ${formatTokens(usage.input)}` : '',
        usage.output > 0 ? `${tr('输出', 'Out')}: ${formatTokens(usage.output)}` : '',
        usage.cacheRead > 0 ? `${tr('缓存', 'Cache')}: ${formatTokens(usage.cacheRead)}` : '',
      ].filter(Boolean).join(' · ')
    : undefined
  const hidden = Math.max(0, steps.length - visible)
  const liveText = busy ? formatLiveActivity(liveActivity, finishing) : ''
  const currentQuip = tr(quips[(quip.current + Math.floor((secs ?? 0) / 20)) % quips.length])
  // 完成该轮的模型，形如「deepseek-v4-flash · custom」+ 思考级别（与截图样式一致）。
  const modelLabel = turnModelLabel(turn)
  const modelTier = turn.thinkingLevel || ''
  const modelTitle = modelLabel
    ? tr('本轮由该模型完成', 'Completed by this model') + `: ${modelLabel}${modelTier ? ` (${modelTier})` : ''}`
    : undefined
  const advisorUsageText = (advisorUsage || []).map(item =>
    `${item.model || tr('未知模型', 'Unknown model')} · ${formatTokens(item.tokens).replace(' ', '\u00A0')}`).join(' · ')
  const currentQuote = QUOTES[(quote.current + Math.floor((secs ?? 0) / 20)) % QUOTES.length]

  return <section className="turn-work">
    <button type="button" className="work-summary" title={usageTip} onClick={() => setFold({ busy, expandByDefault, open: !open })} aria-expanded={open}>
      {busy && <span className="run-ring work-head-ring" aria-hidden="true"/>}
      <ChevronRight className="fold-chevron" size={13}/>
      <Timer size={14}/>
      <span className="work-summary-main">
      <span className="work-summary-text">
        <span>{summary.join(' · ')}</span>
        {!!advisorUsageText && <span className="work-advisor-usage"
          title={`${tr('顾问模型消耗', 'Advisor model usage')}: ${advisorUsageText}`}>
          {` · ${tr('顾问：', 'Advisor: ')}${advisorUsageText}`}
        </span>}
        {advisorSteps > 0 && <span className="work-advisor-count">{` · ${tr('顾问介入 {n} 次', 'Advisor {n}').replace('{n}', String(advisorSteps)).replace(' ', '\u00A0')}`}</span>}
        {checkpointSteps > 0 && <span className="work-checkpoint-count">{` · ${tr('顾问核验 {n} 次', 'Verified {n}').replace('{n}', String(checkpointSteps)).replace(' ', '\u00A0')}`}</span>}
      {adoptedSteps > 0 && <span className="work-adopted-count">{` · ${tr('已采纳 {n} 次', 'Adopted {n}').replace('{n}', String(adoptedSteps)).replace(' ', '\u00A0')}`}</span>}
        {modelLabel && <span className="work-model" title={modelTitle}>
          {` · `}<span className="work-model-name">{modelLabel}</span>
          {modelTier && <span className="work-model-tier">{modelTier}</span>}
        </span>}
      </span>
      </span>
    </button>
    {open && !!steps.length && <div className="work-trace">
      {hidden > 0 && <button type="button" className="work-more" onClick={() => setVisible(n => n + STEP_PAGE)}>
        ↑ {tr('显示更早步骤')} ({hidden})
      </button>}
      {steps.slice(hidden).map(step => {
        const thought = step.part.kind === 'thinking'
        const auto = busy && (step.part.kind === 'tool' ? !step.part.done : step.reasoningLive && follow)
        const expanded = (thought ? thoughtsOpen : manualSteps[step.id]) ?? auto
        return <StepCard key={step.id} step={step} open={expanded} busy={busy} onOpenSubagent={onOpenSubagent} toggle={() => {
          if (thought) setThoughtsOpen(!expanded)
          else setManualSteps(prev => ({ ...prev, [step.id]: !expanded }))
        }}/>
      })}
    </div>}
    {!busy && turn.plan && <TaskPlanChecklist plan={turn.plan} />}
    {busy && <div className="work-live-bar" role="status" aria-live="polite">
      <div className="work-live-row">
        <span className="run-ring work-tail-ring" aria-hidden="true"/>
        <span className="work-live-status">{liveText}</span>
      </div>
      {!finishing && !retrying && <small className="work-quip">{currentQuip}</small>}
      {!finishing && !retrying && currentQuote && <small className="work-quote" title={tr('名人名言', 'Quote')}>
        <span className="work-quote-text">{currentQuote.text}</span>
        <span className="work-quote-author">—— {currentQuote.author}（{currentQuote.year}）</span>
      </small>}
    </div>}
  </section>
}
