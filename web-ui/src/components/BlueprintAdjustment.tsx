import { useLayoutEffect, useRef, useState } from 'react'
import { ChevronDown } from 'lucide-react'
import { tr } from '../i18n'
import type { DraftTask } from './BlueprintTaskFields'
import { errorText } from './blueprintDrafts'
import './BlueprintAdjustment.css'

function validTasks(tasks: DraftTask[]) {
  return Array.isArray(tasks) && tasks.length > 0 && tasks.length <= 16 && tasks.every(row =>
    row && [row.taskKey, row.name, row.task].every(value => typeof value === 'string' && value.trim()) &&
    (row.stage === undefined || (Number.isInteger(row.stage) && row.stage >= 1 && row.stage <= 16)) &&
    (row.retryGuidance === undefined || typeof row.retryGuidance === 'string') &&
    [row.dependsOn, row.writePaths, row.acceptance].every(items => items === undefined ||
      (Array.isArray(items) && items.every(item => typeof item === 'string')))) &&
    new Set(tasks.map(row => row.taskKey)).size === tasks.length
}

export function useBlueprintAdjustment(project: string, goal: string, workspace: string, tasks: DraftTask[], root: string) {
  const [waiting, setWaiting] = useState(false)
  const [preview, setPreview] = useState<DraftTask[]>()
  const [error, setError] = useState('')
  const request = useRef<AbortController | null>(null)

  function cancel() {
    request.current?.abort()
    request.current = null
    setWaiting(false); setPreview(undefined); setError('')
  }

  // A proposal belongs only to the exact draft and directory used to request it.
  useLayoutEffect(() => {
    cancel()
    return () => request.current?.abort()
  }, [project, goal, workspace, tasks, root])

  async function generate(instruction: string) {
    const adjustment = instruction.trim()
    if (request.current || preview || !adjustment || !goal.trim() || workspace !== root) return
    const controller = new AbortController()
    request.current = controller
    setWaiting(true); setError('')
    const timer = window.setTimeout(() => {
      cancel()
      setError(tr('等待建议超时，原草案未改动。请重试。', 'Timed out. The draft is unchanged. Please retry.'))
    }, 120_000)
    const { signal } = controller
    signal.addEventListener('abort', () => window.clearTimeout(timer), { once: true })
    try {
      const response = await fetch('/api/blueprint/plan', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, signal,
        body: JSON.stringify({ project, goal, workspace, tasks, adjustment }),
      })
      const result = await response.json()
      if (signal.aborted) return
      if (!response.ok) throw new Error(result?.error || `HTTP ${response.status}`)
      if (result?.workspace !== workspace) throw new Error(tr('工作目录已变化，请重新打开草案后核对。', 'Workspace changed. Reopen and review this draft.'))
      if (!validTasks(result.tasks)) throw new Error(tr('建议格式无效，原草案未改动。', 'Invalid proposal. The draft is unchanged.'))
      setPreview(result.tasks)
    } catch (cause) {
      if (!signal.aborted) setError(errorText(cause))
    } finally {
      window.clearTimeout(timer)
      if (!signal.aborted) { request.current = null; setWaiting(false) }
    }
  }
  return { waiting, preview, error, cancel, generate, locked: waiting || !!preview }
}

