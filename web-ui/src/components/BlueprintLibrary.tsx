import type { ProjectInfo } from '../api/client'
import { tr } from '../i18n'
import { BlueprintSchedules } from './BlueprintSchedules'
import type { DraftSummary } from './blueprintDrafts'
import { summarizeGoal } from './workerBoardData'

export function BlueprintLibrary({ projects, project, rows, busy, choose, resume, remove, returnTo, create, refresh, showBatch }: {
  showBatch: (id: string) => void;
  projects: ProjectInfo[]; project: string; rows?: DraftSummary[]; busy: boolean;
  choose: (project: string) => void; resume: (draft: DraftSummary) => void; remove: (draft: DraftSummary) => void;
  returnTo?: (file: string) => void; create: () => void; refresh: () => void;
}) {
  return <section className="pix-blueprint pix-draft-library" aria-label={tr('工程草案', 'Project drafts')}>
    <div className="pix-blueprint-controls">
      <label>{tr('工程', 'Project')}
        <select className="dsw-input" value={project} disabled={busy || !project} onChange={e => choose(e.target.value)}>
          {!projects.length && <option value="">{tr('未登记工程', 'No registered projects')}</option>}
          {projects.map(p => <option key={p.path} value={p.path}>{p.name}</option>)}
        </select>
      </label>
      <button type="button" className="sa2-link" disabled={busy || !project} onClick={refresh}>{tr('刷新', 'Refresh')}</button>
      <span className="sa2-grow"/>
      <button type="button" className="dsw-btn-secondary sa2-btn-sm" disabled={busy || !project} onClick={create}>{tr('新建草案', 'New draft')}</button>
    </div>
    <BlueprintSchedules project={project} showBatch={showBatch} refresh={refresh}/>
    {!project ? <p className="sa2-muted">{tr('请先添加本地工程。', 'Add a local project first.')}</p>
      : !rows ? <p className="sa2-muted">{tr('正在读取…', 'Loading…')}</p>
        : !rows.length ? <div className="pix-blueprint-empty">
          <strong>{tr('这个工程还没有草案', 'No drafts for this project')}</strong>
          <p>{tr('新建草案，或在执行蓝图中复制一个批次。草案不会自动运行。', 'Create a draft or copy a batch in Blueprint. Drafts never run automatically.')}</p>
        </div> : <div className="pix-draft-rows">
          {rows.map(row => <article className="pix-draft-row" key={row.id}>
            <button className="pix-draft-title" type="button" disabled={busy} onClick={() => resume(row)}>
              <strong title={row.goal}>{summarizeGoal(row.goal) || tr('未命名草案', 'Untitled draft')}</strong>
              <small>{new Date(row.updatedAt * 1000).toLocaleString()} · {row.taskCount} {tr('个节点', 'nodes')}</small>
            </button>
            {row.sessionFile && returnTo && <button type="button" className="sa2-link" disabled={busy} onClick={() => returnTo(row.sessionFile)}>{tr('返回对话', 'Return to chat')}</button>}
            <button type="button" className="dsw-btn-secondary sa2-btn-sm" disabled={busy} onClick={() => resume(row)}>{tr('继续编辑', 'Edit')}</button>
            <button type="button" className="sa2-link" disabled={busy} onClick={() => remove(row)}>{tr('删除', 'Delete')}</button>
          </article>)}
        </div>}
  </section>
}
