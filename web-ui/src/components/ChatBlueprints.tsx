import { useEffect, useRef, useState } from 'react'
import type { ProjectInfo } from '../api/client'
import { tr } from '../i18n'
import { chatPost } from './chatBlueprint'
import { type Draft, errorText } from './blueprintDrafts'
import { BlueprintDraftEditor } from './BlueprintDraftEditor'
import { ChatBlueprintPlanner } from './ChatBlueprintPlanner'
import { BatchTotals } from './WorkerEvidence'
import { BoardStatus } from './WorkerBoardCards'
import { boardUrl, summarizeGoal, useBoardData, type BatchRow, type BatchReport } from './workerBoardData'
import '../styles/blueprint.css'
import '../styles/worker-board.css'
import '../styles/superagent-board.css'
import './ChatBlueprints.css'

interface Feed {
  drafts: Pick<Draft, 'id' | 'revision' | 'tasks' | 'goal'>[]
  batches: BatchRow[]
  enabled: boolean
  paused: boolean
}
interface Props {
  project: ProjectInfo; sessionFile: string; goal?: string; close: (created: boolean) => void
  openBatch: (id: string) => void; toast?: (message: string) => void
}

function BatchCard({ batch, openBatch, latest }: { batch: BatchRow; openBatch: Props['openBatch']; latest: boolean }) {
  const [read, setRead] = useState(false)
  const { data, error } = useBoardData<BatchReport>((read || latest) && batch.hasReport
    ? `${boardUrl}/batches/${encodeURIComponent(batch.batchId)}/report` : '')
  const counts = batch.counts
  return <article className="chat-bp-card" data-batch={batch.batchId}>
    <div className="chat-bp-row">
      <strong title={batch.userGoal}>{summarizeGoal(batch.userGoal)}</strong>
      <BoardStatus status={batch.status}/>
      <button type="button" className="dsw-ghost-sm" onClick={() => openBatch(batch.batchId)}>{tr('查看执行蓝图', 'View Blueprint')}</button>
    </div>
    <div className="chat-bp-row" role="status">
      <span>{tr('完成', 'Done')} {counts.done}/{batch.workerCount}</span>
      {!!counts.running && <span>{tr('运行中', 'Running')} {counts.running}</span>}
      {!!counts.queued && <span>{tr('排队', 'Queued')} {counts.queued}</span>}
      {!!counts.failed && <span>{tr('失败', 'Failed')} {counts.failed}</span>}
      {!!counts.aborted && <span>{tr('已终止', 'Stopped')} {counts.aborted}</span>}
      {!!counts.needsHuman && <b>{tr('需要你处理', 'Needs you')} {counts.needsHuman}</b>}
      <BatchTotals batch={batch}/>
      {!!batch.requiredChecks && <span>{tr('验收', 'Checks')} {batch.verifiedCount}/{batch.requiredChecks}</span>}
    </div>
    {!read && latest && data?.text && <small className="chat-bp-result">{data.text.slice(0, 320)}</small>}
    {batch.hasReport && <details onToggle={e => setRead(e.currentTarget.open)}>
      <summary>{tr('执行结果', 'Execution report')}</summary>
      {read && <pre>{data?.text || data?.routerNote || error || tr('正在读取…', 'Loading…')}</pre>}
    </details>}
  </article>
}

