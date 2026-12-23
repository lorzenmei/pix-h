import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Activity, Bot, FolderOpen, History, Play, Plug, Plus, RefreshCw, Settings,
  Square, Star, Terminal, Trash2, Upload,
} from 'lucide-react'
import { apiDelete, apiGet, apiPost, type ProjectInfo } from '../api/client'
import { tr } from '../i18n'
import './RemoteSshPanel.css'
import { SshConfigTab, SshFilesTab, SshHistoryTab, SshOverviewTab } from './RemoteSshOverview'
import {
  buildAiDevPrompt,
  buildAiTerminalPrompt,
  type SshHost,
  type SshHostsResponse,
  type SshSnapshot,
} from './remoteSshTypes'

interface TermLine {
  id: number
  kind: 'cmd' | 'out' | 'err' | 'meta'
  text: string
}

const QUICK_CMDS = [
  'git status',
  'ls -la',
  'nvidia-smi',
  'df -h',
  'free -h',
  'ps aux --sort=-%cpu | head -n 12',
  'tmux ls',
  'docker ps',
]

export interface RemoteSshPanelProps {
  activeProject: string
  projects: ProjectInfo[]
  initialSpec?: string
  onSendToAi: (prompt: string) => void
  onToast?: (message: string) => void
  onChanged?: () => void
}

