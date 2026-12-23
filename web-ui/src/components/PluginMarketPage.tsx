import { useEffect, useRef, useState } from 'react'
import {
  ArrowLeft,
  ChevronDown,
  Code2,
  Loader2,
  Puzzle,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Trash2,
} from 'lucide-react'
import { apiGet, apiPost, type ModelItem } from '../api/client'
import { tr, useLanguage } from '../i18n'
import { useRemoval } from './RemovalProvider'
import { webClientState, type PluginManifest } from '../kernel/pluginLoader'
import { managePlugin, type MarketRequest, MarketCards, sourceLabel, stateLabel, usePluginInventory } from './PluginInventory'
import {
  AdaptProgressDialog,
  type AdaptDraft,
  type AdaptJobState,
} from './AdaptProgressDialog'
import { DeepSeekBadge, DeepSeekIcon } from './DeepSeekIcon'
import { DshMarket, type VerifiedSource } from './DshMarket'
import { NativeMarket } from './NativeMarket'
import { DshRuntimePanel } from './DshRuntimePanel'
import { PixDialog } from './PixDialog'
import '../styles/plugin-market.css'

interface PluginMarketPageProps {
  request?: MarketRequest
  plugins: PluginManifest[]
  models: ModelItem[]
  onBack: () => void
  onPluginsChanged: () => Promise<void>
  onOpenRightTab: (tabKey: string) => void
  onToast: (msg: string) => void
  onConfigureNative?: (id: string) => void
  onNativeChanged?: (id: string, enabled: boolean) => void
}

type Tab = 'native' | 'dsh' | 'installed'

interface StartAdaptOptions {
  source?: string
  verifiedSource?: VerifiedSource | null
  instructions?: string
}

const messageOf = (error: unknown) => (error instanceof Error ? error.message : String(error))

function isDshPlugin(plugin: PluginManifest) {
  return typeof plugin.adapted_from?.npm === 'string' || plugin.id.startsWith('dsh-') || /\(DSH\)/i.test(plugin.name)
}

