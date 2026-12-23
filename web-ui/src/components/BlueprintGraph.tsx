import { useId, useMemo } from 'react'
import { GitBranch } from 'lucide-react'
import { tr } from '../i18n'
import { WorkerTotals } from './WorkerEvidence'
import type { WorkerRow } from './workerBoardData'
import { BoardStatus } from './WorkerBoardCards'
import { layoutBlueprint, nodeHeight, nodeWidth, type BlueprintNode } from './blueprintLayout'

type Node = BlueprintNode & { status: string } & Partial<WorkerRow>

export function BlueprintGraph({ nodes, select, selected, draft }: {
  nodes: Node[]; select: (id: string) => void; selected?: string; draft?: boolean;
}) {
  const marker = useId()
  const graph = useMemo(() => layoutBlueprint(nodes), [nodes])
  return <div className="pix-blueprint-viewport" tabIndex={0} aria-label={tr('任务依赖图，可滚动', 'Scrollable task dependency graph')}>
    <div className="pix-blueprint-graph" style={{ width: graph.width, height: graph.height }}>
      <svg width={graph.width} height={graph.height} aria-hidden="true">
        <defs><marker id={marker} viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto">
          <path className="pix-blueprint-arrow" d="M0 0 L8 4 L0 8 Z"/>
        </marker></defs>
        {graph.edges.map(edge => <path className="pix-blueprint-edge" key={edge.id} d={edge.path} markerEnd={`url(#${marker})`}/>)}
      </svg>
      {graph.stages.filter(s => s.stage > 1).map(s => <span aria-hidden="true" className="pix-blueprint-barrier" key={s.stage} style={{left: s.x - 34}}/>)}
      {graph.stages.map(({ stage, x }) => <strong key={stage} className="pix-blueprint-stage" style={{ left: x }}>
        {tr('第 {n} 阶段', 'Stage {n}').replace('{n}', String(stage))}
        {stage > 1 && <small>{tr('前序阶段全部交付后', 'After all earlier stages')}</small>}
      </strong>)}
      {graph.nodes.map(({ worker, x, y }) => {
        const deps = graph.dependencies.get(worker.workerId)?.join(', ') || ''
        const isSelected = selected === worker.workerId
        const note = worker.waitReason || worker.error || worker.lastActivity
        return <button type="button" className={`pix-blueprint-node${worker.needsHuman ? ' needs-human' : ''}${isSelected ? ' is-selected' : ''}`}
          key={worker.workerId} onClick={() => select(worker.workerId)} aria-pressed={draft ? isSelected : undefined}
          style={{ left: x, top: y, width: nodeWidth, height: nodeHeight }}>
          <span className="pix-blueprint-node-head"><strong title={worker.name}>{worker.name}</strong>
            {draft ? <small>{tr('未执行', 'Not started')}</small> : <BoardStatus status={worker.status}/>}
          </span>
          <span className="pix-blueprint-task" title={worker.task}>{worker.task}</span>
          {!draft && note && <small title={note} className={worker.error ? 'pix-blueprint-note is-error' : 'pix-blueprint-note'}>{note}</small>}
          {worker.needsHuman && <small className="pix-blueprint-attention">{tr('需要你处理', 'Needs you')}</small>}
          {deps && <small className="pix-blueprint-deps" title={deps}><GitBranch size={12} aria-hidden="true"/>{tr('前置：', 'After: ')}{deps}</small>}
          {!draft && <span className="pix-blueprint-meta">
            <WorkerTotals row={worker}/>
            {!!worker.requiredChecks && <span>{tr('验收', 'Checks')} {worker.verifiedCount ?? 0}/{worker.requiredChecks}</span>}
          </span>}
        </button>
      })}
    </div>
  </div>
}
