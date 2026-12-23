import { useEffect, useRef, useState } from 'react'
import { apiPost, type ProjectInfo } from '../api/client'
import { tr } from '../i18n'
import { errorText, type Draft } from './blueprintDrafts'

export const templateApi = '/api/blueprint/templates/'
type Plan = Pick<Draft, 'goal' | 'tasks' | 'workspace' | 'maxParallel'>
type TemplateRow = { id: string; title: string; parameters: string[]; taskCount: number; updatedAt: number; builtin: boolean }

export function BlueprintTemplates({ projects, project, choose, review }: {
  projects: ProjectInfo[]; project: string; choose: (path: string) => void; review: (plan: Plan) => void;
}) {
  const [rows, setRows] = useState<TemplateRow[]>()
  const [selected, select] = useState('')
  const [values, setValues] = useState<Record<string, string>>({})
  const [revision, reload] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const input = useRef<HTMLInputElement>(null)
  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  useEffect(() => {
    if (!project) return
    let live = true
    apiPost<{templates: TemplateRow[]}>(templateApi + 'list', { project }).then(data => {
      if (live) setRows(data.templates)
    }, e => { if (live) setError(errorText(e)) })
    return () => { live = false }
  }, [project, revision])

  async function run(action: () => Promise<void>) {
    if (!project || busy) return
    setBusy(true); setError('')
    try { await action() }
    catch (e) { setError(errorText(e)) }
    finally { setBusy(false) }
  }
  const render = (id: string, args: Record<string, string>) => run(async () => {
    const { plan } = await apiPost<{plan: Plan}>(templateApi + 'render', { project, id, values: args })
    if (mounted.current) review(plan)
  })
  const remove = (id: string) => run(async () => {
    if (!window.confirm(tr('删除模板？已创建的草案和预约不受影响。', 'Delete template? Drafts and schedules will be kept.'))) return
    await apiPost(templateApi + 'delete', { project, id })
    reload(n => n + 1)
  })
  const download = (id: string) => run(async () => {
    if (!window.confirm(tr('导出包含完整任务、命令和手动插入的 Skill 文本。分享前请检查敏感信息。',
      'The export includes instructions, commands and inserted skill text. Review before sharing.'))) return
    const data = await apiPost<{document: unknown}>(templateApi + 'get', { project, id })
    if (!mounted.current) return
    const a = document.createElement('a')
    a.href = URL.createObjectURL(new Blob([JSON.stringify(data.document)], { type: 'application/json' }))
    a.download = `blueprint-${id}.json`
    a.click(); window.setTimeout(() => URL.revokeObjectURL(a.href), 30000)
  })
  const upload = (file: File) => run(async () => {
    if (file.size > 512 * 1024) throw new Error(tr('模板文件不能超过 512 KiB', 'Template file exceeds 512 KiB'))
    const document: unknown = JSON.parse(await file.text())
    if (!mounted.current || !window.confirm(tr('作为新模板导入？不会启动任务。使用前请检查全部节点、写入范围和命令。',
      'Import as a new template? Review every task, write path and command before launching.'))) return
    await apiPost(templateApi + 'save', { project, document })
    select(''); reload(n => n + 1)
  })

  return <section className="pix-blueprint pix-templates">
    <div className="pix-blueprint-controls">
      <label>{tr('工程', 'Project')}
        <select className="dsw-input" value={project} disabled={busy || !project} onChange={e => choose(e.target.value)}>
          {projects.map(p => <option key={p.path} value={p.path}>{p.name}</option>)}
        </select>
      </label>
      <button type="button" className="sa2-link" disabled={busy || !project} onClick={() => { setError(''); reload(n => n + 1) }}>{tr('刷新', 'Refresh')}</button>
      <span className="sa2-grow"/>
      <input ref={input} type="file" accept=".json,application/json" hidden onChange={e => {
        const file = e.target.files?.[0]; e.target.value = ''; if (file) void upload(file)
      }}/>
      <button type="button" className="dsw-btn-secondary sa2-btn-sm" disabled={busy || !project} onClick={() => input.current?.click()}>{tr('导入 JSON', 'Import JSON')}</button>
    </div>
    {error && <p className="sa2-alert" role="alert">{error}</p>}
    <p className="sa2-muted">{!project ? tr('请先添加本地工程。', 'Add a local project first.') : tr(
      '在草案中另存模板，或从通过验收的批次提取。复用只生成草案，请按当前工程核对任务、路径和验收命令。',
      'Save a draft or a verified batch as a template. Always review tasks, paths and commands in the new draft.')}</p>
    <div className="pix-draft-rows">
      {rows?.map(row => {
        const open = selected === row.id
        const use = () => {
          if (!row.parameters.length) return void render(row.id, {})
          setValues({}); select(open ? '' : row.id)
        }
        return <article key={row.id}>
          <div className="pix-draft-row">
            <button type="button" className="pix-draft-title" disabled={busy} onClick={use}>
              <strong title={row.title}>{row.title}</strong>
              <small>{row.builtin ? tr('内置示例', 'Built-in') : new Date(row.updatedAt * 1000).toLocaleString()} · {row.taskCount} {tr('个节点', 'nodes')} · {row.parameters.length} {tr('个参数', 'parameters')}</small>
            </button>
            <button type="button" className="dsw-btn-secondary sa2-btn-sm" disabled={busy} onClick={use}>
              {!row.parameters.length ? tr('创建草案', 'Create draft') : open ? tr('收起', 'Collapse') : tr('填写参数', 'Set parameters')}
            </button>
            <button type="button" className="sa2-link" disabled={busy} onClick={() => void download(row.id)}>{tr('导出', 'Export')}</button>
            {!row.builtin && <button type="button" className="sa2-link" disabled={busy} onClick={() => void remove(row.id)}>{tr('删除', 'Delete')}</button>}
          </div>
          {open && <form className="pix-template-fields" onSubmit={e => { e.preventDefault(); void render(row.id, values) }}>
            {row.parameters.map(k => <label key={k}>{k}
              <input className="dsw-input" required maxLength={512} disabled={busy} value={Object.hasOwn(values, k) ? values[k] : ''}
                onChange={e => setValues({ ...values, [k]: e.target.value })}/>
            </label>)}
            <button className="dsw-btn-primary sa2-btn-sm" type="submit" disabled={busy}>{tr('创建草案', 'Create draft')}</button>
          </form>}
        </article>
      })}
    </div>
  </section>
}
