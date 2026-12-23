import { useState } from 'react'
import { apiPost } from '../api/client'
import { tr } from '../i18n'
import { errorText } from './blueprintDrafts'
import { templateApi } from './BlueprintTemplates'

export function BlueprintReuse({ disabled, ready, schedule, save }: {
  disabled: boolean; ready: boolean; schedule: (runAt: number) => Promise<void>; save: (title: string) => Promise<boolean>
}) {
  const [title, setTitle] = useState('')
  const [at, setAt] = useState('')
  const [saved, setSaved] = useState('')
  const runAt = new Date(at).getTime() / 1000
  return <details className="pix-reuse">
    <summary>{tr('另存模板与单次预约', 'Save template or schedule once')}</summary>
    <p className="sa2-muted">{tr('目标、任务描述、返工说明和写入路径可用 {{参数名}}。模板不保存工程位置、会话关联或预约。',
      'Use {{name}} in the goal, task, retry notes or write paths. Templates exclude workspace, chat links and schedules.')}</p>
    <div className="pix-template-fields">
      <label>{tr('模板名称', 'Template name')}<input className="dsw-input" maxLength={100} value={title} disabled={disabled}
        onChange={e => { setTitle(e.target.value); setSaved('') }}/></label>
      <button type="button" className="dsw-btn-secondary" disabled={disabled || !title.trim()} onClick={async () => {
        setSaved('')
        if (await save(title.trim())) { setSaved(title.trim()); setTitle('') }
      }}>{tr('另存为模板', 'Save as template')}</button>
      {saved && <span role="status">{tr('已存入模板：', 'Saved template: ')}{saved}</span>}
    </div>
    <div className="pix-template-fields">
      <label>{tr('本地时间 · 未来 7 天内', 'Local time · next 7 days')}
        <input type="datetime-local" className="dsw-input" value={at} disabled={disabled || !ready} onChange={e => setAt(e.target.value)}/>
      </label>
      <button type="button" className="dsw-btn-secondary" disabled={disabled || !ready || !Number.isFinite(runAt)}
        onClick={() => void schedule(runAt)}>{tr('授权预约一次', 'Authorize once')}</button>
    </div>
    <p className="sa2-muted">{tr('仅限本次后端运行期间。可在草案页取消。修改草案、错过时间或重启后不补跑。',
      'Cancel under Drafts. No catch-up after a restart, a missed time or a draft change.')}</p>
  </details>
}

export function SkillExcerpt({ project, disabled, insert }: {
  project: string; disabled: boolean; insert: (text: string) => void
}) {
  const [skills, setSkills] = useState<string[]>()
  const [name, setName] = useState('')
  const [text, setText] = useState('')
  const [truncated, setTruncated] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function request(key?: string) {
    setBusy(true); setError(''); setText(''); setName(key || '')
    try {
      if (!key) {
        const data = await apiPost<{skills: string[]}>(templateApi + 'skills', { project })
        setSkills(data.skills)
      } else {
        const data = await apiPost<{excerpt: string; truncated: boolean}>(templateApi + 'skills', { project, name: key })
        setText(data.excerpt); setTruncated(data.truncated)
      }
    } catch (e) { setError(errorText(e)) }
    finally { setBusy(false) }
  }
  return <details className="pix-reuse" onToggle={e => { if (e.currentTarget.open && !skills && !busy) void request() }}>
    <summary>{tr('引用本地 Skill', 'Insert local skill excerpt')}</summary>
    {error && <p className="sa2-alert" role="alert">{error}</p>}
    {skills && <select className="dsw-input" disabled={disabled || busy} value={name} onChange={e => void request(e.target.value)}>
      <option value="">{skills.length ? tr('选择并预览', 'Choose to preview') : tr('没有可用 Skill', 'No available skills')}</option>
      {skills.map(s => <option key={s}>{s}</option>)}
    </select>}
    {name && !busy && !error && <>
      <p className="sa2-muted">{tr('摘录将变成任务正文，可能随任务发送给模型或随模板导出。请删去敏感内容。不会启用工具或权限。',
        'The excerpt becomes task text sent to models and included in exports. Remove sensitive data. This grants no tools or permissions.')}</p>
      {truncated && <p>{tr('仅预览前 4000 字符', 'First 4,000 characters only')}</p>}
      <textarea className="dsw-textarea" rows={5} maxLength={4000} disabled={disabled} value={text} onChange={e => setText(e.target.value)}/>
      <button type="button" className="dsw-btn-secondary" disabled={disabled || !text.trim()} onClick={() => {
        insert(`\n\n[Skill: ${name}]\n${text.trim()}`); setText(''); setName('')
      }}>{tr('插入当前任务', 'Insert into current task')}</button>
    </>}
  </details>
}
