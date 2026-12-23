import { useRef, useState } from 'react'
import { apiPost, type ProjectInfo } from '../api/client'
import { tr } from '../i18n'
import { type Draft, type DraftSummary, draftApi, errorText, useDraftLibrary } from './blueprintDrafts'

export function useTaskDrafts(enabled: boolean, workspace: ProjectInfo | undefined, sessionFile: string,
  report: (message: string) => void) {
  const project = workspace?.path ?? ''
  const [revision, refresh] = useState(0)
  const [editor, edit] = useState<{ project: ProjectInfo; draft: Draft }>()
  const [busy, setBusy] = useState(false)
  const inFlight = useRef(false)
  const library = useDraftLibrary(enabled ? project : '', revision)
  const reload = () => refresh(n => n + 1)

  function create(goal = '', maxParallel?: number, source?: Pick<Draft, 'workspace' | 'tasks' | 'conflicts'>) {
    if (!workspace || !enabled || inFlight.current) return
    edit({ project: workspace, draft: { id: crypto.randomUUID(), revision: 0, sessionFile,
      workspace: source?.workspace || workspace.main_folder || project, tasks: source?.tasks || [], goal, maxParallel,
      conflicts: source?.conflicts } })
  }

  async function run(action: () => Promise<void>) {
    if (!enabled || !workspace || inFlight.current) return
    inFlight.current = true; setBusy(true); report('')
    try { await action() }
    catch (error) { report(errorText(error)); reload() }
    finally { inFlight.current = false; setBusy(false) }
  }

  const resume = (row: DraftSummary) => run(async () => {
    const { draft } = await apiPost<{ draft: Draft }>(draftApi + 'get', { project, id: row.id })
    edit({ project: workspace!, draft })
  })
  const remove = (row: DraftSummary) => run(async () => {
    if (!window.confirm(tr('删除这份草案？不会影响已执行的任务。', 'Delete this draft? Existing batches are unaffected.'))) return
    await apiPost(draftApi + 'delete', { project, id: row.id, revision: row.revision })
    reload()
  })
  const copy = (batchId: string) => run(async () => {
    const source = await apiPost<Pick<Draft, 'goal' | 'workspace' | 'tasks' | 'maxParallel'>>('/api/blueprint/history', { project, batchId })
    edit({ project: workspace!, draft: { id: crypto.randomUUID(), revision: 0, sessionFile,
      workspace: source.workspace, tasks: source.tasks, goal: source.goal, maxParallel: source.maxParallel } })
  })

  const extract = (batchId: string, done: () => void) => run(async () => {
    if (!window.confirm(tr('将已验收的目标与节点保存为本工程模板？不包含会话与执行记录。',
      'Save the verified goal and tasks as a project template without chat or execution records?'))) return
    await apiPost('/api/blueprint/templates/extract', { project, batchId })
    done()
  })

  return { editor, busy, library, reload, create, remove, resume, copy, extract, close: () => { edit(undefined); reload() } }
}
