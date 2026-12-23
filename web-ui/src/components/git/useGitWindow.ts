import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { apiGet, apiPost, type BootstrapData } from '../../api/client'
import { initLanguage, tr, useLanguage } from '../../i18n'

export interface GitChange {
  path: string
  orig: string
  index: string
  worktree: string
  untracked: boolean
  staged: boolean
}

export interface GitCommit {
  hash: string
  short: string
  author: string
  date: string
  subject: string
  refs: string
}

export interface GitStatus {
  ok: boolean
  root: string
  branch: string
  head: string
  branches: string[]
  local_branches: string[]
  remotes: string[]
  remote_urls: Record<string, string>
  upstream: string
  ahead: number
  behind: number
  diverged: boolean
  pending_commits: GitCommit[]
  changes: GitChange[]
  clean: boolean
}

interface PushResult {
  ok: boolean
  remote: string
  branch: string
  set_upstream: boolean
  output: string
}

type AiState = 'idle' | 'connecting' | 'running' | 'done' | 'error'
interface AiLine { kind: 'text' | 'tool' | 'info' | 'error' | 'out'; text: string }
interface AiAsk { id: string; method: string; title: string; options?: { value?: string; label?: string }[] }

const q = (value: string) => encodeURIComponent(value)
export const changeCode = (c: GitChange) => (c.untracked ? 'U' : c.index !== ' ' ? c.index : c.worktree)
export const changeTone = (c: GitChange) => (c.untracked ? 'new' : c.index !== ' ' ? 'staged' : 'dirty')

