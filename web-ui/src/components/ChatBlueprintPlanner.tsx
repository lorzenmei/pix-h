import { useEffect, useRef, useState } from 'react'
import type { ProjectInfo } from '../api/client'
import { tr } from '../i18n'
import { type Draft, errorText } from './blueprintDrafts'
import { chatPost } from './chatBlueprint'
import { PixDialog } from './PixDialog'

interface Preview { history: string; structure: string; contextId: string }

export function ChatBlueprintPlanner({ project, sessionFile, initialGoal, close, created }: {
  project: ProjectInfo; sessionFile: string; initialGoal: string; close: () => void; created: (id: string) => void
}) {
  const [goal, setGoal] = useState(initialGoal || tr('根据当前对话的约定，规划尚未完成的工程任务。',
    'Plan the remaining project work based on the decisions in this chat.'))
  const [includeHistory, history] = useState(true)
  const [includeStructure, structure] = useState(true)
  const [preview, setPreview] = useState<Preview>()
  const [refresh, reload] = useState(0)
  const [error, report] = useState('')
  const [phase, setPhase] = useState<'plan' | 'save'>()
  const [generated, setGenerated] = useState<Draft>()
  const request = useRef<AbortController | null>(null)
  const busy = !!phase
  useEffect(() => () => request.current?.abort(), [])
  useEffect(() => {
    const controller = new AbortController()
    const chat = { sessionFile, includeHistory, includeStructure }
    setPreview(undefined); report('')
    chatPost<Preview>('preview', { project: project.path, chat }, controller.signal).then(data => {
      if (!controller.signal.aborted) setPreview(data)
    }, e => { if (!controller.signal.aborted) report(errorText(e)) })
    return () => controller.abort()
  }, [project.path, sessionFile, includeHistory, includeStructure, refresh])

  async function generate() {
    if (request.current || !goal.trim() || !preview) return
    const controller = new AbortController()
    request.current = controller
    const { signal } = controller
    report('')
    try {
      let draft = generated
      if (!draft) {
        setPhase('plan')
        const result = await chatPost<Pick<Draft, 'tasks' | 'workspace'>>('plan', {
          project: project.path, goal: goal.trim(), chat: { sessionFile, includeHistory, includeStructure },
          contextId: preview.contextId,
        }, signal, 120000)
        if (signal.aborted) return
        draft = { id: crypto.randomUUID(), revision: 0, goal: goal.trim(), sessionFile,
          workspace: result.workspace, tasks: result.tasks }
        setGenerated(draft)
      }
      setPhase('save')
      await chatPost('drafts/save', { project: project.path, ...draft }, signal)
      if (!signal.aborted) created(draft.id)
    } catch (e) {
      if (!signal.aborted) report(errorText(e))
    } finally {
      if (request.current === controller) { request.current = null; setPhase(undefined) }
    }
  }
  function dismiss() {
    if (phase === 'save') return
    request.current?.abort()
    close()
  }
  return <PixDialog title={tr('从对话生成蓝图', 'Draft a Blueprint from chat')} onClose={dismiss}>
    <div className="chat-bp-planner">
      <strong>{project.name}</strong>
      <label>{tr('工程目标', 'Project goal')}
        <textarea autoFocus className="dsw-textarea" rows={3} maxLength={10000} disabled={busy || !!generated}
          value={goal} onChange={e => setGoal(e.target.value)}/>
      </label>
      <div className="chat-bp-row">
        <label><input type="checkbox" checked={includeHistory} disabled={busy || !!generated}
          onChange={e => history(e.target.checked)}/>{tr('最近对话', 'Recent chat')}</label>
        <label><input type="checkbox" checked={includeStructure} disabled={busy || !!generated}
          onChange={e => structure(e.target.checked)}/>{tr('工程结构', 'Project structure')}</label>
        <button type="button" className="dsw-ghost-sm" disabled={busy || !!generated} onClick={() => reload(n => n + 1)}>
          {tr('刷新预览', 'Refresh preview')}</button>
      </div>
      {preview ? <details>
        <summary>{tr('查看将附带的上下文', 'Preview included context')} · {preview.history.length + preview.structure.length} {tr('字符', 'characters')}</summary>
        <pre>{[preview.history, preview.structure].filter(Boolean).join('\n\n') || tr('仅发送工程目标', 'Goal only')}</pre>
      </details> : !error && <p role="status">{tr('正在本机读取预览…', 'Loading local preview…')}</p>}
      <small>{tr('生成时会将目标和所选上下文发送给规划模型，可能消耗额度。不会启动 Worker。',
        'Generation sends the goal and selected context to the planning model and may incur usage. It does not start workers.')}</small>
      {error && <p role="alert">{error}</p>}
      <div className="chat-bp-row">
        <button type="button" className="dsw-btn-secondary" disabled={phase === 'save'} onClick={dismiss}>
          {busy ? tr('取消等待', 'Cancel wait') : tr('取消', 'Cancel')}</button>
        <button type="button" className="dsw-btn-primary" disabled={busy || !preview || !goal.trim() || goal.length > 10000} onClick={generate}>
          {phase === 'plan' ? tr('正在规划…', 'Planning…') : phase === 'save' ? tr('正在保存…', 'Saving…')
            : generated ? tr('重试保存', 'Retry save') : tr('生成草案', 'Generate draft')}</button>
      </div>
    </div>
  </PixDialog>
}