function differences(tasks: DraftTask[], preview: DraftTask[]) {
  const fields: [keyof DraftTask, string][] = [
    ['name', tr('节点名称', 'Name')], ['task', tr('任务描述', 'Task')], ['stage', tr('阶段', 'Stage')],
    ['dependsOn', tr('依赖', 'Dependencies')], ['writePaths', tr('写入范围', 'Writable paths')],
    ['acceptance', tr('测试命令', 'Tests')], ['retryGuidance', tr('返工说明', 'Retry notes')],
  ]
  const before = new Map(tasks.map(task => [task.taskKey, task]))
  const after = new Map(preview.map(task => [task.taskKey, task]))
  return [...new Set([...after.keys(), ...before.keys()])].flatMap(key => {
    const old = before.get(key), next = after.get(key)
    const change = !old ? tr('新增', 'Added') : !next ? tr('删除', 'Removed') : tr('修改', 'Modified')
    const rows = fields.flatMap(([field, label]) => {
      const value = (row: DraftTask) => {
        const raw = row[field] ?? (field === 'stage' ? 1 : '')
        return Array.isArray(raw) ? raw.join('\n') : String(raw)
      }
      if (old && next && value(old) === value(next)) return []
      const display = (row?: DraftTask) => {
        if (!row) return '—'
        return value(row) || <em>{field === 'writePaths' ? tr('只读', 'Read-only') : '—'}</em>
      }
      return [<tr key={field}><th scope="row">{label}</th><td>{display(old)}</td><td>{display(next)}</td></tr>]
    })
    if (!rows.length) return []
    return [<tbody key={key}><tr><th colSpan={3} scope="rowgroup">{change} · {key}</th></tr>{rows}</tbody>]
  })
}

export function BlueprintAdjustment({ state, tasks, disabled, apply }: {
  state: ReturnType<typeof useBlueprintAdjustment>; tasks: DraftTask[]; disabled: boolean; apply: (tasks: DraftTask[]) => void;
}) {
  const [open, setOpen] = useState(false)
  const [instruction, setInstruction] = useState('')
  const { preview, waiting, error, locked, generate, cancel } = state
  const changes = preview && differences(tasks, preview)
  return <section className="pix-blueprint-adjust">
    <button type="button" className="sa2-link" aria-expanded={open} disabled={locked} onClick={() => setOpen(!open)}>
      <ChevronDown size={14}/>{tr('用自然语言调整', 'Adjust in plain language')}
    </button>
    {open && <>
      <label>{tr('调整要求', 'Instructions')}
        <textarea rows={2} className="dsw-textarea" value={instruction} disabled={disabled || locked} maxLength={4000}
          placeholder={tr('例如：把测试拆成独立节点，等实现完成后再执行。', 'For example: Move testing to its own node after implementation.')}
          onChange={e => setInstruction(e.target.value)}/>
      </label>
      {error && <p className="sa2-alert" role="alert">{error}</p>}
      {preview && changes && <>
        <strong role="status">{changes.length ? tr('差异预览', 'Review changes') : tr('建议与当前草案一致', 'No changes proposed')}</strong>
        {!!changes.length && <div className="pix-blueprint-diff" tabIndex={0}>
          <table>
            <thead><tr><th>{tr('字段', 'Field')}</th><th>{tr('当前草案', 'Current draft')}</th><th>{tr('调整建议', 'Proposed')}</th></tr></thead>
            {changes}
          </table>
        </div>}
      </>}
      <div className="pix-blueprint-draft-actions">
        {preview ? <>
          <button className="dsw-btn-primary" type="button" disabled={disabled || !changes?.length} onClick={() => {
            apply(preview); cancel(); setInstruction(''); setOpen(false)
          }}>{tr('应用调整', 'Apply changes')}</button>
          <button className="dsw-btn-secondary" type="button" onClick={cancel}>{tr('放弃调整', 'Discard changes')}</button>
        </> : waiting ? <>
          <span role="status">{tr('正在生成建议…', 'Generating proposal…')}</span>
          <button className="dsw-btn-secondary" type="button" onClick={cancel}>{tr('取消等待', 'Cancel wait')}</button>
        </> : <button className="dsw-btn-secondary" type="button" disabled={disabled || !instruction.trim()}
          onClick={() => void generate(instruction)}>{tr('生成建议', 'Generate proposal')}</button>}
        <span className="sa2-muted">{tr('应用后只保存草案，不会启动任务。', 'Applying saves the draft without starting tasks.')}</span>
      </div>
    </>}
  </section>
}
