import { useEffect, useRef, useState } from 'react'
import { ArrowRight, ArrowUpCircle, CheckCircle2, History, RefreshCw, Server, TriangleAlert } from 'lucide-react'
import './PiUpdateDialog.css'
import { apiGet, apiPost } from '../api/client'
import { tr } from '../i18n'
import { PixDialog } from './PixDialog'

export interface PiUpdateCheck {
  local: string | null
  latest: string | null
  previous?: string | null
  missing_chunks?: string[]
  needs_update: boolean
  dismissed: boolean
  custom_path?: boolean
  skipped?: boolean
  reason?: string
  registry?: string
}

const REGISTRIES: { label: string; url: string }[] = [
  { label: 'npm 官方 · registry.npmjs.org', url: 'https://registry.npmjs.org/' },
  { label: '国内镜像 · npmmirror', url: 'https://registry.npmmirror.com' },
]

export async function fetchPiUpdate(manual: boolean, registry?: string): Promise<PiUpdateCheck> {
  const q = new URLSearchParams()
  if (manual) q.set('manual', '1')
  if (registry) q.set('registry', registry)
  const res = await fetch(`/api/pi/update/check?${q}`, { cache: 'no-store' })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json()
}

function older(version: string, current: string) {
  return /^(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}$/.test(version)
    && version.localeCompare(current, 'en', { numeric: true }) < 0
}

function RollbackPicker({ current, previous, registry, running, install, cancel }: {
  current: string; previous?: string | null; registry: string; running: boolean
  install: (version: string) => void; cancel: () => void
}) {
  const [target, setTarget] = useState(previous || '')
  const [versions, setVersions] = useState<string[] | null>(null)
  useEffect(() => {
    let active = true
    apiGet<{ versions: string[] }>(`/api/pi/update/versions?${new URLSearchParams({ registry })}`)
      .then(data => { if (active) setVersions(data.versions.filter(v => older(v, current))) })
      .catch(() => { if (active) setVersions([]) })
    return () => { active = false }
  }, [registry, current])
  const valid = older(target, current)
  return <section className="dsw-surface-card pi-rollback">
    <strong><History size={15} />{tr('回退到旧版', 'Roll back')} · {current} → {valid ? target : '—'}</strong>
    <div className="pi-version-picker">
      <label>{tr('历史版本', 'Older versions')}
      <select className="composer-select" aria-label={tr('历史版本', 'Older versions')} disabled={running}
        value={versions?.includes(target) || target === previous ? target : ''} onChange={e => setTarget(e.target.value)}>
        <option value="">{versions === null ? tr('正在获取历史版本…', 'Loading versions…') : tr('选择旧版或手动输入', 'Select or enter a version')}</option>
        {previous && <option value={previous}>{previous} · {tr('升级前版本', 'Before update')}</option>}
        {versions?.filter(v => v !== previous).map(v => <option key={v}>{v}</option>)}
      </select></label>
      <label>{tr('或手动输入版本号', 'Or enter a version')}
      <input className="dsw-input" aria-label={tr('回退版本号', 'Rollback version')} placeholder="1.10.0"
        value={target} disabled={running} onChange={e => setTarget(e.target.value.trim())} /></label>
    </div>
    {target && !valid && <small role="alert">{tr('请输入低于当前版本的完整版本号。', 'Enter a full version below the current one.')}</small>}
    {versions?.length === 0 && <small>{tr('未找到历史版本，可直接填写完整版本号。', 'No older versions found. Enter a version manually.')}</small>}
    <small>{tr('回退会替换全局 Pi CLI。请先结束其他应用中的 Pi 任务，当前对话会自动重连。',
      'Rollback replaces the global Pi CLI. Finish Pi tasks in other apps first. This chat will reconnect.')}</small>
    <div className="pi-actions">
      <button className="dsw-btn-secondary" type="button" disabled={running} onClick={cancel}>{tr('取消', 'Cancel')}</button>
      <button className="dsw-btn-primary" type="button" disabled={!valid || running} onClick={() => install(target)}>
        {running ? tr('回退中…', 'Rolling back…') : tr('确认回退', 'Confirm rollback')}</button>
    </div>
  </section>
}

