import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from 'react'
import { ChevronDown, GraduationCap, Search } from 'lucide-react'
import type { AdvisorMode, AdvisorScope, AdvisorSettings } from '../api/advisor'
import type { PickerModel } from './composerModelPickerData'
import { tr, useLanguage } from '../i18n'
import './AdvisorMenu.css'

const MODES: { mode: AdvisorMode; label: string; labelEn: string; hint: string; hintEn: string }[] = [
  { mode: 'off', label: '关闭', labelEn: 'Off', hint: '不启用顾问', hintEn: 'Advisor disabled' },
  { mode: 'on_demand', label: '按需咨询', labelEn: 'On demand', hint: '任务启动时自动总览，之后由主模型在关键节点按需咨询。', hintEn: 'An automatic kickoff review, then the main model asks for advice as needed.' },
  { mode: 'periodic', label: '定期审阅', labelEn: 'Periodic', hint: '按工具轮次定期审阅，同一轮调用多个工具也只算一轮。', hintEn: 'Reviews count tool rounds, not individual tool calls. Multiple calls in one round count once.' },
  {
    mode: 'guided', label: '智能指挥', labelEn: 'Guided',
    hint: '只读顾问在启动时先规划，由单个执行模型操作。顾问核验关键结果，连续失败时依据证据纠错，交付前最终验收。',
    hintEn: 'A read-only advisor plans first. One model executes. The advisor verifies key results, uses evidence to correct repeated failures and reviews the work before delivery.',
  },
]

const STRATEGIES = {
  economy: { label: '经济', labelEn: 'Economy', calls: 3, tokens: 15000 },
  balanced: { label: '均衡', labelEn: 'Balanced', calls: 8, tokens: 100000 },
  strict: { label: '严格', labelEn: 'Strict', calls: 15, tokens: 300000 },
}

function modeLabel(mode: AdvisorMode): string {
  const found = MODES.find(item => item.mode === mode) || MODES[0]
  return tr(found.label, found.labelEn)
}

