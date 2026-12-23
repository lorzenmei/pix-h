import type { ProjectInfo } from '../api/client'
import type { BatchRow, WorkerRow } from './workerBoardData'

const normalizeRoot = (value: string) => {
  const windows = /^[A-Za-z]:[\\/]/.test(value) || value.startsWith('\\\\') || value.startsWith('//')
  const path = (windows ? value.replaceAll('\\', '/').toLowerCase() : value).replace(/\/+$/, '')
  return path || (value ? '/' : '')
}

export function blueprintBatches(batches: BatchRow[], project: ProjectInfo | undefined) {
  if (!project || project.kind !== 'project') return []
  const roots = new Set([project.path, ...(project.folders ?? [])].filter(Boolean).map(normalizeRoot))
  return batches.filter(batch => roots.has(normalizeRoot(batch.cwd)))
}

export const nodeWidth = 248
export const nodeHeight = 176
const pad = 24, column = 320, row = 196, top = 80

export type BlueprintNode = Pick<WorkerRow, 'workerId' | 'name' | 'task' | 'stage' | 'taskKey' | 'dependsOn'>

export function layoutBlueprint<T extends BlueprintNode>(workers: T[]) {
  const stages = new Map<number, T[]>()
  for (const worker of workers) {
    if (!stages.has(worker.stage)) stages.set(worker.stage, [])
    stages.get(worker.stage)!.push(worker)
  }
  const columns = [...stages.entries()].sort(([a], [b]) => a - b)
  const nodes = columns.flatMap(([, group], i) => group.map((worker, j) => ({
    worker, x: pad + i * column, y: top + j * row, column: i,
  })))
  const byKey = new Map<string, (typeof nodes)[number]>()
  for (const node of nodes) byKey.set(node.worker.taskKey || node.worker.workerId, node)
  const dependencies = new Map<string, string[]>()
  const edges = nodes.flatMap(target => {
    const keys = [...new Set(target.worker.dependsOn)]
    dependencies.set(target.worker.workerId, keys.map(key => byKey.get(key)?.worker.name || key))
    return keys.flatMap(key => {
      const source = byKey.get(key)
      if (!source || source === target) return []
      const start = source.x + nodeWidth, a = source.y + nodeHeight / 2, b = target.y + nodeHeight / 2
      const middle = start + 20
      const end = target.x
      const path = target.column === source.column + 1
        ? `M ${start} ${a} H ${middle} V ${b} H ${end}`
        : target.column === source.column
          ? `M ${start} ${a} H ${middle} V ${b} H ${start}`
          : `M ${start} ${a} H ${middle} V 55 H ${end - 14} V ${b} H ${end}`
      return [{ id: JSON.stringify([source.worker.workerId, target.worker.workerId]), path }]
    })
  })
  return {
    nodes, edges, dependencies,
    stages: columns.map(([stage], i) => ({ stage, x: pad + i * column })),
    width: Math.max(1, columns.length) * column + pad,
    height: top + Math.max(1, ...columns.map(([, group]) => group.length)) * row,
  }
}