export function shortDate(iso: string): string {
  const t = Date.parse(iso)
  if (!Number.isFinite(t)) return iso
  const d = new Date(t)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export function useGitWindow(project: string) {
  useLanguage()
  const [status, setStatus] = useState<GitStatus | null>(null)
  const [commits, setCommits] = useState<GitCommit[]>([])
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [active, setActive] = useState('')
  const [diff, setDiff] = useState('')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [info, setInfo] = useState('')
  const [tab, setTab] = useState<'history' | 'branches'>('history')
  const [branchQuery, setBranchQuery] = useState('')
  const [confirmBox, setConfirmBox] = useState<{ title: string; body: string; danger?: boolean; run: () => void } | null>(null)
  const [pushOpen, setPushOpen] = useState(false)
  const [pushRemote, setPushRemote] = useState('origin')
  const [pushBranch, setPushBranch] = useState('')
  const [pushSetUpstream, setPushSetUpstream] = useState(false)
  const [pushOutput, setPushOutput] = useState('')
  const [aiOpen, setAiOpen] = useState(false)
  const [aiState, setAiState] = useState<AiState>('idle')
  const [aiLog, setAiLog] = useState<AiLine[]>([])
  const [aiAsk, setAiAsk] = useState<AiAsk | null>(null)
  const [aiAnswer, setAiAnswer] = useState('')

  const activeRef = useRef('')
  const statusRef = useRef<GitStatus | null>(null)
  const statusRequest = useRef(0)
  const diffRequest = useRef(0)
  const stateRef = useRef<AiState>('idle')
  const modelRef = useRef<{ provider: string; id: string; thinking: string } | null>(null)
  const wsRef = useRef<WebSocket | null>(null)
  const aiLogRef = useRef<HTMLDivElement | null>(null)
  const bcRef = useRef<BroadcastChannel | null>(null)
  stateRef.current = aiState

  const notifyMain = useCallback(() => {
    try { bcRef.current?.postMessage({ project, at: Date.now() }) } catch { /* ignore */ }
  }, [project])

  useEffect(() => {
    void initLanguage().catch(() => {})
    bcRef.current = typeof BroadcastChannel !== 'undefined' ? new BroadcastChannel('pix-git') : null
    return () => { bcRef.current?.close(); bcRef.current = null }
  }, [])

  useEffect(() => {
    void apiGet<BootstrapData>('/api/bootstrap').then(boot => {
      document.documentElement.dataset.theme = boot.theme || 'dark'
      const model = boot.default_model
      modelRef.current = model
        ? { provider: model.provider, id: model.id, thinking: 'medium' }
        : null
    }).catch(() => {})
  }, [])

  const loadDiff = useCallback(async (rel: string) => {
    const request = ++diffRequest.current
    activeRef.current = rel
    setActive(rel)
    if (!rel) { setDiff(''); return }
    setDiff(tr('加载中…', 'Loading…'))
    try {
      const res = await apiGet<{ ok: boolean; diff: string; error?: string }>(
        `/api/git/diff?project=${q(project)}&path=${q(rel)}`)
      if (request === diffRequest.current) setDiff(res.diff || tr('（无文本差异）', '(no textual diff)'))
    } catch (err) {
      if (request === diffRequest.current) setDiff(String(err instanceof Error ? err.message : err))
    }
  }, [project])

  const applyStatus = useCallback((next: GitStatus, forceDiff = false) => {
    ++statusRequest.current // A slow poll must not overwrite a staging or commit response.
    const previous = statusRef.current
    const sameRepo = previous?.root === next.root && previous.branch === next.branch
    const old = new Map(sameRepo ? previous.changes.map(c => [c.path, c]) : [])
    statusRef.current = next
    setStatus(next)
    setSelected(prev => new Set(next.changes.filter(c => {
      const before = old.get(c.path)
      // Empty selection is intentional, not an invitation to select everything on refresh.
      if (!before) return !c.untracked
      return prev.has(c.path) && (!c.untracked || before.untracked)
    }).map(c => c.path)))
    const current = sameRepo && next.changes.find(c => c.path === activeRef.current)
    const fallback = next.changes.find(c => !c.untracked)
    const path = current ? current.path : fallback?.path || ''
    if (forceDiff || !sameRepo || path !== activeRef.current) void loadDiff(path)
  }, [loadDiff])

  const loadStatus = useCallback(async (forceDiff = false) => {
    const request = ++statusRequest.current
    try {
      const next = await apiGet<GitStatus>(`/api/git/status?project=${q(project)}`)
      if (request !== statusRequest.current) return
      applyStatus(next, forceDiff)
      if (forceDiff) setError('')
    } catch (err) {
      if (request === statusRequest.current) setError(String(err instanceof Error ? err.message : err))
    }
  }, [project, applyStatus])

  const loadLog = useCallback(async () => {
    try {
      const res = await apiGet<{ ok: boolean; commits: GitCommit[] }>(`/api/git/log?project=${q(project)}&limit=40`)
      setCommits(res.commits || [])
    } catch { /* a repo without commits has no log */ }
  }, [project])

  const refresh = useCallback(async () => {
    await Promise.all([loadStatus(true), loadLog()])
  }, [loadStatus, loadLog])

  useEffect(() => { void refresh() }, [refresh])
  useEffect(() => {
    const timer = window.setInterval(() => { void loadStatus() }, 6000)
    const onFocus = () => { void loadStatus() }
    window.addEventListener('focus', onFocus)
    return () => { window.clearInterval(timer); window.removeEventListener('focus', onFocus) }
  }, [loadStatus])

  useEffect(() => {
    const el = aiLogRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [aiLog, aiAsk])

  // ---- changes / commit ----
  const groups = useMemo(() => {
    const tracked: GitChange[] = [], untracked: GitChange[] = []
    for (const file of status?.changes || []) (file.untracked ? untracked : tracked).push(file)
    return { tracked, untracked }
  }, [status])
  const selectGroup = (files: GitChange[], checked: boolean) => {
    setSelected(prev => {
      const next = new Set(prev)
      for (const { path } of files) {
        if (checked) next.add(path); else next.delete(path)
      }
      return next
    })
  }
  const toggle = (path: string) => {
    setSelected(prev => {
      const next = new Set(prev)
      if (next.has(path)) next.delete(path); else next.add(path)
      return next
    })
    void loadDiff(path)
  }

  const selectedUntracked = groups.untracked.filter(file => selected.has(file.path)).map(file => file.path)
  const stageSelected = async (stage: boolean) => {
    const paths = [...selected]
    if (!paths.length) { setError(tr('请先勾选文件', 'Select files first')); return }
    setBusy(stage ? 'stage' : 'unstage'); setError('')
    try {
      const res = await apiPost<{ ok: boolean; status: GitStatus }>('/api/git/stage', { project, paths, stage, untracked: selectedUntracked })
      applyStatus(res.status, true); notifyMain()
    } catch (err) { setError(String(err instanceof Error ? err.message : err)) }
    finally { setBusy('') }
  }

  const commit = async (alsoPush: boolean) => {
    const text = message.trim()
    if (busy) return
    if (!text) { setError(tr('请填写提交说明', 'Enter a commit message')); return }
    if (!status?.changes.length) { setError(tr('工作区没有可提交的改动', 'No changes to commit')); return }
    if (!selected.size) { setError(tr('请勾选要提交的文件', 'Check the files to commit')); return }
    setBusy('commit'); setError(''); setInfo('')
    try {
      const res = await apiPost<{ ok: boolean; commit: { short: string; subject: string }; status: GitStatus }>(
        '/api/git/commit', { project, message: text, paths: [...selected], untracked: selectedUntracked })
      applyStatus(res.status, true); setMessage(''); notifyMain(); await loadLog()
      setInfo(`${tr('已提交', 'Committed')} ${res.commit.short} · ${res.commit.subject}`)
      if (alsoPush) { setPushRemote(defaultRemote(res.status)); setPushBranch(res.status.branch); setPushSetUpstream(!res.status.upstream); setPushOutput(''); setPushOpen(true) }
    } catch (err) { setError(String(err instanceof Error ? err.message : err)) }
    finally { setBusy('') }
  }

  function defaultRemote(st: GitStatus | null): string {
    const up = st?.upstream || ''
    const match = st?.remotes.find(r => up.startsWith(`${r}/`))
    if (match) return match
    return st?.remotes.includes('origin') ? 'origin' : (st?.remotes[0] || 'origin')
  }

  const openPush = () => {
    if (!status) return
    setPushRemote(defaultRemote(status))
    setPushBranch(status.branch)
    setPushSetUpstream(!status.upstream)
    setPushOutput('')
    setPushOpen(true)
  }

  const doPush = async () => {
    setBusy('push'); setError(''); setPushOutput(tr('正在推送…', 'Pushing…'))
    try {
      const res = await apiPost<{ ok: boolean; push: PushResult; status: GitStatus }>('/api/git/push', {
        project, remote: pushRemote, branch: pushBranch, setUpstream: pushSetUpstream,
      })
      applyStatus(res.status); notifyMain(); await loadLog()
      setPushOutput(res.push.output || (res.ok ? tr('推送成功', 'Push succeeded') : tr('推送失败', 'Push failed')))
      if (res.ok) { setInfo(`${tr('已推送', 'Pushed')} ${res.push.remote}/${res.push.branch}`); setPushOpen(false) }
    } catch (err) { setPushOutput(String(err instanceof Error ? err.message : err)) }
    finally { setBusy('') }
  }

  const undoLast = () => {
    setConfirmBox({
      title: tr('撤销最近一次本地提交？', 'Undo the last local commit?'),
      body: tr('将执行 git reset --soft HEAD~1，改动会完整保留为已暂存。已经推送到远程的提交不允许撤销（请用「回滚」生成反向提交）。',
        'Runs git reset --soft HEAD~1 and keeps every change staged. Commits already pushed cannot be undone; use Revert instead.'),
      run: async () => {
        setConfirmBox(null); setBusy('undo'); setError('')
        try {
          const res = await apiPost<{ ok: boolean; undo: { short: string } }>('/api/git/undo-commit', { project })
          await refresh(); notifyMain()
          setInfo(`${tr('已撤销提交', 'Commit undone')} ${res.undo?.short || ''}`)
        } catch (err) { setError(String(err instanceof Error ? err.message : err)) }
        finally { setBusy('') }
      },
    })
  }

  const revert = (commit: GitCommit) => {
    setConfirmBox({
      title: tr('回滚这个提交？', 'Revert this commit?'),
      body: `${commit.short} · ${commit.subject}\n\n${tr('将执行 git revert --no-edit，生成一个新的反向提交，不改写已发布的历史。', 'Runs git revert --no-edit, creating a reverse commit without rewriting published history.')}`,
      run: async () => {
        setConfirmBox(null); setBusy('revert'); setError('')
        try {
          const res = await apiPost<{ ok: boolean; revert: { short: string } }>('/api/git/revert', { project, rev: commit.hash })
          await refresh(); notifyMain()
          setInfo(`${tr('已回滚', 'Reverted')} ${commit.short} → ${res.revert?.short || ''}`)
        } catch (err) { setError(String(err instanceof Error ? err.message : err)) }
        finally { setBusy('') }
      },
    })
  }

  const switchBranch = async (branch: string, dirtyAction: 'cancel' | 'stash' = 'cancel') => {
    if (!status || branch === status.branch) return
    setBusy('switch'); setError('')
    try {
      await apiPost('/api/workspace/git', { project, action: 'switch', branch, dirty_action: dirtyAction })
      await refresh(); notifyMain()
      setInfo(`${tr('已切换到分支', 'Switched to')} ${branch}`)
    } catch (err) {
      const text = String(err instanceof Error ? err.message : err)
      if (dirtyAction === 'cancel' && /uncommitted|未提交/i.test(text)) {
        setConfirmBox({
          title: tr(`切换到 ${branch}？`, `Switch to ${branch}?`),
          body: tr('工作区有未提交改动。是否先 git stash 暂存这些改动再切换？改动不会丢失，可以从分支菜单恢复。',
            'The working tree has uncommitted changes. Stash them before switching? Nothing is lost.'),
          run: () => { setConfirmBox(null); void switchBranch(branch, 'stash') },
        })
      } else setError(text)
    } finally { setBusy('') }
  }

  // ---- AI push subagent ----
  const appendAi = (line: AiLine) => setAiLog(prev => [...prev, line])
  const appendAiText = (text: string) => setAiLog(prev => {
    if (!text) return prev
    const last = prev[prev.length - 1]
    if (last && last.kind === 'text') return [...prev.slice(0, -1), { kind: 'text', text: last.text + text }]
    return [...prev, { kind: 'text', text }]
  })

  const startAi = () => {
    if (!selected.size) { openPush(); return }
    let suggestion = ''
    let stopped = false
    setAiOpen(true); setAiLog([]); setAiAsk(null); setAiState('connecting'); setError('')
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:'
    const ws = new WebSocket(`${proto}//${location.host}/ws/git`)
    wsRef.current = ws
    ws.onopen = () => ws.send(JSON.stringify({
      type: 'start', project, paths: [...selected], untracked: selectedUntracked,
      provider: modelRef.current?.provider || '',
      modelId: modelRef.current?.id || '',
      thinking: modelRef.current?.thinking || '',
    }))
    ws.onmessage = ev => {
      if (wsRef.current !== ws) return
      let pkt: any
      try { pkt = JSON.parse(ev.data) } catch { return }
      if (!pkt || typeof pkt !== 'object') return
      if (pkt.type === 'connected') {
        if (pkt.ok) { setAiState('running'); appendAi({ kind: 'info', text: `子代理已启动 · ${pkt.root || ''} (${pkt.branch || ''})` }) }
        else { setAiState('error'); appendAi({ kind: 'error', text: pkt.error || '启动失败' }) }
        return
      }
      if (pkt.type === 'error') { setAiState('error'); appendAi({ kind: 'error', text: String(pkt.error || '') }); return }
      if (pkt.type === 'rpc_offline') { setAiState('error'); appendAi({ kind: 'error', text: String(pkt.text || '') }); return }
      if (pkt.type !== 'pi_event') return
      const rec = pkt.event || {}
      const et = rec.type
      if (et === 'agent_start') { setAiState('running'); appendAi({ kind: 'info', text: tr('正在拟写提交说明…', 'Drafting a commit message…') }) }
      else if (et === 'message_update' && rec.assistantMessageEvent?.type === 'text_delta') {
        const delta = String(rec.assistantMessageEvent.delta || '')
        suggestion += delta
        appendAiText(delta)
      } else if (et === 'tool_execution_start') {
        appendAi({ kind: 'tool', text: `▸ ${rec.toolName || 'tool'} ${typeof rec.args?.command === 'string' ? rec.args.command : ''}`.trim() })
      } else if (et === 'tool_execution_end') {
        const out = typeof rec.result?.content === 'string' ? rec.result.content : ''
        if (rec.isError) appendAi({ kind: 'error', text: `✗ ${rec.toolName || 'tool'} 失败` })
        else if (out.trim()) appendAi({ kind: 'out', text: out.trim().slice(0, 2000) })
      } else if (et === 'message_end' && rec.message?.role === 'assistant') {
        if (rec.message.errorMessage || ['error', 'aborted'].includes(rec.message.stopReason)) {
          stopped = true
          appendAi({ kind: 'error', text: String(rec.message.errorMessage || tr('已中止', 'Stopped')) })
        } else if (Array.isArray(rec.message.content)) {
          suggestion = rec.message.content.filter((part: any) => part.type === 'text').map((part: any) => part.text).join('') || suggestion
        }
      } else if (et === 'agent_settled') {
        if (stopped || !suggestion.trim() || (rec.outcome && rec.outcome !== 'success')) { setAiState('error'); return }
        setMessage(suggestion.trim().slice(0, 8000))
        setAiState('done')
        setAiOpen(false)
        wsRef.current = null
        ws.close()
        setInfo(tr('已生成提交说明。请核对勾选项，再点击「提交并推送」。', 'Review the selection and message, then click Commit & Push.'))
      } else if (et === 'extension_ui_request' && ['select', 'confirm', 'input', 'editor'].includes(rec.method)) {
        setAiAsk({
          id: String(rec.id || ''), method: rec.method, title: String(rec.title || rec.message || '需要确认'),
          options: Array.isArray(rec.options)
            ? rec.options.map((o: any) => (typeof o === 'string' ? { value: o, label: o } : o))
            : undefined,
        })
      } else if (et === 'response' && !rec.success && rec.command === 'prompt') {
        appendAi({ kind: 'error', text: String(rec.error || 'prompt failed') })
      }
    }
    ws.onerror = () => { if (wsRef.current !== ws) return; setAiState('error'); appendAi({ kind: 'error', text: 'WebSocket 连接失败' }) }
    ws.onclose = () => {
      if (wsRef.current !== ws) return
      if (stateRef.current === 'running' || stateRef.current === 'connecting') setAiState('error')
      wsRef.current = null
    }
  }

  const stopAi = () => {
    try { wsRef.current?.send(JSON.stringify({ type: 'abort' })) } catch { /* ignore */ }
    wsRef.current?.close()
    wsRef.current = null
    setAiState('idle')
  }
  const closeAi = () => {
    stopAi()
    try { wsRef.current?.close() } catch { /* ignore */ }
    wsRef.current = null
    setAiOpen(false)
    void refresh()
  }
  const answerAi = (payload: Record<string, unknown>) => {
    if (!aiAsk) return
    try { wsRef.current?.send(JSON.stringify({ type: 'answer', id: aiAsk.id, ...payload })) } catch { /* ignore */ }
    setAiAsk(null); setAiAnswer('')
  }

  const visibleBranches = useMemo(() => {
    const all = status?.branches || []
    const query = branchQuery.trim().toLowerCase()
    if (!query) return all
    return all.filter(b => b.toLowerCase().includes(query))
  }, [status?.branches, branchQuery])

  const repoName = status?.root ? status.root.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || status.root : project

  return { status, commits, selected, active, diff, message, busy, error, info, tab, confirmBox, pushOpen,
    pushRemote, pushBranch, pushSetUpstream, pushOutput, aiOpen, aiState, aiLog, aiAsk, aiAnswer, aiLogRef,
    visibleBranches, branchQuery, repoName,
    setMessage, setError, setInfo, setTab, setConfirmBox, setPushOpen, setPushRemote, setPushBranch,
    setPushSetUpstream, setBranchQuery, setAiAnswer, setAiOpen,
    refresh, groups, selectGroup, toggle, stageSelected, commit, openPush, doPush, undoLast, revert, switchBranch,
    startAi, stopAi, closeAi, answerAi, loadDiff, defaultRemote,
  }
}