export function PiUpdateDialog({
  initial,
  onClose,
  onUpdated,
  onDismissed,
  onToast,
}: {
  initial?: PiUpdateCheck | null
  onClose: () => void
  onUpdated: (version: string) => void
  onDismissed: (version: string) => void
  onToast?: (msg: string) => void
}) {
  const [state, setState] = useState<PiUpdateCheck | null>(initial ?? null)
  const [checking, setChecking] = useState(!initial)
  const [registry, setRegistry] = useState(() => {
    const cur = (initial?.registry || '').trim()
    return REGISTRIES.find(r => r.url.replace(/\/$/, '') === cur.replace(/\/$/, ''))?.url || REGISTRIES[0].url
  })
  const [running, setRunning] = useState(false)
  const [log, setLog] = useState('')
  const [error, setError] = useState('')
  const [done, setDone] = useState('')
  const [rollback, setRollback] = useState(false)
  const checkId = useRef(0)

  async function recheck(reg = registry, manual = true) {
    const id = ++checkId.current
    setRollback(false); setChecking(true); setError(''); setDone(''); setLog('')
    try {
      const s = await fetchPiUpdate(manual, reg)
      if (id === checkId.current) {
        setState(s)
        const saved = REGISTRIES.find(r => r.url.replace(/\/$/, '') === s.registry?.replace(/\/$/, ''))
        if (saved) setRegistry(saved.url)
      }
    } catch (e) {
      if (id === checkId.current) { setState(null); setError(e instanceof Error ? e.message : String(e)) }
    } finally {
      if (id === checkId.current) setChecking(false)
    }
  }

  useEffect(() => { if (!initial) void recheck('', true) }, []) // eslint-disable-line react-hooks/exhaustive-deps

  function changeRegistry(url: string) {
    setRegistry(url)
    void recheck(url)
    void apiPost('/api/pi/update/registry', { registry: url }).catch(() => {})
  }

  async function runUpdate(target?: string) {
    if (running || checking) return
    setRunning(true); setError(''); setDone('')
    setLog(`$ npm install -g @earendil-works/pi-coding-agent@${target || state?.latest}\n`)
    const payload = target ? { registry, rollback_to: target, from_version: state?.local, confirm: true }
      : { registry, update_to: state?.latest, from_version: state?.local }
    try {
      const res = await apiPost<{ ok: boolean; code: number; log: string; version: string | null; error?: string }>('/api/pi/update/run', payload)
      if (res.log) setLog(prev => prev + res.log + '\n')
      if (res.ok && res.version) {
        const local = res.version
        setState(prev => prev && ({ ...prev, local, missing_chunks: [], previous: target ? null : prev.local,
          needs_update: Boolean(prev.latest && older(local, prev.latest)) }))
        setRollback(false)
        setDone((target ? tr('已回退到 {v}，已核验安装版本。', 'Rolled back to {v}. Installation verified.')
          : tr('已更新到 {v}，已核验安装版本。', 'Updated to {v}. Installation verified.')).replace('{v}', local))
        onUpdated(res.version)
      } else {
        if (res.version && state && res.version !== state.local) {
          const local = res.version
          setRollback(false)
          setState({ ...state, local, previous: target ? null : state.local,
            needs_update: Boolean(state.latest && older(local, state.latest)) })
        }
        setError(res.error || tr('安装失败（退出码 {code}）。请查看安装日志，或切换下载源重试。', 'Install failed (exit {code}). Check the log or try another registry.').replace('{code}', String(res.code)))
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setRunning(false)
    }
  }

  async function dismiss() {
    if (!state?.latest) return
    try {
      await apiPost('/api/pi/update/dismiss', { version: state.latest })
      onDismissed(state.latest)
      onToast?.(tr('已忽略 pi CLI {v}，不再提示').replace('{v}', state.latest))
    } catch { /* ignore */ }
  }

  const custom = state?.custom_path || state?.reason === 'custom_path'
  const missing = state?.missing_chunks?.[0]
  const available = state?.needs_update && !custom
  const busy = running || checking
  const status = checking ? tr('正在检查…', 'Checking…')
    : running ? (rollback ? tr('正在回退…', 'Rolling back…') : tr('正在更新…', 'Updating…'))
    : error ? tr('操作失败', 'Failed')
    : custom ? tr('自定义安装', 'Custom install')
    : missing ? tr('安装不完整', 'Incomplete')
    : !state?.local ? tr('未检测到 Pi CLI', 'Not installed')
    : !state.latest ? tr('未获取到最新版本', 'Latest unknown')
    : available ? tr('有新版本', 'Update available') : tr('已是最新', 'Up to date')
  const guidance = custom ? tr('当前使用自定义路径，请在原安装位置管理版本。', 'Manage this installation at its custom path.')
    : !state?.local ? tr('请通过「帮助 → 安装 / 配置向导」安装 Pi CLI。', 'Use Help → Setup to install Pi CLI.')
    : !state.latest ? tr('请检查网络，或切换下载源重试。仍可手动指定回退版本。', 'Check your network or switch sources. Manual rollback is still available.')
    : available ? tr('更新会替换全局 Pi CLI。请先结束运行中的任务，空闲对话会自动重连。', 'This replaces the global Pi CLI. Finish active tasks first. Idle chats will reconnect.')
    : tr('无需更新。如果升级后模型请求异常，可回退到上一个可用版本。', 'No update needed. If model requests fail after updating, roll back to a working version.')
  return (
    <PixDialog title={tr('Pi CLI 更新', 'Pi CLI updates')} onClose={onClose}>
      <div className="pi-update" aria-busy={busy}>
        <section className="pi-versions">
          <div><span>{tr('当前版本', 'Installed')}</span><strong>{state?.local || '—'}</strong></div>
          <ArrowRight size={17} aria-hidden />
          <div><span>{tr('最新版本', 'Latest')}</span><strong>{custom ? '—' : state?.latest || '—'}</strong></div>
          <span className="pi-badge" role="status" data-warning={Boolean(!busy && (error || missing || !state?.latest))}>
            {busy ? <RefreshCw size={13} className="spin" /> : error || missing ? <TriangleAlert size={14} />
              : available ? <ArrowUpCircle size={14} /> : state?.latest ? <CheckCircle2 size={14} /> : null}{status}
          </span>
        </section>
        {!custom && <div className="pi-source">
          <label htmlFor="pi-registry"><Server size={14} />{tr('下载源', 'Registry')}</label>
          <select id="pi-registry" value={registry} disabled={running} onChange={e => changeRegistry(e.target.value)}>
            {REGISTRIES.map(r => <option key={r.url} value={r.url}>{r.label}</option>)}
          </select>
        </div>}
        {missing && !checking && <p role="alert">{tr('缺少模块：', 'Missing module: ')}{missing}。{tr('请重新安装或回退到可用版本。', 'Reinstall or roll back.')}</p>}
        {error && <p role="alert">{error}</p>}
        {done && <p className="pi-done" role="status"><CheckCircle2 size={15} />{done}</p>}
        {running && <><progress aria-label={status} /><small>{tr('正在安装并核验版本。可关闭此面板，安装将在后台继续。', 'Installing and verifying. You may close this panel; installation continues in the background.')}</small></>}
        {!busy && !done && !rollback && !error && !missing && <small>{guidance}</small>}
        {rollback && state?.local ? <RollbackPicker current={state.local} previous={state.previous}
          registry={registry} running={running} install={v => void runUpdate(v)} cancel={() => setRollback(false)} /> :
          <div className="pi-actions">
            {state?.local && !custom && !state.skipped && <button type="button" className="pi-back" disabled={busy}
              onClick={() => { setRollback(true); setDone(''); setError(''); setLog('') }}><History size={14} />{tr('回退旧版', 'Roll back')}</button>}
            {available && !done && <button type="button" className="pi-ignore" disabled={busy} onClick={() => void dismiss()}>{tr('忽略此版本', 'Skip version')}</button>}
            <button type="button" className={available && !done ? 'dsw-btn-secondary' : 'dsw-btn-primary'} disabled={busy} onClick={() => void recheck()}>
              <RefreshCw size={13} />{tr('重新检查', 'Check again')}
            </button>
            {available && !done && <button type="button" className="dsw-btn-primary" disabled={busy} onClick={() => void runUpdate()}>
              <ArrowUpCircle size={14} />{tr('立即更新', 'Update now')}
            </button>}
          </div>}
        {log && <details open={Boolean(error)}><summary>{tr('安装日志', 'Installation log')}</summary><pre>{log}</pre></details>}
      </div>
    </PixDialog>
  )
}
