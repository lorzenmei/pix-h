import { useMemo } from 'react'
import { RefreshCw, Workflow } from 'lucide-react'
import type { ProjectInfo } from '../api/client'
import { tr } from '../i18n'
import { BatchTotals } from './WorkerEvidence'
import { BoardStatus } from './WorkerBoardCards'
import { blueprintBatches } from './blueprintLayout'
import { BlueprintGraph } from './BlueprintGraph'
import { summarizeGoal, workerStatus, type BatchRow, type WorkerRow } from './workerBoardData'
import '../styles/blueprint.css'

const noWorkers: WorkerRow[] = []

export function BlueprintCanvas({ projects, project, batches, workersByBatch, loaded, refresh, onProject, onWorker, onReport, selected, onSelect,
  onCopy, extract, links, returnTo, busy }: {
  extract: (id: string) => void;
  projects: ProjectInfo[]; project: string; batches: BatchRow[]; workersByBatch: Map<string, WorkerRow[]>;
  loaded: boolean; refresh: () => void; onProject: (project: string) => void;
  onWorker: (id: string) => void; onReport: (id: string) => void; selected?: string;
  onSelect: (id: string) => void; onCopy: (id: string) => void; busy: boolean;
  links?: Record<string, string>; returnTo?: (file: string) => void;
}) {
  const visible = blueprintBatches(batches, projects.find(item => item.path === project))
  const batch = visible.find(item => item.batchId === selected) ?? visible[0]
  const linked = batch && links?.[batch.batchId]
  const workers = batch ? workersByBatch.get(batch.batchId) ?? noWorkers : noWorkers
  const nodes = useMemo(() => workers.map(worker => ({ ...worker, status: workerStatus(worker) })), [workers])

  return <section className="pix-blueprint" aria-label={tr('多智能体任务画布', 'Multi-agent task canvas')}>
    <div className="pix-blueprint-controls">
      <label>{tr('工程', 'Project')}
        <select className="dsw-input" value={project} disabled={busy} onChange={e => { onProject(e.target.value) }}>
          {!projects.length && <option value="">{tr('未登记工程', 'No registered projects')}</option>}
          {projects.map(item => <option key={item.path} value={item.path}>{item.name}</option>)}
        </select>
      </label>
      <label>{tr('任务批次', 'Task batch')}
        <select className="dsw-input" disabled={busy || !batch} value={batch?.batchId ?? ''} onChange={e => onSelect(e.target.value)}>
          {!batch && <option value="">{tr('暂无批次', 'No batches yet')}</option>}
          {visible.map(item => <option key={item.batchId} value={item.batchId}>
            {summarizeGoal(item.userGoal) || item.batchId} · {item.createdAt ? new Date(item.createdAt * 1000).toLocaleString() : '—'}
          </option>)}
        </select>
      </label>
      <button type="button" className="dsw-icon-btn" aria-label={tr('刷新', 'Refresh')} onClick={refresh}><RefreshCw size={14}/></button>
    </div>
    {batch && <div className="pix-blueprint-caption">
      <BoardStatus status={batch.status}/>
      <strong title={batch.userGoal}>{summarizeGoal(batch.userGoal) || batch.batchId}</strong>
      <BatchTotals batch={batch}/>
      {linked && returnTo && <button type="button" className="sa2-link" onClick={() => returnTo(linked)}>{tr('返回对话', 'Return to chat')}</button>}
      <button type="button" className="dsw-btn-secondary sa2-btn-sm" disabled={busy || !workers.length} onClick={() => onCopy(batch.batchId)}>{tr('复制为草案', 'Copy as draft')}</button>
      {batch.status === 'completed' && !batch.counts.needsHuman && !!workers.length &&
        <button type="button" className="dsw-btn-secondary sa2-btn-sm" disabled={busy} onClick={() => extract(batch.batchId)}>{tr('提取为模板', 'Save as template')}</button>}
      {batch.hasReport && <button type="button" className="dsw-btn-secondary sa2-btn-sm" onClick={() => onReport(batch.batchId)}>{tr('批次汇报', 'Batch report')}</button>}
    </div>}
    {nodes.length ? <BlueprintGraph key={batch?.batchId} nodes={nodes} select={onWorker}/> : loaded && <div className="pix-blueprint-empty">
      <Workflow size={28} aria-hidden="true"/>
      <strong>{batch ? tr('此批次暂无可显示节点', 'No visible nodes in this batch') : tr('此工程暂无任务批次', 'No task batches in this project')}</strong>
      <p>{batch ? tr('计划生成或节点登记后会自动显示；已清理的节点不会重新创建。', 'Registered nodes appear automatically. Cleared nodes are not recreated.')
        : tr('新建任务或选择其他工程。查看蓝图不会启动任务。', 'Create a task or select an existing SuperAgent batch. Opening Blueprint does not start tasks.')}</p>
    </div>}
    {nodes.length > 0 && <p className="pix-blueprint-legend">{tr('箭头为显式依赖，虚线为阶段屏障。点击节点查看等待原因、验收证据或单独重试。', 'Arrows show explicit dependencies. Later stages also wait for all earlier stages. Click a node for details.')}</p>}
  </section>
}