export function PluginMarketPage({
  request, plugins,
  models,
  onBack,
  onPluginsChanged: syncPlugins,
  onOpenRightTab,
  onToast,
  onConfigureNative,
  onNativeChanged,
}: PluginMarketPageProps) {
  useLanguage()
  const [tab, setTab] = useState<Tab>(request && !request.package ? 'installed' : 'dsh')
  const { inventory, items, upstream, refresh, error: inventoryError } = usePluginInventory(tab)
  const pageRef = useRef<HTMLDivElement>(null)
  useEffect(() => { pageRef.current?.scrollTo(0, 0) }, [tab])
  const focused = useRef<MarketRequest | undefined>(undefined)
  useEffect(() => {
    if (tab !== 'installed' || !request?.key || focused.current === request) return
    const target = document.querySelector<HTMLElement>(`article[data-plugin-key="${CSS.escape(request.key)}"]`)
    if (target) {
      focused.current = request
      target.scrollIntoView({ block: 'center' })
      target.animate([{ outline: '2px solid var(--dsw-alias-accent)' }, { outline: '2px solid transparent' }], 2500)
    }
  }, [request, tab, inventory])
  async function onPluginsChanged() {
    try { await syncPlugins() } finally { await refresh() }
  }
  function nativeChanged(id: string, enabled: boolean) {
    onNativeChanged?.(id, enabled)
    void refresh()
  }

  const [installingDsh, setInstallingDsh] = useState(false)
  async function installDsh(pkg: string, version: string) {
    setInstallingDsh(true)
    try {
      await apiPost('/api/plugins/manage', { op: 'install', package: pkg, version, profile: 'web' })
      await onPluginsChanged()
      onToast(pkg === '@dsh-market/plugin'
        ? tr('已安装受限适配版，可从侧栏打开 DSH Market', 'Installed. Open DSH Market in the sidebar.')
        : tr(`已安装 ${pkg}，请检查运行状态`, `Installed ${pkg}; check runtime status.`))
      setTab('installed')
    } finally {
      setInstallingDsh(false)
    }
  }

  const [studioOpen, setStudioOpen] = useState(false)
  const [starting, setStarting] = useState(false)
  const [sourceInput, setSourceInput] = useState('')
  const [verified, setVerified] = useState<VerifiedSource | null>(null)
  const [extraNote, setExtraNote] = useState('')
  const [selectedModel, setSelectedModel] = useState('')
  const [adaptError, setAdaptError] = useState('')

  const [jobState, setJobState] = useState<AdaptJobState | null>(null)
  const [jobSourceLabel, setJobSourceLabel] = useState('')
  const [displayElapsedMs, setDisplayElapsedMs] = useState(0)
  const [progressOpen, setProgressOpen] = useState(false)
  const [cancelling, setCancelling] = useState(false)

  const [draft, setDraft] = useState<AdaptDraft | null>(null)
  const [edited, setEdited] = useState(false)
  const [approved, setApproved] = useState(false)
  const [installing, setInstalling] = useState(false)
  const [inspectSource, setInspectSource] = useState<{ id: string; tsx: string } | null>(null)
  const [installedDetail, setInstalledDetail] = useState<PluginManifest | null>(null)

  useEffect(() => {
    if (!request) return
    setTab(request.package ? 'dsh' : 'installed')
    setInstalledDetail(null)
    setInspectSource(null)
    setProgressOpen(false)
  }, [request])

  const studioRef = useRef<HTMLTextAreaElement>(null)
  const lastLaunchRef = useRef<StartAdaptOptions>({})
  const jobStartedAtRef = useRef<number>(0)
  const progressOpenRef = useRef<boolean>(false)
  progressOpenRef.current = progressOpen

  const isRunning = jobState?.status === 'running'
  const adapting = isRunning || starting || installing
  const activeJobId = jobState?.id || ''

  function clearDraft() {
    setDraft(null)
    setEdited(false)
    setApproved(false)
    setAdaptError('')
  }

  // Smooth elapsed timer while running
  useEffect(() => {
    if (!isRunning) {
      if (jobState) setDisplayElapsedMs(jobState.elapsed_ms)
      return
    }
    const timer = window.setInterval(() => {
      if (jobStartedAtRef.current > 0) {
        setDisplayElapsedMs(Math.max(0, Date.now() - jobStartedAtRef.current))
      }
    }, 200)
    return () => window.clearInterval(timer)
  }, [isRunning, jobState?.elapsed_ms])

  // Poll backend job progress while running
  useEffect(() => {
    if (!activeJobId || !isRunning) return
    let cancelled = false
    let inFlight = false

    async function pollOnce() {
      if (cancelled || inFlight) return
      inFlight = true
      try {
        const snap = await apiGet<AdaptJobState & { ok: boolean }>(
          `/api/plugins/dsh/adapt/jobs/${encodeURIComponent(activeJobId)}`
        )
        if (cancelled) return
        setJobState(snap)
        if (snap.status === 'running') {
          const syncedStart = Date.now() - snap.elapsed_ms
          if (jobStartedAtRef.current === 0 || Math.abs(syncedStart - jobStartedAtRef.current) > 1500) {
            jobStartedAtRef.current = syncedStart
          }
          setDisplayElapsedMs(snap.elapsed_ms)
        } else {
          setDisplayElapsedMs(snap.elapsed_ms)
          setCancelling(false)
          if (snap.status === 'done' && snap.result) {
            setDraft(snap.result)
            setEdited(false)
            setApproved(false)
            setAdaptError('')
            if (!progressOpenRef.current) {
              onToast(
                snap.result.audit?.ok
                  ? tr('AI 插件改造已完成，请审阅并热安装', 'AI plugin adaptation complete. Review and install.')
                  : tr('AI 插件改造已完成，但未通过编译或安全校验', 'AI plugin adaptation finished with validation errors.')
              )
            }
          } else if (snap.status === 'error') {
            const errMsg = snap.error || tr('AI 改造失败', 'AI adaptation failed')
            setAdaptError(errMsg)
            if (!progressOpenRef.current) {
              onToast(`${tr('改造失败', 'Adaptation failed')}: ${errMsg}`)
            }
          } else if (snap.status === 'cancelled') {
            if (!progressOpenRef.current) {
              onToast(tr('已取消改造，未安装插件。', 'Adaptation canceled. The plugin was not installed.'))
            }
          }
        }
      } catch (err) {
        if (!cancelled) {
          setAdaptError(messageOf(err))
        }
      } finally {
        inFlight = false
      }
    }

    void pollOnce()
    const interval = window.setInterval(() => {
      void pollOnce()
    }, 400)
    return () => {
      cancelled = true
      window.clearInterval(interval)
    }
  }, [activeJobId, isRunning])

  async function startAdapt(opts: StartAdaptOptions = {}, modelKey?: string) {
    if (adapting) return
    const useVerified = opts.verifiedSource !== undefined ? opts.verifiedSource : verified
    const rawSource = (opts.source ?? (useVerified ? useVerified.reference : sourceInput)).trim()
    if (!rawSource) {
      setAdaptError(tr('请输入 DSH 包名/命令，或粘贴 DSH 插件描述/源码', 'Enter a DSH package/command or paste plugin requirements/source'))
      return
    }

    if (draft && !window.confirm(tr('重新生成会替换当前草稿，继续吗？', 'Replace your draft with a new one?'))) return
    const instructions = opts.instructions ?? extraNote
    lastLaunchRef.current = { source: rawSource, verifiedSource: useVerified, instructions }
    setSourceInput(rawSource)
    setExtraNote(instructions)
    setVerified(useVerified?.reference === rawSource ? useVerified : null)
    clearDraft()
    setJobState(null)
    setStarting(true)
    setCancelling(false)
    setJobSourceLabel(rawSource.slice(0, 120))
    // A retry may pin a specific model (chosen in the failure dialog); otherwise
    // fall back to the studio's model selector (empty = automatic default).
    const effectiveModel = modelKey !== undefined ? modelKey : selectedModel
    if (modelKey !== undefined) setSelectedModel(modelKey)
    const [provider, model] = effectiveModel ? effectiveModel.split('::', 2) : ['', '']

    try {
      const payload: Record<string, unknown> = {
        extra_instructions: instructions,
        provider: provider || undefined,
        model: model || undefined,
        allow_online: true,
      }
      if (useVerified && rawSource === useVerified.reference) {
        payload.reference = useVerified.reference
        payload.integrity = useVerified.integrity
      } else {
        payload.source = rawSource
      }

      const res = await apiPost<{ ok: boolean; job_id: string }>('/api/plugins/dsh/adapt/start', payload)
      jobStartedAtRef.current = Date.now()
      setDisplayElapsedMs(0)
      setJobState({
        id: res.job_id,
        status: 'running',
        stage: 'evidence',
        model: provider && model ? `${provider}/${model}` : '',
        evidence_summary: useVerified ? `${tr('已核验', 'Verified')} ${useVerified.reference}` : '',
        elapsed_ms: 0,
        steps: [
          {
            ts: Date.now(),
            stage: 'evidence',
            message: tr('已启动 AI 插件改造任务，正在核验资料', 'Started AI adaptation job, collecting evidence'),
          },
        ],
      })
      setProgressOpen(true)
    } catch (err) {
      const msg = messageOf(err)
      setAdaptError(msg)
      setProgressOpen(false)
      onToast(`${tr('启动改造失败', 'Failed to start adaptation')}: ${msg}`)
    } finally {
      setStarting(false)
    }
  }

  async function cancelAdapt() {
    if (!activeJobId || !isRunning || cancelling) return
    setCancelling(true)
    try {
      const res = await apiPost<{ ok: boolean; status: string }>(
        `/api/plugins/dsh/adapt/jobs/${encodeURIComponent(activeJobId)}/cancel`,
        {}
      )
      // If the job already finished, let polling retrieve its draft or error.
      if (res.status !== 'cancelled') return
      setJobState((prev) =>
        prev?.id === activeJobId && prev.status === 'running'
          ? {
              ...prev,
              status: 'cancelled',
              stage: 'cancelled',
              steps: [
                ...prev.steps,
                {
                  ts: Date.now(),
                  stage: 'cancelled',
                  message: tr('已取消改造任务', 'Adaptation job cancelled'),
                },
              ],
            }
          : prev
      )
    } catch (err) {
      onToast(`${tr('取消失败', 'Cancel failed')}: ${messageOf(err)}`)
    } finally {
      setCancelling(false)
    }
  }

  function fillStudio(source: string, evidence: VerifiedSource | null = null) {
    setVerified(evidence)
    setSourceInput(source)
    setStudioOpen(true)
    setAdaptError('')
    requestAnimationFrame(() => {
      studioRef.current?.focus({ preventScroll: true })
      studioRef.current?.scrollIntoView({ block: 'center' })
    })
  }

  function updateDraftTsx(nextTsx: string) {
    setDraft((prev) => (prev ? { ...prev, client_tsx: nextTsx } : prev))
    setEdited(true)
    setApproved(false)
  }

  async function installDraft() {
    if (!draft?.audit?.ok || !approved || installing) return
    if (
      plugins.some((p) => p.id === draft.manifest.id) &&
      !window.confirm(tr('同名 Web 插件已存在。替换它？', 'A Web plugin with this ID already exists. Replace it?'))
    ) {
      return
    }
    setInstalling(true)
    setAdaptError('')
    try {
      const res = await apiPost<{ ok: boolean; manifest?: PluginManifest }>('/api/plugins/install', {
        manifest: draft.manifest,
        client_tsx: draft.client_tsx,
        skill_md: draft.skill_md,
      })
      await onPluginsChanged()
      const pid = res.manifest?.id || draft.manifest?.id
      const slots = res.manifest?.slots || draft.manifest?.slots || []
      onToast(`${tr('已安装，请查看挂载状态', 'Installed; check client status')}: ${pid}`)
      if (slots.includes('sidebar.right.tab')) {
        onOpenRightTab(`${pid}:`)
      }
      setProgressOpen(false)
      clearDraft()
      setJobState(null)
      setTab('installed')
    } catch (err) {
      setAdaptError(`${tr('安装失败', 'Install failed')}: ${messageOf(err)}`)
    } finally {
      setInstalling(false)
    }
  }

  async function togglePlugin(id: string) {
    const plugin = items.find(p => p.runtime === 'web' && p.id === id) || plugins.find(p => p.id === id)
    if (!plugin) return
    await managePlugin({ key: 'web:' + id, version: plugin.version }, !plugin.enabled)
    await onPluginsChanged()
    onToast(`${plugin.name} ${plugin.enabled ? tr('已停用', 'disabled') : tr('已启用', 'enabled')}`)
  }

  const confirmRemoval = useRemoval()
  async function removePlugin(p: PluginManifest) {
    const finish = await confirmRemoval('plugin', `${p.name}@${p.version}`)
    if (!finish) return
    try {
      await managePlugin({ key: 'web:' + p.id, version: p.version })
      await onPluginsChanged()
      onToast(`${tr('已卸载', 'Uninstalled')} ${p.name}`)
    } finally { finish() }
  }

  async function viewSource(id: string) {
    const res = await apiGet<{ client_tsx?: string }>(`/api/plugins/${encodeURIComponent(id)}/source`)
    setInspectSource({ id, tsx: res.client_tsx || '' })
  }

  function openPanel(id: string) {
    onBack()
    onOpenRightTab(`${id}:`)
  }

  function toastOnError(action: () => Promise<void>) {
    void action().catch((err) => onToast(messageOf(err)))
  }

  const studio = <>
    <div className="pix-market-controls pix-market-studio-actions">
      {jobState && <button type="button" className="pix-market-link" onClick={() => setProgressOpen(true)}>
        {isRunning ? <><Loader2 size={14} className="spin" />{tr('查看进度', 'Progress')} · {Math.floor(displayElapsedMs / 1000)}s</>
          : draft ? tr('审阅草稿', 'Review draft') : tr('日志与重试', 'Logs and retry')}
      </button>}
      <button type="button" className="dsw-btn-secondary" aria-expanded={studioOpen}
        onClick={() => setStudioOpen(!studioOpen)}>
        <Sparkles size={14} />{tr('AI 工作室', 'AI studio')}<ChevronDown size={13} />
      </button>
    </div>
    {studioOpen && <section className="dsw-surface-card dsw-plugin-stack pix-market-studio">
      {verified && <div className="pix-market-meta">
        <ShieldCheck size={14} />{tr('归档 SHA-512 已核验', 'Verified SHA-512')}
        <code title={verified.integrity}>{verified.reference}</code>
      </div>}
      <textarea ref={studioRef} className="dsw-textarea" rows={3} maxLength={18000} disabled={adapting}
        aria-label={tr('插件需求或源码', 'Plugin requirements or source')}
        placeholder={tr('描述需求，或粘贴源码、README、npm 包名或 DSH 命令', 'Describe a plugin, or paste source, README, npm package or DSH command')}
        value={sourceInput} onChange={e => {
          setSourceInput(e.target.value)
          if (verified && e.target.value.trim() !== verified.reference) setVerified(null)
          setAdaptError('')
        }} />
      <div className="pix-market-controls">
        <select aria-label={tr('改造模型', 'Adaptation model')} className="composer-select" disabled={adapting}
          value={selectedModel} onChange={e => setSelectedModel(e.target.value)}>
          <option value="">{tr('默认模型', 'Default model')}</option>
          {models.map(m => <option key={`${m.provider}::${m.id}`} value={`${m.provider}::${m.id}`}>{m.id} ({m.provider})</option>)}
        </select>
        <input aria-label={tr('定制说明', 'Customization')} className="dsw-input" maxLength={4000} disabled={adapting}
          placeholder={tr('定制说明（可选）', 'Customization (optional)')} value={extraNote} onChange={e => setExtraNote(e.target.value)} />
        <button type="button" className="dsw-btn-primary" disabled={adapting || !sourceInput.trim()} onClick={() => void startAdapt()}>
          {starting && <Loader2 size={14} className="spin" />}{tr('生成并校验草稿', 'Generate & check draft')}
        </button>
      </div>
      {adaptError && <div className="pix-market-error" role="alert">{adaptError}</div>}
    </section>}
  </>

  return (
    <div className="center-pane pix-market-shell">
      <header className="topbar pix-market-topbar">
        <button type="button" className="dsw-icon-btn" onClick={onBack} title={tr('返回对话', 'Back to chat')}>
          <ArrowLeft size={16} />
        </button>
        <Puzzle size={16} color="var(--dsw-alias-accent)" />
        <span className="topbar-title">{tr('插件市场', 'Plugin market')}</span>
        <nav className="pix-market-nav" aria-label={tr('插件市场', 'Plugin market')}>
          <button type="button" aria-pressed={tab === 'dsh'} onClick={() => setTab('dsh')}>{tr('发现', 'Discover')}</button>
          <button type="button" aria-pressed={tab === 'native'} onClick={() => setTab('native')}>{tr('原生与局域网', 'Native & LAN')}</button>
          <button type="button" aria-pressed={tab === 'installed'} onClick={() => setTab('installed')}>
            {tr('已安装', 'Installed')}{inventory && ` (${items.length})`}
          </button>
        </nav>
      </header>
      <div className="market-page pix-market-page" ref={pageRef}>
        <div className="market-inner">
          {inventoryError && <p className="pix-market-error" role="alert">
            {tr('无法更新插件清单', 'Could not refresh inventory')}: {inventoryError}{' '}
            <button type="button" className="dsw-btn-secondary" onClick={() => void refresh()}>{tr('重试', 'Retry')}</button>
          </p>}
          {tab === 'native' && <NativeMarket onConfigureNative={onConfigureNative} onNativeChanged={nativeChanged} />}
          <div hidden={tab !== 'dsh'}>
            <DshMarket plugins={plugins} upstream={upstream} onOpenAdapter={openPanel} onToggleAdapter={togglePlugin}
              onDraft={evidence => fillStudio(evidence.reference, evidence)} onAdapt={source => fillStudio(source)}
              installation={{ request, busy: installingDsh, onInstall: installDsh }} studio={studio} adapting={adapting} />
          </div>

          {tab === 'installed' && (
            <section className="dsw-plugin-stack">
              <div className="pix-market-toolbar">
                <h2>{tr('已安装插件', 'Installed plugins')}</h2>
                <button type="button" className="pix-market-link" onClick={() => void refresh()}><RefreshCw size={13} />{tr('刷新', 'Refresh')}</button>
              </div>
              {inventory && !items.length && <p className="dsw-muted">{tr('还没有安装插件。', 'No plugins installed.')}</p>}
              <div className="market-grid">
                {upstream.length > 0 && <DshRuntimePanel installedOnly plugins={upstream} onChanged={onPluginsChanged} onToast={onToast} />}
                <MarketCards items={items.filter(p => p.runtime === 'market')} onChanged={id => nativeChanged(id, false)} onError={onToast} />
                {items.filter(p => p.runtime === 'web').map(p => {
                  const state = webClientState(p)
                  return <article key={p.key} data-plugin-key={p.key} className="dsw-surface-card dsw-plugin-stack pix-market-card">
                    <div className="pix-market-card-heading">
                      <strong className="dsh-card-title">
                        {isDshPlugin(p) && <DeepSeekIcon size={16} />}<span>{p.name}</span>
                      </strong>
                      <span data-state={state} className="dsw-tag">{stateLabel(state)}</span>
                    </div>
                    <small className="pix-market-subline">{sourceLabel(p.source)}{p.version && ` · v${p.version}`}</small>
                    {p.description && <p className="pix-market-desc">{p.description}</p>}
                    <div className="pix-market-controls">
                      <button type="button" className="dsw-btn-secondary" onClick={() => toastOnError(() => togglePlugin(p.id))}>
                        {p.enabled ? tr('停用', 'Disable') : tr('启用', 'Enable')}
                      </button>
                      {p.enabled && p.slots?.includes('sidebar.right.tab') && (
                        <button type="button" className="dsw-btn-secondary" onClick={() => openPanel(p.id)}>
                          {tr('打开面板', 'Open panel')}
                        </button>
                      )}
                      <button type="button" className="pix-market-link" onClick={() => setInstalledDetail(p)}>
                        {tr('详情', 'Details')}
                      </button>
                      {!p.builtin && (
                        <button type="button" className="dsw-icon-btn pix-market-remove" aria-label={tr('卸载', 'Uninstall')}
                          title={tr('卸载', 'Uninstall')} onClick={() => toastOnError(() => removePlugin(p))}>
                          <Trash2 size={14} />
                        </button>
                      )}
                    </div>
                  </article>
                })}
              </div>
            </section>
          )}
        </div>
      </div>

      {inspectSource && (
        <PixDialog title={`${inspectSource.id}/client.tsx`} onClose={() => setInspectSource(null)}>
          <textarea className="code-editor" aria-label="client.tsx" readOnly value={inspectSource.tsx} />
        </PixDialog>
      )}

      {installedDetail && (
        <PixDialog title={installedDetail.name} onClose={() => setInstalledDetail(null)}>
          <div className="dsw-plugin-stack pix-market-detail">
            <div className="pix-market-meta">
              {isDshPlugin(installedDetail) && <DeepSeekBadge />}
              <span className={installedDetail.enabled ? 'dsw-tag' : 'dsw-tag pix-market-tag-muted'}>
                {stateLabel(webClientState(installedDetail))}
              </span>
            </div>
            <p>{installedDetail.description}</p>
            <div className="dsw-muted">
              ID: <code>{installedDetail.id}</code> · {tr('槽位', 'Slots')}: {(installedDetail.slots || []).join(', ') || tr('无', 'None')}
            </div>
            {typeof installedDetail.adapted_from?.npm === 'string' && (
              <div className="dsw-muted">
                {tr('上游参照', 'Upstream')}: <code>{installedDetail.adapted_from.npm}{installedDetail.adapted_from.version ? `@${installedDetail.adapted_from.version}` : ''}</code>
              </div>
            )}
            <div className="pix-market-controls">
              <button type="button" className="dsw-btn-secondary" onClick={() => { const id = installedDetail.id; setInstalledDetail(null); toastOnError(() => viewSource(id)) }}>
                <Code2 size={14} />
                <span>{tr('查看 TSX 源码', 'View TSX')}</span>
              </button>
            </div>
          </div>
        </PixDialog>
      )}

      {progressOpen && jobState && (
        <AdaptProgressDialog
          job={jobState}
          elapsedMs={displayElapsedMs}
          sourceLabel={jobSourceLabel}
          draft={draft}
          edited={edited}
          approved={approved}
          installing={installing}
          cancelling={cancelling}
          installError={adaptError}
          models={models}
          onChangeTsx={updateDraftTsx}
          onToggleApproved={setApproved}
          onInstall={() => void installDraft()}
          onCancel={() => void cancelAdapt()}
          onRetry={modelKey => void startAdapt(lastLaunchRef.current, modelKey)}
          onClose={() => setProgressOpen(false)}
        />
      )}
    </div>
  )
}
