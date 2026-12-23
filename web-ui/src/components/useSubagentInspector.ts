import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { apiGet, apiPost } from '../api/client'
import { tr } from '../i18n'

export interface SubagentSummary {
  id: string; name: string; role: string; model: string; status: string
  turns: number; depth: number; maxTurns: number; toolCallsCount: number; updatedAt: number; elapsedMs: number
  hidden?: boolean
  retry?: { attempt: number; maxRetries: number; nextAt: number }
}
export interface SubagentDetail extends SubagentSummary {
  task: string; output: string; error: string
  outputTruncated?: boolean; storageTruncated?: boolean; callbackTruncated?: boolean
  transcript: { role: string; toolName: string; text: string; pending: boolean }[]
}
type SavedResult = Pick<SubagentDetail, 'id' | 'updatedAt' | 'output' | 'outputTruncated' | 'storageTruncated'>
// The server caps MCP text at 256 Ki code points, each up to two UTF-16 units.
const maxOutputUnits = 2 * 256 * 1024
interface Payload {
  agents: SubagentSummary[]; archived?: SubagentSummary[]; archivedCount?: number; limited: boolean; agent?: SubagentDetail
}

const endpoint = '/api/settings/advanced/subagents'
export const activeSubagent = (status: string) => ['running', 'starting', 'queued', 'pending'].includes(status)

// Only explicit actions fetch the larger result. Recheck the session-scoped,
// filtered response on copy too: privacy settings can change while open.
export function useSubagentResult(sessionFile: string, detail: SubagentDetail) {
  const [expanded, setExpanded] = useState('')
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState('')
  const generation = useRef(0)
  useLayoutEffect(() => {
    setExpanded(''); setBusy(false); setStatus('')
    return () => { ++generation.current }
  }, [sessionFile, detail.id, detail.updatedAt, detail.output])

  const request = async (copy: boolean) => {
    if (!sessionFile || busy) return
    if (!copy && expanded) { setExpanded(''); setStatus(''); return }
    const key = ++generation.current
    setBusy(true); setStatus('')
    try {
      const query = new URLSearchParams({ sessionFile, agentId: detail.id, full: '1' })
      const { agent } = await apiGet<{ agent: SavedResult }>(`${endpoint}?${query}`)
      if (key !== generation.current) return
      if (agent?.id !== detail.id || agent.updatedAt !== detail.updatedAt || agent.outputTruncated !== false ||
          Boolean(agent.storageTruncated) !== Boolean(detail.storageTruncated) || typeof agent.output !== 'string' ||
          !agent.output || agent.output.length > maxOutputUnits) throw new Error('Invalid or changed result')
      if (!copy || expanded) setExpanded(agent.output)
      if (copy) {
        if (window.pixDesktop?.writeClipboardText) {
          if (!await window.pixDesktop.writeClipboardText(agent.output)) throw new Error('Clipboard unavailable')
        } else await navigator.clipboard.writeText(agent.output)
        if (key === generation.current) setStatus(tr('已复制', 'Copied'))
      }
    } catch {
      if (key === generation.current) setStatus(copy ? tr('复制失败，请刷新后重试。', 'Copy failed. Refresh and retry.')
        : tr('无法读取结果，请刷新后重试。', 'Could not load the result. Refresh and retry.'))
    } finally {
      if (key === generation.current) setBusy(false)
    }
  }
  return { expanded, busy, status, request }
}

export function useSubagentInspector(sessionFile: string, candidateIds: readonly string[]) {
  const [list, setList] = useState<Payload>({ agents: [], limited: false })
  const [showArchived, setShowArchived] = useState(false)
  const [selectedId, setSelectedId] = useState('')
  const [record, setDetail] = useState<SubagentDetail>()
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const listRequest = useRef(0)
  const detailRequest = useRef(0)
  const manuallySelected = useRef(false)
  const candidateKey = candidateIds.join(',')
  const detail = record?.id === selectedId ? record : undefined

  const loadList = useCallback(async () => {
    if (!sessionFile) return
    const request = ++listRequest.current
    try {
      const data = await apiGet<Payload>(`${endpoint}?${new URLSearchParams({ sessionFile, archived: showArchived ? '1' : '0' })}`)
      if (request !== listRequest.current) return
      setList(data)
      setSelectedId(prev => prev || data.agents.find(agent => candidateIds.includes(agent.name))?.id
        || data.agents[0]?.id || (showArchived ? data.archived?.[0]?.id : '') || '')
    } catch {
      if (request === listRequest.current) setError(tr('无法读取子智能体列表。', 'Could not load subagent snapshots.'))
    }
  }, [sessionFile, candidateKey, showArchived])

  const loadDetail = useCallback(async (aid: string) => {
    if (!sessionFile || !aid) return
    const request = ++detailRequest.current
    setLoading(true)
    try {
      const data = await apiGet<Payload>(`${endpoint}?${new URLSearchParams({ sessionFile, agentId: aid })}`)
      if (request === detailRequest.current) setDetail(data.agent)
    } catch {
      if (request === detailRequest.current) setError(tr('无法读取子智能体详情。', 'Could not load subagent detail.'))
    } finally {
      if (request === detailRequest.current) setLoading(false)
    }
  }, [sessionFile])

  useEffect(() => { void loadList() }, [loadList])
  useEffect(() => { void loadDetail(selectedId) }, [selectedId, loadDetail])
  useEffect(() => {
    if (!sessionFile) return
    let cancelled = false
    manuallySelected.current = false
    // History jumps do not depend on the newest-N scan or the archive toggle.
    const ids = [...new Set(candidateIds.filter(id => /^(?:sub_[\w-]{1,128}|sa-[0-9a-f]{6,12})$/.test(id)))].slice(0, 8)
    void (async () => {
      for (const agentId of ids) {
        if (cancelled || manuallySelected.current) return
        const found = await apiGet<Payload>(`${endpoint}?${new URLSearchParams({ sessionFile, agentId })}`).catch(() => null)
        if (found?.agent && !cancelled && !manuallySelected.current) { setSelectedId(found.agent.id); return }
      }
    })()
    return () => { cancelled = true }
  }, [sessionFile, candidateKey])

  const hasRunning = list.agents.some(a => activeSubagent(a.status)) || Boolean(detail && activeSubagent(detail.status))
  useEffect(() => {
    if (!sessionFile) return
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'hidden') return
      void loadList()
      if (hasRunning) void loadDetail(selectedId)
    }, hasRunning ? 1000 : 8000)
    return () => window.clearInterval(timer)
  }, [sessionFile, hasRunning, selectedId, loadList, loadDetail])

  const archiveAction = async (hidden: boolean) => {
    if (!detail || saving) return
    setSaving(true)
    setError('')
    try {
      await apiPost(endpoint, { sessionFile, agentId: detail.id, hidden })
      if (hidden && !showArchived) setSelectedId(id => id === detail.id ? list.agents.find(agent => agent.id !== id)?.id || '' : id)
      await Promise.all([loadList(), loadDetail(detail.id)])
    } catch {
      setError(tr('无法修改子智能体的显示状态。', 'Could not change subagent visibility.'))
    } finally {
      setSaving(false)
    }
  }

  return { list, detail, loading, saving, error, selectedId, showArchived, archiveAction,
    select: (id: string) => { manuallySelected.current = true; ++detailRequest.current; setError(''); setSelectedId(id) },
    toggleArchived: () => setShowArchived(value => !value),
    refresh: () => { setError(''); void loadList(); void loadDetail(selectedId) } }
}