export function RemoteSshPanel({
  activeProject,
  projects,
  initialSpec = '',
  onSendToAi,
  onToast,
  onChanged,
}: RemoteSshPanelProps) {
  const [data, setData] = useState<SshHostsResponse | null>(null)
  const [selectedId, setSelectedId] = useState('')
  const [tab, setTab] = useState<'terminal' | 'overview' | 'files' | 'history' | 'config'>('terminal')
  const [quickSpec, setQuickSpec] = useState(initialSpec)
  const [quickCred, setQuickCred] = useState('')
  const [busy, setBusy] = useState(false)
  const [inspecting, setInspecting] = useState(false)
  const [syncing, setSyncing] = useState(false)
  const [error, setError] = useState('')

  // Terminal state
  const [cwd, setCwd] = useState('~')
  const [cmdInput, setCmdInput] = useState('')
  const [cmdHistory, setCmdHistory] = useState<string[]>([])
  const [histIdx, setHistIdx] = useState(-1)
  const [running, setRunning] = useState(false)
  const [lines, setLines] = useState<TermLine[]>([])
  const [blockedCmd, setBlockedCmd] = useState<{ command: string; reason: string } | null>(null)
  const [lastCmd, setLastCmd] = useState('')
  const [lastOutput, setLastOutput] = useState('')
  const lineSeq = useRef(1)
  const wsRef = useRef<WebSocket | null>(null)
  const termEndRef = useRef<HTMLDivElement | null>(null)

  const pushLine = useCallback((kind: TermLine['kind'], text: string) => {
    setLines(prev => [...prev.slice(-600), { id: lineSeq.current++, kind, text }])
  }, [])

  const loadHosts = useCallback(async (preferredId?: string) => {
    const res = await apiGet<SshHostsResponse>('/api/ssh/hosts')
    setData(res)
    const hosts = res.hosts || []
    setSelectedId(prev => {
      if (preferredId && hosts.some(h => h.id === preferredId)) return preferredId
      if (prev && hosts.some(h => h.id === prev)) return prev
      const def = hosts.find(h => h.is_default) || hosts[0]
      return def ? def.id : ''
    })
    onChanged?.()
  }, [onChanged])

  useEffect(() => {
    void loadHosts().catch(e => setError(e instanceof Error ? e.message : String(e)))
  }, [loadHosts])

  const selectedHost: SshHost | null = useMemo(
    () => data?.hosts.find(h => h.id === selectedId) || null,
    [data, selectedId],
  )

  useEffect(() => {
    termEndRef.current?.scrollIntoView({ behavior: 'auto' })
  }, [lines])

  // Open WebSocket terminal channel for the selected host
  useEffect(() => {
    if (!selectedHost || !data?.enabled) return
    setCwd(selectedHost.default_cwd || '~')
    setBlockedCmd(null)
    setRunning(false)
    setLines([{
      id: lineSeq.current++,
      kind: 'meta',
      text: `已就绪: ${selectedHost.ssh_command} (目录: ${selectedHost.default_cwd || '~'}) — 输入 Ubuntu 命令按 Enter 实时流式执行。`,
    }])

    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const ws = new WebSocket(`${proto}//${window.location.host}/ws/ssh/${encodeURIComponent(selectedHost.id)}`)
    wsRef.current = ws
    let currentOut = ''
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data)
        if (msg.type === 'ready') {
          if (msg.cwd) setCwd(msg.cwd)
        } else if (msg.type === 'start') {
          currentOut = ''
          setRunning(true)
          setBlockedCmd(null)
          setLastCmd(msg.command || '')
          pushLine('cmd', `${selectedHost.user}@${selectedHost.host}:${msg.cwd || '~'}$ ${msg.command}`)
        } else if (msg.type === 'stdout') {
          currentOut += msg.data || ''
          pushLine('out', msg.data || '')
        } else if (msg.type === 'stderr') {
          currentOut += msg.data || ''
          pushLine('err', msg.data || '')
        } else if (msg.type === 'blocked') {
          setRunning(false)
          setBlockedCmd({ command: msg.command, reason: msg.reason })
          pushLine('err', `⚠ 高危指令已拦截 (${msg.reason})：${msg.command}`)
        } else if (msg.type === 'exit') {
          setRunning(false)
          if (msg.cwd) setCwd(msg.cwd)
          setLastOutput(currentOut)
          pushLine('meta', msg.aborted ? `[已中断 · ${msg.duration_ms}ms]` : `[exit ${msg.code} · ${msg.duration_ms}ms]`)
        } else if (msg.type === 'error') {
          setRunning(false)
          pushLine('err', `错误: ${msg.message || '未知错误'}`)
        }
      } catch { /* ignore malformed ws frame */ }
    }
    return () => {
      ws.close()
      if (wsRef.current === ws) wsRef.current = null
    }
  }, [selectedHost?.id, data?.enabled, pushLine])

  async function quickConnect(e?: React.FormEvent) {
    e?.preventDefault()
    const spec = quickSpec.trim()
    if (!spec) return
    setBusy(true)
    setError('')
    try {
      const localProj = activeProject && activeProject !== '__projectless__' ? activeProject : ''
      const body: Record<string, unknown> = { spec, test_now: true }
      if (quickCred) body.password = quickCred
      if (localProj) body.local_project = localProj
      const res = await apiPost<{ ok: boolean; host?: SshHost; test?: { ok: boolean; latency_ms?: number; error?: string }; error?: string }>('/api/ssh/hosts', body)
      if (!res.ok || !res.host) throw new Error(res.error || '添加主机失败')
      setQuickSpec('')
      setQuickCred('')
      await loadHosts(res.host.id)
      if (res.test?.ok) {
        onToast?.(tr(`✓ 已连接 ${res.host.name} (${res.test.latency_ms ?? 0}ms)`))
      } else if (res.test && !res.test.ok) {
        onToast?.(tr(`已保存 ${res.host.name}，测试连接提示: ${res.test.error || '请检查密码或公钥'}`))
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  async function importSshConfig() {
    setBusy(true); setError('')
    try {
      const res = await apiPost<{ ok: boolean; count: number }>('/api/ssh/import-config', {})
      await loadHosts()
      onToast?.(tr(`✓ 已从 ~/.ssh/config 导入 ${res.count} 台主机`, `Imported ${res.count} hosts from ~/.ssh/config`))
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally { setBusy(false) }
  }

  async function testHost(host: SshHost) {
    setBusy(true); setError('')
    try {
      const res = await apiPost<{ ok: boolean; latency_ms?: number; uname?: string; error?: string }>(
        `/api/ssh/hosts/${encodeURIComponent(host.id)}/test`, {}
      )
      await loadHosts(host.id)
      if (res.ok) onToast?.(`✓ ${host.name} 在线 (${res.latency_ms}ms · ${res.uname || 'Linux'})`)
      else setError(res.error || '连接失败')
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally { setBusy(false) }
  }

  async function inspectHost(host: SshHost) {
    setInspecting(true); setError('')
    try {
      const res = await apiGet<{ ok: boolean; snapshot?: SshSnapshot; error?: string }>(
        `/api/ssh/hosts/${encodeURIComponent(host.id)}/inspect`
      )
      if (!res.ok) throw new Error(res.error || '采集失败')
      await loadHosts(host.id)
      onToast?.(tr('✓ 已更新 Ubuntu 开发态势快照', 'Ubuntu dev snapshot refreshed'))
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally { setInspecting(false) }
  }

  async function syncProject(host: SshHost) {
    const localDir = host.local_project || (activeProject && activeProject !== '__projectless__' ? activeProject : '')
    if (!localDir) {
      setError(tr('当前未打开本地工程且主机未绑定本地目录，请先在「连接配置」绑定工程。', 'No local project bound.'))
      return
    }
    setSyncing(true); setError('')
    try {
      const res = await apiPost<{ ok: boolean; files?: number; compressed_bytes?: number; remote_dir?: string; error?: string }>(
        `/api/ssh/hosts/${encodeURIComponent(host.id)}/sync`,
        { local_dir: localDir, remote_dir: host.default_cwd || '' }
      )
      if (!res.ok) throw new Error(res.error || '同步失败')
      onToast?.(`✓ 已同步 ${res.files} 个文件 (${Math.round((res.compressed_bytes || 0) / 1024)} KB) 到 ${res.remote_dir}`)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally { setSyncing(false) }
  }

  function execTermCommand(rawCmd?: string, confirmDangerous = false) {
    const cmd = (rawCmd ?? cmdInput).trim()
    if (!cmd || !wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return
    wsRef.current.send(JSON.stringify({ type: 'exec', command: cmd, cwd, confirm_dangerous: confirmDangerous }))
    if (rawCmd === undefined) {
      setCmdInput('')
      setCmdHistory(prev => [cmd, ...prev.filter(x => x !== cmd)].slice(0, 60))
      setHistIdx(-1)
    }
  }

  if (data && !data.enabled) {
    return (
      <div className="dsw-surface-card dsw-plugin-stack">
        <strong>{tr('SSH 远程开发插件已停用', 'Remote SSH plugin is disabled')}</strong>
        <p className="dsw-muted">{tr('请前往「插件市场 → Pix 原生」重新订阅启用「SSH 远程开发」。', 'Enable pix-remote-ssh in Plugin Market -> Pix native.')}</p>
      </div>
    )
  }

  return (
    <div className="ssh-ws">
      <form className="ssh-quickbar" onSubmit={quickConnect}>
        <Plug size={15} />
        <input
          className="dsw-input ssh-quick-spec"
          aria-label={tr('SSH 连接指令', 'SSH target')}
          placeholder={tr('直接输入如: ssh root@192.168.0.101 或 ssh -p 2222 ubuntu@10.0.0.5', 'e.g. ssh root@192.168.0.101')}
          value={quickSpec}
          onChange={e => setQuickSpec(e.target.value)}
        />
        <input
          className="dsw-input ssh-quick-pass"
          type="password"
          aria-label={tr('密码（可选）', 'Password (optional)')}
          placeholder={tr('密码（密钥登录可留空）', 'Password (optional)')}
          value={quickCred}
          onChange={e => setQuickCred(e.target.value)}
        />
        <button type="submit" className="dsw-btn-primary" disabled={busy || !quickSpec.trim()}>
          <Plus size={13} /> {tr('连接并保存', 'Connect & Save')}
        </button>
        {(data?.ssh_config_count || 0) > 0 && (
          <button type="button" className="dsw-btn-secondary" disabled={busy} onClick={() => void importSshConfig()}>
            {tr(`导入 ~/.ssh/config (${data?.ssh_config_count})`, `Import ~/.ssh/config (${data?.ssh_config_count})`)}
          </button>
        )}
      </form>

      {error && <div className="pix-market-error" role="alert">{error}</div>}

      <div className="ssh-body">
        <aside className="ssh-hosts">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '2px 4px' }}>
            <strong style={{ fontSize: 12 }}>{tr('远程主机', 'Remote Hosts')} ({data?.hosts.length || 0})</strong>
            <button type="button" className="dsw-icon-btn" title={tr('刷新列表', 'Refresh')} onClick={() => void loadHosts()}>
              <RefreshCw size={12} />
            </button>
          </div>
          {(data?.hosts || []).map(h => (
            <div
              key={h.id}
              className={`ssh-host-card ${h.id === selectedId ? 'active' : ''}`}
              role="button"
              tabIndex={0}
              onClick={() => setSelectedId(h.id)}
              onKeyDown={e => { if (e.key === 'Enter') setSelectedId(h.id) }}
            >
              <div className="ssh-host-head">
                <span className={`ssh-dot ${h.last_status}`} />
                <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{h.name}</span>
                {h.is_default && <Star size={12} fill="currentColor" />}
              </div>
              <div className="ssh-host-sub">{h.ssh_command}</div>
              {h.default_cwd && h.default_cwd !== '~' && <div className="ssh-host-sub">{h.default_cwd}</div>}
              <div className="ssh-host-actions" onClick={e => e.stopPropagation()}>
                <button type="button" className="ssh-chip" disabled={busy} onClick={() => void testHost(h)}>{tr('测连', 'Test')}</button>
                {!h.is_default && (
                  <button type="button" className="ssh-chip" onClick={async () => {
                    await apiPost(`/api/ssh/hosts/${encodeURIComponent(h.id)}/default`, {})
                    await loadHosts(h.id)
                  }}>{tr('默认', 'Default')}</button>
                )}
                <button type="button" className="ssh-chip" title={tr('删除', 'Delete')} onClick={async () => {
                  await apiDelete(`/api/ssh/hosts/${encodeURIComponent(h.id)}`)
                  await loadHosts()
                }}><Trash2 size={11} /></button>
              </div>
            </div>
          ))}
          {(!data || data.hosts.length === 0) && (
            <div className="dsw-muted" style={{ fontSize: 12, padding: 8 }}>
              {tr('在上方输入如 ssh root@192.168.0.101 即可快速接入你的 Ubuntu 开发机。', 'Enter e.g. ssh root@192.168.0.101 above to add your Ubuntu dev host.')}
            </div>
          )}
        </aside>

        <section className="ssh-main">
          {selectedHost ? (
            <>
              <div className="ssh-main-head">
                <div className="ssh-tabs">
                  <button type="button" className={`ssh-tab ${tab === 'terminal' ? 'active' : ''}`} onClick={() => setTab('terminal')}>
                    <Terminal size={13} /> {tr('实时终端', 'Terminal')}
                  </button>
                  <button type="button" className={`ssh-tab ${tab === 'overview' ? 'active' : ''}`} onClick={() => {
                    setTab('overview')
                    if (!selectedHost.last_snapshot) void inspectHost(selectedHost)
                  }}>
                    <Activity size={13} /> {tr('Ubuntu 开发态势', 'Ubuntu Dev')}
                  </button>
                  <button type="button" className={`ssh-tab ${tab === 'files' ? 'active' : ''}`} onClick={() => setTab('files')}>
                    <FolderOpen size={13} /> {tr('远程文件', 'Files')}
                  </button>
                  <button type="button" className={`ssh-tab ${tab === 'history' ? 'active' : ''}`} onClick={() => setTab('history')}>
                    <History size={13} /> {tr('操作审计', 'Audit')}
                  </button>
                  <button type="button" className={`ssh-tab ${tab === 'config' ? 'active' : ''}`} onClick={() => setTab('config')}>
                    <Settings size={13} /> {tr('连接配置', 'Config')}
                  </button>
                </div>
                <div className="pix-market-controls">
                  <button type="button" className="dsw-btn-secondary" disabled={syncing} onClick={() => void syncProject(selectedHost)}>
                    <Upload size={12} /> {syncing ? tr('同步中', 'Syncing') : tr('同步代码', 'Sync Code')}
                  </button>
                  <button type="button" className="dsw-btn-primary" onClick={() => onSendToAi(buildAiDevPrompt(selectedHost, activeProject))}>
                    <Bot size={13} /> {tr('指挥 AI 开发', 'Command AI')}
                  </button>
                </div>
              </div>

              {tab === 'terminal' && (
                <div className="ssh-panel-content">
                  <div className="ssh-chips">
                    {QUICK_CMDS.map(c => (
                      <button key={c} type="button" className="ssh-chip" disabled={running} onClick={() => execTermCommand(c)}>{c}</button>
                    ))}
                    {lastCmd && (
                      <button type="button" className="ssh-chip" onClick={() => onSendToAi(buildAiTerminalPrompt(selectedHost, cwd, lastCmd, lastOutput))}>
                        ✨ {tr('发送终端结果给 AI', 'Send Output to AI')}
                      </button>
                    )}
                  </div>
                  <div className="ssh-term-screen">
                    {lines.map(ln => <div key={ln.id} className={`ssh-term-${ln.kind}`}>{ln.text}</div>)}
                    <div ref={termEndRef} />
                  </div>
                  {blockedCmd && (
                    <div className="pix-market-controls" style={{ justifyContent: 'space-between' }}>
                      <span className="pix-market-error">{tr('高危指令已拦截', 'Dangerous command blocked')}: {blockedCmd.reason}</span>
                      <button type="button" className="dsw-btn-secondary" onClick={() => execTermCommand(blockedCmd.command, true)}>
                        {tr('我已知晓风险，强制执行', 'Run Anyway')}
                      </button>
                    </div>
                  )}
                  <div className="ssh-term-input-row">
                    <span className="ssh-cwd-pill" title={cwd}>{cwd}</span>
                    <input
                      className="dsw-input"
                      style={{ flex: 1, fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace' }}
                      placeholder={tr('输入 Linux/Ubuntu 命令按 Enter 执行（支持 cd 持续切换目录、↑↓ 历史命令）', 'Run Linux command (Enter)')}
                      value={cmdInput}
                      disabled={running}
                      onChange={e => setCmdInput(e.target.value)}
                      onKeyDown={e => {
                        if (e.key === 'Enter') { e.preventDefault(); execTermCommand() }
                        else if (e.key === 'ArrowUp' && cmdHistory.length) {
                          e.preventDefault()
                          const next = Math.min(cmdHistory.length - 1, histIdx + 1)
                          setHistIdx(next); setCmdInput(cmdHistory[next])
                        } else if (e.key === 'ArrowDown' && cmdHistory.length) {
                          e.preventDefault()
                          const next = histIdx - 1
                          setHistIdx(next); setCmdInput(next >= 0 ? cmdHistory[next] : '')
                        }
                      }}
                    />
                    {running ? (
                      <button type="button" className="dsw-btn-secondary" onClick={() => wsRef.current?.send(JSON.stringify({ type: 'abort' }))}>
                        <Square size={12} /> {tr('中断', 'Stop')}
                      </button>
                    ) : (
                      <button type="button" className="dsw-btn-primary" disabled={!cmdInput.trim()} onClick={() => execTermCommand()}>
                        <Play size={12} /> {tr('执行', 'Run')}
                      </button>
                    )}
                  </div>
                </div>
              )}

              {tab === 'overview' && (
                <SshOverviewTab
                  host={selectedHost}
                  snapshot={selectedHost.last_snapshot}
                  inspecting={inspecting}
                  syncing={syncing}
                  activeProject={activeProject}
                  onInspect={() => void inspectHost(selectedHost)}
                  onSync={() => void syncProject(selectedHost)}
                  onSendToAi={onSendToAi}
                />
              )}

              {tab === 'files' && (
                <SshFilesTab host={selectedHost} onToast={onToast} onSendToAi={onSendToAi} />
              )}

              {tab === 'history' && <SshHistoryTab host={selectedHost} />}

              {tab === 'config' && (
                <SshConfigTab
                  host={selectedHost}
                  projects={projects}
                  onSaved={() => loadHosts(selectedHost.id)}
                  onToast={onToast}
                />
              )}
            </>
          ) : (
            <div className="ssh-card" style={{ margin: 'auto', maxWidth: 480 }}>
              <strong>{tr('欢迎使用 Pix SSH 远程开发工作站', 'Welcome to Pix Remote SSH Workstation')}</strong>
              <p className="dsw-muted">
                {tr('在顶部输入如 ssh root@192.168.0.101 即可快速接入你的 Ubuntu 主机：', 'Paste e.g. ssh root@192.168.0.101 above to connect your Ubuntu dev host:')}
              </p>
              <ul className="dsw-muted" style={{ margin: 0, paddingLeft: 18, fontSize: 12, lineHeight: 1.7 }}>
                <li>{tr('实时流式远程终端：直接操作远程 Ubuntu 并自动跟踪工作目录', 'Live streaming terminal with automatic cwd tracking')}</li>
                <li>{tr('Ubuntu 开发态势：一键查看 CPU/RAM/GPU、工具链、Git 状态与活跃进程', 'Ubuntu Dev Overview: CPU/RAM/GPU, toolchain, Git & processes')}</li>
                <li>{tr('一键同步本地工程（如 sensor_plus）到远程 Ubuntu 目录', 'One-click local project tar-sync to remote Ubuntu directory')}</li>
                <li>{tr('原生 pix-ssh MCP 工具：让当前 AI 模型直接远程开发、编译与排错', 'Native pix-ssh MCP tools so your AI model can build & debug remotely')}</li>
              </ul>
            </div>
          )}
        </section>
      </div>
    </div>
  )
}
