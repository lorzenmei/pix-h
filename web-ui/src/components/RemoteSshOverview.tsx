import { useEffect, useState } from 'react'
import {
  Bot, Cpu, FileCode2, Folder, FolderUp, GitBranch, HardDrive, History, KeyRound,
  RefreshCw, Save, Server, Terminal, Upload,
} from 'lucide-react'
import { apiGet, apiPost, type ProjectInfo } from '../api/client'
import { tr } from '../i18n'
import {
  buildAiInspectPrompt,
  type SshFileEntry,
  type SshHistoryItem,
  type SshHost,
  type SshSnapshot,
} from './remoteSshTypes'

export function SshOverviewTab({
  host,
  snapshot,
  inspecting,
  syncing,
  activeProject,
  onInspect,
  onSync,
  onSendToAi,
}: {
  host: SshHost
  snapshot: SshSnapshot | null
  inspecting: boolean
  syncing: boolean
  activeProject: string
  onInspect: () => void
  onSync: () => void
  onSendToAi: (prompt: string) => void
}) {
  const memPct = Math.min(100, Math.max(0, Number(snapshot?.memory?.percent || 0)))
  const ws = snapshot?.workspace
  const tools = Object.entries(snapshot?.tools || {})
  return (
    <div className="ssh-panel-content">
      <div className="pix-market-controls">
        <button type="button" className="dsw-btn-secondary" disabled={inspecting} onClick={onInspect}>
          <RefreshCw size={13} className={inspecting ? 'spin' : undefined} />
          <span>{inspecting ? tr('正在采集 Ubuntu 状态', 'Inspecting Ubuntu') : tr('刷新开发态势', 'Refresh Dev Snapshot')}</span>
        </button>
        <button type="button" className="dsw-btn-secondary" disabled={syncing} onClick={onSync}>
          <Upload size={13} />
          <span>{syncing ? tr('正在同步代码', 'Syncing') : tr('同步本地工程到远程', 'Sync Local Project')}</span>
        </button>
        <button type="button" className="dsw-btn-primary" onClick={() => onSendToAi(buildAiInspectPrompt(host, snapshot))}>
          <Bot size={13} />
          <span>{tr('让 AI 分析开发情况', 'Ask AI to Analyze')}</span>
        </button>
      </div>

      {!snapshot ? (
        <div className="ssh-card">
          <strong>{tr('尚未采集该主机的 Ubuntu 开发状态', 'No snapshot yet')}</strong>
          <p className="dsw-muted">
            {tr('点击「刷新开发态势」一键获取系统版本、CPU/内存/磁盘、GPU、开发工具链、Git 分支与活跃进程。', 'Click Refresh Dev Snapshot to probe OS, CPU/RAM/Disk, GPU, toolchain, Git status, and processes.')}
          </p>
        </div>
      ) : (
        <>
          <div className="ssh-grid">
            <div className="ssh-card">
              <strong><Server size={13} /> {snapshot.os.pretty || 'Linux'}</strong>
              <div className="dsw-muted">{snapshot.os.hostname} · {snapshot.os.kernel} · {snapshot.os.arch}</div>
              <div>CPU: {snapshot.os.cpus || '?'} 核 · Load: {snapshot.os.load || '-'}</div>
              <div className="dsw-muted">{snapshot.os.uptime}</div>
            </div>

            <div className="ssh-card">
              <strong><Cpu size={13} /> {tr('内存与 GPU', 'Memory & GPU')}</strong>
              {snapshot.memory?.total_mb ? (
                <>
                  <div>RAM: {snapshot.memory.used_mb} / {snapshot.memory.total_mb} MB ({memPct}%)</div>
                  <div className="ssh-bar-track"><div className="ssh-bar-fill" style={{ width: `${memPct}%` }} /></div>
                </>
              ) : <div className="dsw-muted">-</div>}
              {snapshot.gpus.length > 0 ? snapshot.gpus.map((g, i) => (
                <div key={i} className="dsw-muted">
                  GPU: {g.name} · {g.mem_used_mb}/{g.mem_total_mb} MB · {g.util_pct}% · {g.temp_c}°C
                </div>
              )) : <div className="dsw-muted">{tr('未检测到 NVIDIA GPU', 'No NVIDIA GPU detected')}</div>}
            </div>

            <div className="ssh-card">
              <strong><GitBranch size={13} /> {tr('远程工作区', 'Remote Workspace')}</strong>
              <div className="ssh-host-sub" title={ws?.path}>{ws?.path || host.default_cwd}</div>
              {ws?.exists ? (
                ws.is_git ? (
                  <>
                    <div>分支: <strong>{ws.branch}</strong> · 未提交改动: <strong>{ws.dirty_count}</strong></div>
                    <div className="dsw-muted" title={ws.head}>{ws.head}</div>
                  </>
                ) : <div className="dsw-muted">{tr('目录存在（非 Git 仓库）', 'Directory exists (not a Git repo)')}</div>
              ) : <div className="dsw-muted">{tr('目录尚未创建（同步时将自动创建）', 'Directory does not exist yet')}</div>}
              {(host.local_project || (activeProject && activeProject !== '__projectless__')) && (
                <div className="dsw-muted">本地映射: {host.local_project || activeProject}</div>
              )}
            </div>

            <div className="ssh-card">
              <strong><HardDrive size={13} /> {tr('磁盘与 tmux', 'Disks & tmux')}</strong>
              {snapshot.disks.slice(0, 3).map((d, i) => (
                <div key={i}>{d.mount}: {d.used}/{d.size} ({d.use_pct})</div>
              ))}
              {snapshot.tmux.length > 0 && (
                <div className="dsw-muted">tmux: {snapshot.tmux.join(' | ')}</div>
              )}
            </div>
          </div>

          {tools.length > 0 && (
            <div className="ssh-card">
              <strong>{tr('已安装 Ubuntu 开发工具链', 'Installed Dev Toolchain')}</strong>
              <div className="ssh-chips">
                {tools.map(([k, v]) => <span key={k} className="ssh-chip" title={v}>{k}</span>)}
              </div>
            </div>
          )}

          {ws && ws.recent_commits.length > 0 && (
            <div className="ssh-card">
              <strong>{tr('最近 Git 提交', 'Recent Git Commits')}</strong>
              {ws.recent_commits.map(c => (
                <div key={c.hash} className="ssh-host-sub">
                  <strong>{c.hash}</strong> · {c.when} · {c.author} — {c.subject}
                </div>
              ))}
            </div>
          )}

          {snapshot.processes.length > 0 && (
            <div className="ssh-card">
              <strong><Terminal size={13} /> {tr('活跃进程 (Top CPU)', 'Top Active Processes')}</strong>
              {snapshot.processes.slice(0, 8).map(p => (
                <div key={p.pid} className="ssh-host-sub" title={p.cmd}>
                  PID {p.pid} · CPU {p.cpu}% · MEM {p.mem}% · {p.cmd}
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  )
}

export function SshFilesTab({
  host,
  onToast,
  onSendToAi,
}: {
  host: SshHost
  onToast?: (msg: string) => void
  onSendToAi: (prompt: string) => void
}) {
  const [curPath, setCurPath] = useState(host.default_cwd || '~')
  const [parentPath, setParentPath] = useState('')
  const [entries, setEntries] = useState<SshFileEntry[]>([])
  const [loading, setLoading] = useState(false)
  const [openFile, setOpenFile] = useState('')
  const [content, setContent] = useState('')
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  async function loadDir(target: string) {
    setLoading(true)
    setErr('')
    try {
      const res = await apiGet<{ ok: boolean; path: string; parent: string; entries: SshFileEntry[]; error?: string }>(
        `/api/ssh/hosts/${encodeURIComponent(host.id)}/files?path=${encodeURIComponent(target)}`
      )
      if (!res.ok) throw new Error(res.error || '读取目录失败')
      setCurPath(res.path)
      setParentPath(res.parent || '')
      setEntries(res.entries || [])
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }

  async function loadFile(path: string) {
    setLoading(true)
    setErr('')
    try {
      const res = await apiGet<{ ok: boolean; content: string; error?: string }>(
        `/api/ssh/hosts/${encodeURIComponent(host.id)}/file?path=${encodeURIComponent(path)}`
      )
      if (!res.ok) throw new Error(res.error || '读取文件失败')
      setOpenFile(path)
      setContent(res.content || '')
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }

  async function saveFile() {
    if (!openFile) return
    setSaving(true)
    try {
      const res = await apiPost<{ ok: boolean; error?: string }>(
        `/api/ssh/hosts/${encodeURIComponent(host.id)}/file`,
        { path: openFile, content }
      )
      if (!res.ok) throw new Error(res.error || '保存失败')
      onToast?.(tr('✓ 远程文件已保存', 'Remote file saved'))
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setSaving(false)
    }
  }

  useEffect(() => {
    setOpenFile('')
    setContent('')
    void loadDir(host.default_cwd || '~')
  }, [host.id])

  return (
    <div className="ssh-panel-content">
      <div className="ssh-term-input-row">
        <input className="dsw-input" style={{ flex: 1 }} value={curPath} onChange={e => setCurPath(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter') void loadDir(curPath) }} />
        <button type="button" className="dsw-btn-secondary" disabled={loading} onClick={() => void loadDir(curPath)}>
          <RefreshCw size={13} className={loading ? 'spin' : undefined} />
        </button>
        {parentPath && parentPath !== curPath && (
          <button type="button" className="dsw-btn-secondary" disabled={loading} onClick={() => void loadDir(parentPath)}>
            <FolderUp size={13} />
          </button>
        )}
      </div>
      {err && <div className="pix-market-error">{err}</div>}
      <div className="ssh-files-split">
        <div className="ssh-file-list">
          {entries.map(item => (
            <button key={item.path} type="button" className="ssh-file-row"
              onClick={() => void (item.is_dir ? loadDir(item.path) : loadFile(item.path))}>
              {item.is_dir ? <Folder size={13} /> : <FileCode2 size={13} />}
              <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{item.name}</span>
            </button>
          ))}
          {!loading && entries.length === 0 && <div className="dsw-muted" style={{ padding: 8 }}>{tr('空目录', 'Empty directory')}</div>}
        </div>
        <div className="ssh-file-editor">
          {openFile ? (
            <>
              <div className="pix-market-controls">
                <span className="ssh-host-sub" style={{ flex: 1 }}>{openFile}</span>
                <button type="button" className="dsw-btn-secondary" onClick={() => onSendToAi(
                  `请使用 pix-ssh 读取并帮我审查/修改远程主机 ${host.name} (${host.ssh_command}) 上的文件：\n${openFile}`
                )}><Bot size={12} /> {tr('交给 AI', 'Ask AI')}</button>
                <button type="button" className="dsw-btn-primary" disabled={saving} onClick={() => void saveFile()}>
                  <Save size={12} /> {saving ? tr('保存中', 'Saving') : tr('保存', 'Save')}
                </button>
              </div>
              <textarea className="dsw-textarea ssh-file-textarea" value={content} onChange={e => setContent(e.target.value)} />
            </>
          ) : (
            <div className="ssh-card dsw-muted">{tr('点击左侧远程文件即可在线预览、编辑并保存，或一键交给当前 AI 模型处理。', 'Select a remote file to preview, edit, or hand off to the AI model.')}</div>
          )}
        </div>
      </div>
    </div>
  )
}

export function SshHistoryTab({ host }: { host: SshHost }) {
  const [items, setItems] = useState<SshHistoryItem[]>([])
  const [loading, setLoading] = useState(false)

  async function load() {
    setLoading(true)
    try {
      const res = await apiGet<{ ok: boolean; items: SshHistoryItem[] }>(
        `/api/ssh/history?host_id=${encodeURIComponent(host.id)}&limit=60`
      )
      setItems(res.items || [])
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { void load() }, [host.id])

  return (
    <div className="ssh-panel-content">
      <div className="pix-market-controls">
        <strong><History size={13} /> {tr('远程命令执行记录（含 AI 与手动操作）', 'Command Audit Log (AI & Manual)')}</strong>
        <button type="button" className="dsw-btn-secondary" disabled={loading} onClick={() => void load()}>
          <RefreshCw size={12} className={loading ? 'spin' : undefined} /> {tr('刷新', 'Refresh')}
        </button>
      </div>
      {items.length === 0 ? (
        <div className="ssh-card dsw-muted">{tr('暂无执行记录。', 'No commands executed yet.')}</div>
      ) : items.map(it => (
        <div key={it.id} className="ssh-card">
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
            <span className={it.source === 'ai' ? 'ssh-badge-ai' : 'ssh-badge-ui'}>{it.source === 'ai' ? 'AI' : tr('手动', 'Manual')}</span>
            <code style={{ fontSize: 12 }}>{it.command}</code>
            <span className="dsw-muted" style={{ marginLeft: 'auto', fontSize: 11 }}>
              exit {it.exit_code} · {it.duration_ms}ms · {new Date(it.ts * 1000).toLocaleTimeString()}
            </span>
          </div>
          {it.output_preview && <pre className="ssh-term-meta" style={{ margin: 0, whiteSpace: 'pre-wrap' }}>{it.output_preview.slice(0, 360)}</pre>}
        </div>
      ))}
    </div>
  )
}

export function SshConfigTab({
  host,
  projects,
  onSaved,
  onToast,
}: {
  host: SshHost
  projects: ProjectInfo[]
  onSaved: () => Promise<void>
  onToast?: (msg: string) => void
}) {
  const [name, setName] = useState(host.name)
  const [addr, setAddr] = useState(host.host)
  const [port, setPort] = useState(String(host.port || 22))
  const [user, setUser] = useState(host.user)
  const [authMode, setAuthMode] = useState<'auto' | 'key' | 'password'>(host.auth_mode)
  const [identity, setIdentity] = useState(host.identity_file)
  const [secret, setSecret] = useState('')
  const [defaultCwd, setDefaultCwd] = useState(host.default_cwd)
  const [localProject, setLocalProject] = useState(host.local_project)
  const [notes, setNotes] = useState(host.notes)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')

  useEffect(() => {
    setName(host.name); setAddr(host.host); setPort(String(host.port || 22))
    setUser(host.user); setAuthMode(host.auth_mode); setIdentity(host.identity_file)
    setSecret(''); setDefaultCwd(host.default_cwd); setLocalProject(host.local_project)
    setNotes(host.notes); setMsg('')
  }, [host.id])

  async function save() {
    setBusy(true); setMsg('')
    try {
      const payload: Record<string, unknown> = {
        id: host.id, name, host: addr, port: Number(port) || 22, user,
        auth_mode: authMode, identity_file: identity, default_cwd: defaultCwd,
        local_project: localProject, notes,
      }
      if (secret) payload.password = secret
      const res = await apiPost<{ ok: boolean; error?: string }>('/api/ssh/hosts', payload)
      if (!res.ok) throw new Error(res.error || '保存失败')
      setSecret('')
      await onSaved()
      onToast?.(tr('✓ SSH 主机配置已保存', 'SSH host config saved'))
    } catch (e) {
      setMsg(e instanceof Error ? e.message : String(e))
    } finally { setBusy(false) }
  }

  async function pushKey() {
    setBusy(true); setMsg('')
    try {
      const res = await apiPost<{ ok: boolean; message?: string; error?: string }>(
        `/api/ssh/hosts/${encodeURIComponent(host.id)}/install-key`, {}
      )
      if (!res.ok) throw new Error(res.error || '部署公钥失败')
      await onSaved()
      onToast?.(res.message || tr('✓ 公钥已部署，后续免密登录', 'SSH public key installed'))
    } catch (e) {
      setMsg(e instanceof Error ? e.message : String(e))
    } finally { setBusy(false) }
  }

  return (
    <div className="ssh-panel-content">
      <div className="ssh-form-grid">
        <label className="ssh-field"><span>{tr('主机别名', 'Alias')}</span><input className="dsw-input" value={name} onChange={e => setName(e.target.value)} /></label>
        <label className="ssh-field"><span>{tr('主机 IP / 域名', 'Host')}</span><input className="dsw-input" value={addr} onChange={e => setAddr(e.target.value)} /></label>
        <label className="ssh-field"><span>{tr('用户名', 'User')}</span><input className="dsw-input" value={user} onChange={e => setUser(e.target.value)} /></label>
        <label className="ssh-field"><span>{tr('端口', 'Port')}</span><input className="dsw-input" type="number" value={port} onChange={e => setPort(e.target.value)} /></label>
        <label className="ssh-field"><span>{tr('认证方式', 'Auth Mode')}</span>
          <select className="dsw-input" value={authMode} onChange={e => setAuthMode(e.target.value as 'auto' | 'key' | 'password')}>
            <option value="auto">{tr('自动（优先密钥，有密码时回退密码）', 'Auto')}</option>
            <option value="key">{tr('仅 SSH 密钥', 'SSH Key only')}</option>
            <option value="password">{tr('密码认证（DPAPI 加密存储）', 'Password (DPAPI encrypted)')}</option>
          </select>
        </label>
        <label className="ssh-field"><span>{tr('私钥路径（可选）', 'Identity file (optional)')}</span><input className="dsw-input" placeholder="~/.ssh/id_ed25519" value={identity} onChange={e => setIdentity(e.target.value)} /></label>
        <label className="ssh-field"><span>{tr('SSH 密码（留空不修改）', 'SSH Password (blank to keep)')}</span>
          <input className="dsw-input" type="password" placeholder={host.has_password ? '•••••• (已加密保存)' : '可选，首次可用密码后一键部署公钥'} value={secret} onChange={e => setSecret(e.target.value)} />
        </label>
        <label className="ssh-field"><span>{tr('远程默认开发目录', 'Remote Default Dir')}</span><input className="dsw-input" placeholder="/root/sensor_plus" value={defaultCwd} onChange={e => setDefaultCwd(e.target.value)} /></label>
        <label className="ssh-field full"><span>{tr('绑定本地 Pix 工程（AI 与同步自动关联）', 'Bound Local Pix Project')}</span>
          <select className="dsw-input" value={localProject} onChange={e => setLocalProject(e.target.value)}>
            <option value="">{tr('不绑定特定工程', 'Not bound')}</option>
            {projects.filter(p => !p.path.startsWith('__')).map(p => (
              <option key={p.path} value={p.path}>{p.name} — {p.path}</option>
            ))}
          </select>
        </label>
        <label className="ssh-field full"><span>{tr('备注（环境说明 / 编译命令提示）', 'Notes')}</span>
          <textarea className="dsw-textarea" rows={2} value={notes} onChange={e => setNotes(e.target.value)} />
        </label>
      </div>
      {msg && <div className="pix-market-error">{msg}</div>}
      <div className="pix-market-controls">
        <button type="button" className="dsw-btn-primary" disabled={busy} onClick={() => void save()}>
          <Save size={13} /> {tr('保存配置', 'Save Config')}
        </button>
        <button type="button" className="dsw-btn-secondary" disabled={busy} onClick={() => void pushKey()}>
          <KeyRound size={13} /> {tr('一键部署免密公钥 (ssh-copy-id)', 'Deploy SSH Public Key')}
        </button>
      </div>
    </div>
  )
}

