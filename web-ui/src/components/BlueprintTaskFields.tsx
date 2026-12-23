import { tr } from '../i18n'

export interface DraftTask {
  taskKey: string
  name: string
  task: string
  stage?: number
  dependsOn?: string[]
  writePaths?: string[]
  acceptance?: string[]
  retryGuidance?: string
}

export function BlueprintTaskFields({ task, tasks, edit, remove, disabled }: {
  task: DraftTask; tasks: DraftTask[]; edit: (patch: Partial<DraftTask>) => void; remove: () => void; disabled: boolean;
}) {
  const allOthers = tasks.filter(item => item.taskKey !== task.taskKey)
  const deps = new Set(task.dependsOn || [])
  return <fieldset className="pix-blueprint-fields" disabled={disabled}>
    <legend>{tr('节点设置', 'Node settings')} · {task.taskKey}</legend>
    <div className="pix-blueprint-field-row">
      <label>{tr('节点名称', 'Node name')}<input className="dsw-input" maxLength={128} value={task.name} onChange={e => edit({ name: e.target.value })}/></label>
      <label>{tr('执行阶段', 'Execution stage')}
        <select className="dsw-input" value={task.stage || 1} onChange={e => edit({ stage: Number(e.target.value) })}>
          {Array.from({ length: 16 }, (_, i) => <option key={i + 1} value={i + 1}>{i + 1}</option>)}
        </select>
      </label>
      <button className="dsw-btn-secondary" type="button" onClick={remove}>{tr('移除此节点', 'Remove node')}</button>
    </div>
    <label>{tr('任务描述', 'Task description')}
      <textarea className="dsw-textarea" rows={3} maxLength={16000} value={task.task} onChange={e => edit({ task: e.target.value })}/>
    </label>
    {allOthers.length > 0 && <div className="pix-blueprint-dep-options" role="group" aria-label={tr('前置节点', 'Prerequisite nodes')}>
      <strong>{tr('前置节点', 'Prerequisites')}</strong>
      {allOthers.map(item => <label key={item.taskKey}>
        <input type="checkbox" checked={deps.has(item.taskKey)} onChange={e => edit({ dependsOn: e.target.checked
          ? [...deps, item.taskKey] : [...deps].filter(key => key !== item.taskKey) })}/>
        {item.name || item.taskKey} ({item.taskKey})
      </label>)}
    </div>}
    <label>{tr('允许写入的工程相对路径（每行一条，留空为只读）', 'Writable project-relative paths (one per line; blank is read-only)')}
      <textarea className="dsw-textarea" rows={2} value={task.writePaths?.join('\n') || ''} onChange={e => edit({ writePaths: e.target.value.split('\n') })}/>
    </label>
    <details open={!!task.acceptance?.some(Boolean) || !!task.retryGuidance}>
      <summary>{tr('验收命令与返工说明', 'Acceptance commands and retry notes')}</summary>
      <label>{tr('测试命令（每行一条）', 'Test commands (one per line)')}
        <textarea className="dsw-textarea" rows={2} value={task.acceptance?.join('\n') || ''} onChange={e => edit({ acceptance: e.target.value.split('\n') })}/>
      </label>
      <label>{tr('返工说明', 'Retry notes')}
        <textarea className="dsw-textarea" rows={2} maxLength={2000} value={task.retryGuidance || ''} onChange={e => edit({ retryGuidance: e.target.value })}/>
      </label>
    </details>
  </fieldset>
}
