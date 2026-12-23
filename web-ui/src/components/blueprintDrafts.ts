import { useCallback, useEffect, useRef, useState } from 'react'
import { apiPost } from '../api/client'
import { tr } from '../i18n'
import type { DraftTask } from './BlueprintTaskFields'

export interface Draft {
  id: string
  revision: number
  maxParallel?: number
  conflicts?: import('./BlueprintLimits').WriteConflict[]
  workspace: string
  sessionFile: string
  goal: string
  tasks: DraftTask[]
}
export type DraftSummary = Omit<Draft, 'tasks'> & { updatedAt: number; taskCount: number }
interface Library { drafts: DraftSummary[]; links: Record<string, string> }
export const draftApi = '/api/blueprint/drafts/'
export const errorText = (e: unknown) => e instanceof Error ? e.message : String(e)

export function useDraftLibrary(project: string, revision: number) {
  const [state, setState] = useState<{ project: string; data?: Library; error?: string }>()
  useEffect(() => {
    if (!project) return
    let live = true
    apiPost<Library>(draftApi + 'list', { project }).then(data => {
      if (live) setState({ project, data })
    }, e => { if (live) setState({ project, error: errorText(e) }) })
    return () => { live = false }
  }, [project, revision])
  return state?.project === project ? state : undefined
}

// One editor owns one writer. A close/launch waits for the last edit, including any
// update made while the previous request was still in flight. Never overwrite a newer revision.
export function useDraftWriter(project: string, initial: Draft, goal: string, workspace: string, tasks: DraftTask[], maxParallel?: number) {
  const writer = useRef({
    revision: initial.revision, id: initial.id, saved: initial.revision
      ? JSON.stringify([initial.goal, initial.workspace, initial.tasks, initial.maxParallel]) : '',
    queue: Promise.resolve(), sequence: 0,
  })
  const [status, setStatus] = useState(initial.revision ? 'saved' : 'empty')
  const [failure, setFailure] = useState('')
  const flush = useCallback((copy = false) => {
    const w = writer.current
    const snapshot = JSON.stringify([goal, workspace, tasks, maxParallel])
    const sequence = ++w.sequence
    const save = async () => {
      if (copy) { w.id = crypto.randomUUID(); w.revision = 0; w.saved = '' }
      if (!w.revision && !goal.trim() && !tasks.length) {
        if (sequence === w.sequence) { setStatus('empty'); setFailure('') }
        return
      }
      if (w.saved !== snapshot) {
        const result = await apiPost<{ revision: number }>(draftApi + 'save', {
          project, id: w.id, revision: w.revision, sessionFile: initial.sessionFile, goal, workspace, tasks, maxParallel,
        })
        if (result.revision !== w.revision + 1) throw new Error(tr('未收到保存确认', 'Missing save confirmation'))
        w.revision = result.revision
        w.saved = snapshot
      }
      if (sequence === w.sequence) { setStatus('saved'); setFailure('') }
      return { id: w.id, revision: w.revision }
    }
    const result = w.queue.then(save)
    w.queue = result.then(() => {}, e => {
      if (sequence === w.sequence) { setStatus('failed'); setFailure(errorText(e)) }
    })
    return result
  }, [goal, initial.sessionFile, project, tasks, workspace, maxParallel])

  useEffect(() => {
    const w = writer.current
    if (!w.revision && !goal.trim() && !tasks.length && !w.sequence) { setStatus('empty'); return }
    if (w.saved === JSON.stringify([goal, workspace, tasks, maxParallel]) && !w.sequence) return
    setStatus('saving')
    const timer = window.setTimeout(() => { void flush() }, 400)
    return () => window.clearTimeout(timer)
  }, [flush, goal, tasks, workspace, maxParallel])

  useEffect(() => {
    const protect = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = true }
    if (status === 'saving' || status === 'failed') window.addEventListener('beforeunload', protect)
    return () => window.removeEventListener('beforeunload', protect)
  }, [status])
  const label = status === 'saved' ? tr('已保存到本机', 'Saved locally') : status === 'saving'
    ? tr('正在保存…', 'Saving…') : status === 'failed' ? tr('未保存', 'Not saved') : tr('编辑后自动保存', 'Autosaves when edited')
  return { flush, label, failure }
}