export function ChatBlueprints({ project, sessionFile, goal, close, openBatch, toast }: Props) {
  const [feed, setFeed] = useState<Feed>()
  const [revision, refresh] = useState(0)
  const [editing, setEditing] = useState<Draft>()
  const [loading, setLoading] = useState(false)
  const [problem, report] = useState('')
  const [expanded, expand] = useState(false)
  const [focus, setFocus] = useState('')
  const section = useRef<HTMLElement>(null)
  const pending = useRef<AbortController | null>(null)
  const path = project.path
  useEffect(() => () => pending.current?.abort(), [])
  useEffect(() => {
    const controller = new AbortController()
    let timer = 0
    const { signal } = controller
    async function load() {
      try {
        const data = await chatPost<Feed>('drafts/conversation', { project: path, sessionFile }, signal)
        if (signal.aborted) return
        setFeed(data); report('')
        if (data.batches.some(b => !b.finishedAt && b.status !== 'interrupted')) {
          timer = window.setTimeout(load, document.hidden ? 15000 : 3000)
        }
      } catch (e) { if (!signal.aborted) report(errorText(e)) }
    }
    void load()
    const resume = () => { if (!document.hidden) refresh(n => n + 1) }
    document.addEventListener('visibilitychange', resume)
    return () => {
      controller.abort(); window.clearTimeout(timer)
      document.removeEventListener('visibilitychange', resume)
    }
  }, [path, sessionFile, revision])
  useEffect(() => {
    if (!focus || !section.current) return
    const target = Array.from(section.current.querySelectorAll<HTMLElement>('article')).find(el =>
      el.dataset.draft === focus || el.dataset.batch === focus)
    if (target) { target.scrollIntoView({ block: 'nearest' }); setFocus('') }
  }, [feed, focus])

  async function edit(id: string) {
    if (pending.current) return
    const controller = new AbortController()
    pending.current = controller; setLoading(true)
    try {
      const { draft } = await chatPost<{ draft: Draft }>('drafts/get', { project: path, id }, controller.signal)
      if (controller.signal.aborted) return
      if (draft.sessionFile !== sessionFile) throw new Error(tr('草案所属对话已变化', 'Draft chat changed'))
      setEditing(draft)
    } catch (e) {
      if (!controller.signal.aborted) { toast?.(errorText(e)); refresh(n => n + 1) }
    } finally { pending.current = null; setLoading(false) }
  }
  function update(id: string) {
    setEditing(undefined); setFocus(id); refresh(n => n + 1)
  }
  const drafts = feed?.drafts || []
  const batches = feed?.batches || []
  const hasCards = drafts.length > 0 || batches.length > 0
  const compact = !expanded && !focus
  const visible = compact ? batches.filter((b, i) => !b.finishedAt || b.counts.needsHuman || i === 0) : batches
  const hidden = visible.length < batches.length || drafts.length > 1
  return <>
    {goal !== undefined && <ChatBlueprintPlanner project={project} sessionFile={sessionFile} initialGoal={goal}
      close={() => close(false)} created={id => { close(true); update(id) }}/>}
    {(hasCards || focus) && <section className="chat-blueprints" ref={section} aria-label={tr('对话蓝图', 'Chat Blueprints')}>
      <div className="chat-bp-row">
        <strong>{tr('对话蓝图', 'Chat Blueprints')}</strong>
        {(hidden || expanded) && <button className="dsw-ghost-sm" type="button" onClick={() => expand(value => !value)}>
          {expanded ? tr('收起', 'Collapse') : tr('更多记录', 'More')}</button>}
        <button type="button" className="dsw-ghost-sm" onClick={() => refresh(n => n + 1)}>{tr('刷新', 'Refresh')}</button>
      </div>
      {problem && <small role="alert">{tr('无法更新蓝图：', 'Blueprint unavailable: ')}{problem}</small>}
      {(compact ? drafts.slice(0, 1) : drafts).map(row => <article key={row.id} data-draft={row.id} className="chat-bp-card">
        <div className="chat-bp-row">
          <strong title={row.goal}>{summarizeGoal(row.goal) || tr('未命名草案', 'Untitled draft')}</strong>
          <span>{tr('草案 · 未执行', 'Draft · Not started')}</span>
          <button type="button" className="dsw-btn-secondary" disabled={loading} onClick={() => edit(row.id)}>
            {tr('审核与调整', 'Review and edit')}</button>
        </div>
        <ol>{row.tasks.map((t, i) => <li key={i} title={t.task}>
          {tr('阶段', 'Stage')} {t.stage} · {t.name} — {t.task || tr('待填写', 'Not specified')}
        </li>)}</ol>
      </article>)}
      {visible.map((batch, i) => <BatchCard batch={batch} openBatch={openBatch} latest={i === 0} key={batch.batchId}/>)}
    </section>}
    {editing && <BlueprintDraftEditor project={project} initial={editing} canLaunch={!!feed?.enabled && !feed.paused}
      close={() => update(editing.id)} onLaunch={(id, warning) => {
        if (warning) toast?.(tr('任务已启动，关联更新失败；请到任务中心查看，勿重复执行。',
          'Launched, but linking failed. Check Task center; do not launch again.'))
        update(warning ? '' : id)
      }}/>}
  </>
}