export function AdvisorMenu({
  settings,
  models,
  currentModel,
  projects,
  project,
  sessionFile,
  overridden,
  onOverride,
  onChange,
}: {
  settings: AdvisorSettings
  models: readonly PickerModel[]
  currentModel: PickerModel | null
  projects: readonly { path: string; name: string }[]
  project: string
  sessionFile: string
  overridden: boolean
  onOverride: (enabled: boolean) => Promise<void>
  onChange: (patch: Partial<AdvisorSettings>) => Promise<void>
}) {
  useLanguage()
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [modelOpen, setModelOpen] = useState(false)
  const [modelQuery, setModelQuery] = useState('')
  const rootRef = useRef<HTMLDivElement | null>(null)

  const triggerRef = useRef<HTMLButtonElement>(null)
  const modelRef = useRef<HTMLButtonElement>(null)
  const [position, setPosition] = useState<CSSProperties>()

  useLayoutEffect(() => {
    if (!open) return
    function place() {
      const rect = triggerRef.current?.getBoundingClientRect()
      if (!rect) return
      const { clientWidth, clientHeight } = document.documentElement
      const above = rect.top >= clientHeight - rect.bottom
      const width = Math.min(380, clientWidth - 16)
      setPosition({
        width, left: Math.max(8, Math.min(rect.right, clientWidth - 8) - width),
        ...(above ? { bottom: clientHeight - rect.top + 6 } : { top: rect.bottom + 6 }),
        maxHeight: Math.max(0, (above ? rect.top : clientHeight - rect.bottom) - 14),
      })
    }
    place()
    window.addEventListener('resize', place)
    return () => window.removeEventListener('resize', place)
  }, [open])

  useEffect(() => {
    if (!open) return
    const onPointer = (event: PointerEvent) => {
      if (event.target instanceof Node && !rootRef.current?.contains(event.target)) setOpen(false)
    }
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.isComposing) return
      event.preventDefault()
      event.stopPropagation()
      if (modelOpen) {
        setModelOpen(false)
        modelRef.current?.focus()
      } else {
        setOpen(false)
        triggerRef.current?.focus()
      }
    }
    document.addEventListener('pointerdown', onPointer, true)
    window.addEventListener('keydown', onKey, true)
    return () => {
      document.removeEventListener('pointerdown', onPointer, true)
      window.removeEventListener('keydown', onKey, true)
    }
  }, [open, modelOpen])

  useEffect(() => {
    if (!open) { setModelOpen(false); setModelQuery('') }
  }, [open])

  function update(patch: Partial<AdvisorSettings>) {
    return save(() => onChange(patch))
  }

  async function save(action: () => Promise<void>) {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      await action()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const activeModel = settings.provider && settings.model
    ? `${settings.provider}/${settings.model}`
    : ''
  const crossProvider = !!activeModel && !!currentModel?.provider && currentModel.provider !== settings.provider
  const modelKnown = !activeModel || models.some(model => `${model.provider}/${model.id}` === activeModel)
  const selectedModel = models.find(model => `${model.provider}/${model.id}` === activeModel)
  const selectedLabel = activeModel
    ? (selectedModel ? `${selectedModel.name || selectedModel.id} · ${selectedModel.provider}` : activeModel)
    : tr('自动选择', 'Auto')
  const query = modelQuery.trim().toLocaleLowerCase()
  const filteredModels = models.filter(model => {
    if (!model.provider || !model.id) return false
    if (!query) return true
    return `${model.name || ''} ${model.id} ${model.provider}`.toLocaleLowerCase().includes(query)
  })
  const scope: AdvisorScope = settings.scope === 'selected' ? 'selected' : 'all'
  const selectedProjects = new Set(settings.projects || [])
  const projectOptions = projects.filter(item => item.path && item.path !== '__projectless__')
  const currentProject = project || '__projectless__'
  const inScope = overridden || scope === 'all' || selectedProjects.has(currentProject)
  const modeInfo = MODES.find(item => item.mode === settings.mode) || MODES[0]
  const effectiveMode = inScope ? settings.mode : 'off'

  function chooseModel(model: PickerModel | null) {
    setModelOpen(false)
    setModelQuery('')
    void update(model
      ? { provider: model.provider, model: model.id }
      : { provider: '', model: '' })
  }

  function chooseScope(scope: AdvisorScope) {
    if (scope === 'selected' && (settings.projects || []).length === 0) {
      const initial = project || '__projectless__'
      void update({ scope, projects: [initial] })
      return
    }
    void update({ scope })
  }

  function toggleProject(path: string, checked: boolean) {
    const next = new Set(settings.projects || [])
    if (checked) next.add(path); else next.delete(path)
    void update({ scope: 'selected', projects: [...next] })
  }

  const title = tr(
    `顾问模式 · ${modeLabel(effectiveMode)}${inScope ? '' : '（当前工程未勾选）'}（点击设置）`,
    `Advisor · ${modeLabel(effectiveMode)}${inScope ? '' : ' (current project not selected)'} (click to configure)`,
  )

  return <div className="advisor-wrap" ref={rootRef}>
    <button
      type="button"
      ref={triggerRef}
      className="dsw-icon-btn advisor-btn"
      data-advisor-mode={effectiveMode}
      aria-label={title}
      aria-haspopup="dialog"
      aria-expanded={open}
      title={title}
      onClick={() => { setError(''); setOpen(value => !value) }}
    >
      <GraduationCap size={15} aria-hidden="true" />
      {effectiveMode === 'guided' && <span className="advisor-badge" aria-hidden="true">{tr('导', 'G')}</span>}
      {effectiveMode === 'periodic' && <span className="advisor-badge" aria-hidden="true">{tr('巡', 'P')}</span>}
    </button>
    {open && <div className="advisor-pop" style={position} role="dialog" aria-label={tr('顾问模式设置', 'Advisor settings')}>
      <div className="advisor-pop-head">
        <span>{tr('顾问模式', 'Advisor mode')}</span>
        <span className="advisor-pop-sub">{tr('只读审阅，不执行工具', 'Read-only review, no tools')}</span>
      </div>
      <div className="advisor-layer">
        <span>{overridden ? tr('正在编辑：当前对话', 'Editing: this chat') : tr('正在编辑：全局设置', 'Editing: global settings')}</span>
        <button type="button" className="advisor-override" disabled={!sessionFile || busy}
          onClick={() => void save(() => onOverride(!overridden))}>
          {overridden ? tr('清除覆写，恢复全局', 'Clear override') : tr('覆写当前对话', 'Override this chat')}
        </button>
      </div>
      {!sessionFile && <p className="advisor-hint">{tr('创建对话后可单独设置。', 'Start a chat to override its settings.')}</p>}
      <div className="advisor-modes">
        {MODES.map(item => <button
          key={item.mode}
          type="button"
          className="advisor-mode"
          data-mode={item.mode}
          aria-pressed={settings.mode === item.mode}
          data-active={settings.mode === item.mode}
          disabled={busy}
          title={tr(item.hint, item.hintEn)}
          onClick={() => void update({ mode: item.mode })}
        >
          {tr(item.label, item.labelEn)}
        </button>)}
      </div>
      <p className="advisor-hint">{tr(modeInfo.hint, modeInfo.hintEn)}</p>
      {settings.mode === 'periodic' && <label className="advisor-field">
        <span>{tr('审阅间隔', 'Review interval')}</span>
        <select
          className="dsw-input"
          value={settings.interval}
          disabled={busy}
          onChange={event => void update({ interval: Number(event.target.value) })}
        >
          {Array.from(new Set([5, 10, 20, 30, 50, settings.interval])).sort((a, b) => a - b)
            .map(value => <option key={value} value={value}>{tr(`每 ${value} 个工具轮次`, `Every ${value} tool rounds`)}</option>)}
        </select>
      </label>}
      {settings.mode === 'guided' && <GuidedBudget
        key={`${sessionFile}:${overridden}:${settings.maxCalls || 0}:${settings.maxTokens || 0}`}
        settings={settings} busy={busy} update={update}
      />}
      <div className="advisor-field">
        <span>{tr('顾问模型', 'Advisor model')}</span>
        <div className="advisor-model-picker">
          <button
            type="button"
            ref={modelRef}
            className="advisor-model-trigger"
            aria-label={tr(`顾问模型：${selectedLabel}`, `Advisor model: ${selectedLabel}`)}
            aria-haspopup="listbox"
            aria-expanded={modelOpen}
            disabled={busy}
            onClick={() => { setError(''); setModelOpen(value => !value) }}
          >
            <span className="advisor-model-trigger-text">{selectedLabel}</span>
            <ChevronDown size={13} className="advisor-model-chevron" aria-hidden="true" />
          </button>
          {modelOpen && <div className="advisor-model-pop">
            <div className="advisor-model-search">
              <Search size={13} aria-hidden="true" />
              <input
                className="dsw-input"
                autoFocus
                value={modelQuery}
                placeholder={tr('搜索模型名称 / 供应商', 'Search model or provider')}
                aria-label={tr('搜索顾问模型', 'Search advisor models')}
                onChange={event => setModelQuery(event.target.value)}
              />
            </div>
            <div className="advisor-model-list" role="listbox" aria-label={tr('顾问模型列表', 'Advisor models')}>
              <button
                type="button"
                role="option" disabled={busy}
                aria-selected={!activeModel}
                className="advisor-model-option advisor-model-auto"
                data-active={!activeModel}
                onClick={() => chooseModel(null)}
              >
                {tr('自动选择', 'Auto')}
              </button>
              {!modelKnown && activeModel && <button
                type="button"
                role="option" disabled={busy}
                aria-selected
                className="advisor-model-option"
                data-active="true"
                onClick={() => setModelOpen(false)}
              >
                {activeModel} · {tr('当前设置', 'saved')}
              </button>}
              {filteredModels.map(model => {
                const key = `${model.provider}/${model.id}`
                const main = currentModel && model.provider === currentModel.provider && model.id === currentModel.id
                return <button
                  key={key}
                  type="button"
                  role="option" disabled={busy}
                  aria-selected={key === activeModel}
                  className="advisor-model-option"
                  data-active={key === activeModel}
                  onClick={() => chooseModel(model)}
                >
                  <span className="advisor-model-name">{model.name || model.id}</span>
                  <span className="advisor-model-provider">{model.provider}{main ? tr(' · 主模型', ' · main') : ''}</span>
                </button>
              })}
              {!filteredModels.length && <div className="advisor-model-empty">
                {tr('没有匹配的模型', 'No matching model')}
              </div>}
            </div>
          </div>}
        </div>
      </div>
      {!activeModel && <p className="advisor-hint">{tr('自动选择不保证顾问比主模型更聪明。', 'Auto selection does not guarantee a more capable model.')}</p>}
      {settings.mode !== 'off' && crossProvider && settings.allowCrossProvider !== true && <p className="advisor-hint" role="status">
        {tr('所选顾问与主模型的供应商不同。请选择同一供应商，或明确授权跨供应商发送。',
          'The advisor and main model use different providers. Choose the same provider or explicitly allow cross-provider sharing.')}
      </p>}
      {settings.mode !== 'off' && <label className="advisor-consent">
        <input type="checkbox" checked={settings.allowCrossProvider === true} disabled={busy}
          onChange={event => void update({ allowCrossProvider: event.target.checked })} />
        <span>{tr('允许向其他供应商发送上下文', 'Allow sending context to other providers')}
          <span className="advisor-hint">{tr(
            '脱敏后的上下文仍可能包含代码。此授权适用于所有开启的顾问模式。',
            'Redacted context may still contain code. This permission applies to all enabled advisor modes.',
          )}</span>
        </span>
      </label>}
      {!overridden && <div className="advisor-field">
        <span>{tr('生效范围', 'Scope')}</span>
        <div className="advisor-scope">
          <button type="button" className="advisor-scope-btn" aria-pressed={scope === 'all'} data-active={scope === 'all'}
            disabled={busy} onClick={() => chooseScope('all')}>{tr('全部对话', 'All chats')}</button>
          <button type="button" className="advisor-scope-btn" aria-pressed={scope === 'selected'} data-active={scope === 'selected'}
            disabled={busy} onClick={() => chooseScope('selected')}>{tr('仅选中工程', 'Selected projects')}</button>
        </div>
      </div>}
      {!overridden && scope === 'selected' && <div className="advisor-projects">
        <div className="advisor-project-actions">
          <span>{tr('选择启用顾问的工程', 'Projects with advisor')}</span>
          <span>
            <button type="button" disabled={busy} onClick={() => void update({ scope: 'selected', projects: ['__projectless__', ...projectOptions.map(item => item.path)] })}>{tr('全选', 'All')}</button>
            <button type="button" disabled={busy} onClick={() => void update({ scope: 'selected', projects: [] })}>{tr('清空', 'Clear')}</button>
          </span>
        </div>
        <div className="advisor-project-list">
          <label className="advisor-project">
            <input type="checkbox" checked={selectedProjects.has('__projectless__')} disabled={busy}
              onChange={event => toggleProject('__projectless__', event.target.checked)} />
            <span className="advisor-project-name">{tr('普通对话（无工程）', 'General chat (no project)')}</span>
          </label>
          {projectOptions.map(item => <label className="advisor-project" key={item.path} title={item.path}>
            <input type="checkbox" checked={selectedProjects.has(item.path)} disabled={busy}
              onChange={event => toggleProject(item.path, event.target.checked)} />
            <span className="advisor-project-name">{item.name || item.path}</span>
            <span className="advisor-project-path">{item.path}</span>
          </label>)}
          {!projectOptions.length && <div className="advisor-model-empty">{tr('暂无工程', 'No projects')}</div>}
        </div>
        <p className="advisor-hint">{tr('仅勾选的工程和普通对话会调用顾问；未勾选时不启用。', 'The advisor runs only in checked projects/general chat.')}</p>
        {!(settings.projects || []).length && <p className="advisor-hint">{tr('未选择任何工程时，顾问不会启用。', 'No project selected, so the advisor stays off.')}</p>}
      </div>}
      {error && <p className="advisor-error" role="alert">{error}</p>}
    </div>}
  </div>
}

function GuidedBudget({ settings, busy, update }: {
  settings: AdvisorSettings
  busy: boolean
  update: (patch: Partial<AdvisorSettings>) => Promise<void>
}) {
  const strategy = settings.strategy || 'balanced'
  const preset = STRATEGIES[strategy]
  const calls = settings.maxCalls || preset.calls
  const tokens = settings.maxTokens || preset.tokens
  const [draftCalls, setDraftCalls] = useState(String(settings.maxCalls || ''))
  const [draftTokens, setDraftTokens] = useState(String(settings.maxTokens || ''))
  const maxCalls = Number(draftCalls)
  const maxTokens = Number(draftTokens)
  const valid = Number.isInteger(maxCalls) && maxCalls >= 0 && maxCalls <= 50 &&
    Number.isInteger(maxTokens) && (maxTokens === 0 || (maxTokens >= 1000 && maxTokens <= 1000000))
  const dirty = maxCalls !== (settings.maxCalls || 0) || maxTokens !== (settings.maxTokens || 0)

  return <div className="advisor-budget">
    <label className="advisor-field">
      <span>{tr('指挥风格', 'Guidance style')}</span>
      <select name="style" className="dsw-input" value={settings.style} disabled={busy}
        onChange={event => void update({ style: event.target.value as AdvisorSettings['style'] })}>
        <option value="autonomous">{tr('自主协作（推荐）', 'Autonomous collaboration (recommended)')}</option>
        <option value="supervised">{tr('严格指挥', 'Supervised execution')}</option>
      </select>
    </label>
    <p className="advisor-hint">{settings.style === 'autonomous'
      ? tr('阶段内可继续编辑已获授权的文件。重复受阻时可选择仅本轮由主模型接管。',
        'Continue editing approved files within a milestone. If stuck, choose a one-task handoff.')
      : tr('每次文件修改前由顾问检查。重复受阻时可重新规划或选择接管。',
        'Review each file modification. Replan or take over if progress stalls.')}</p>
    <label className="advisor-field">
      <span>{tr('顾问预算策略', 'Advisor budget strategy')}</span>
      <select name="strategy" className="dsw-input" value={strategy} disabled={busy}
        onChange={event => void update({ strategy: event.target.value as AdvisorSettings['strategy'] })}>
        {Object.entries(STRATEGIES).map(([id, item]) => <option key={id} value={id}>
          {tr(item.label, item.labelEn)} · {tr(`${item.calls} 次`, `${item.calls} calls`)} · {item.tokens} tokens
        </option>)}
      </select>
    </label>
    <form className="advisor-limits" onSubmit={event => {
      event.preventDefault()
      if (!busy && valid && dirty) void update({ maxCalls, maxTokens })
    }}>
      <label className="advisor-field">
        <span>{tr('调用次数', 'Calls')} (1–50)</span>
        <input className="dsw-input" type="number" name="maxCalls" min={0} max={50} disabled={busy}
          placeholder={String(preset.calls)} value={draftCalls} onChange={event => setDraftCalls(event.target.value)} />
      </label>
      <label className="advisor-field">
        <span>Tokens (1000–1000000)</span>
        <input className="dsw-input" type="number" name="maxTokens" min={0} max={1000000} disabled={busy}
          placeholder={String(preset.tokens)} value={draftTokens} onChange={event => setDraftTokens(event.target.value)} />
      </label>
      <p className="advisor-hint">{tr('留空或填 0 随策略', 'Blank or 0 uses preset')}</p>
      <button type="submit" disabled={busy || !valid || !dirty}>{tr('应用提醒', 'Apply thresholds')}</button>
      {!valid && <p role="alert" className="advisor-error">{tr('请输入范围内的整数或 0。', 'Enter integers in the ranges shown or 0.')}</p>}
    </form>
    <p className="advisor-hint">{tr(
      `提醒阈值：${calls} 次或累计 ${tokens} tokens。超额后仍会调用顾问完成当前任务，可能产生额外费用。`,
      `Reminder: ${calls} calls or ${tokens} total tokens. Reviews continue beyond these thresholds to finish the task and may cost extra.`,
    )}</p>
    <p className="advisor-hint">{tr(
      '顾问超时后可在原对话重试。无法核验时会标明原因，未经批准的写入不会执行。',
      'Retry in the same chat after a timeout. Unverified results are labeled; writes still require approval.',
    )}</p>
  </div>
}
