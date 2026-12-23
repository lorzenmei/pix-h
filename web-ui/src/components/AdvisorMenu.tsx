import { useEffect, useRef, useState } from 'react'
import { ChevronDown, GraduationCap, Search } from 'lucide-react'
import type { AdvisorMode, AdvisorScope, AdvisorSettings } from '../api/advisor'
import type { PickerModel } from './composerModelPickerData'
import { tr, useLanguage } from '../i18n'
import './AdvisorMenu.css'

const MODES: { mode: AdvisorMode; label: string; labelEn: string; hint: string; hintEn: string }[] = [
  { mode: 'off', label: '关闭', labelEn: 'Off', hint: '不启用顾问', hintEn: 'Advisor disabled' },
  { mode: 'on_demand', label: '按需咨询', labelEn: 'On demand', hint: '推荐：主模型只在关键节点主动问诊', hintEn: 'Recommended: the main model asks only at key checkpoints' },
  { mode: 'periodic', label: '定期审阅', labelEn: 'Periodic', hint: '进阶：每 N 个工具步固定巡检，token 消耗更高', hintEn: 'Advanced: fixed review every N tool steps, higher token cost' },
]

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
  onChange,
}: {
  settings: AdvisorSettings
  models: readonly PickerModel[]
  currentModel: PickerModel | null
  projects: readonly { path: string; name: string }[]
  project: string
  onChange: (patch: Partial<AdvisorSettings>) => Promise<void>
}) {
  useLanguage()
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [modelOpen, setModelOpen] = useState(false)
  const [modelQuery, setModelQuery] = useState('')
  const rootRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (!open) return
    const onPointer = (event: PointerEvent) => {
      if (event.target instanceof Node && !rootRef.current?.contains(event.target)) setOpen(false)
    }
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { event.preventDefault(); setOpen(false) }
    }
    document.addEventListener('pointerdown', onPointer, true)
    window.addEventListener('keydown', onKey, true)
    return () => {
      document.removeEventListener('pointerdown', onPointer, true)
      window.removeEventListener('keydown', onKey, true)
    }
  }, [open])

  useEffect(() => {
    if (!open) { setModelOpen(false); setModelQuery('') }
  }, [open])

  async function update(patch: Partial<AdvisorSettings>) {
    setBusy(true)
    setError('')
    try {
      await onChange(patch)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const activeModel = settings.provider && settings.model
    ? `${settings.provider}/${settings.model}`
    : ''
  const modelKnown = !activeModel || models.some(model => `${model.provider}/${model.id}` === activeModel)
  const selectedModel = models.find(model => `${model.provider}/${model.id}` === activeModel)
  const selectedLabel = activeModel
    ? (selectedModel ? `${selectedModel.name || selectedModel.id} · ${selectedModel.provider}` : activeModel)
    : tr('自动选择旗舰模型', 'Auto (flagship)')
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
  const inScope = scope === 'all' || selectedProjects.has(currentProject)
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
      className="dsw-icon-btn advisor-btn"
      data-advisor-mode={effectiveMode}
      aria-label={title}
      aria-haspopup="dialog"
      aria-expanded={open}
      title={title}
      onClick={() => { setError(''); setOpen(value => !value) }}
    >
      <GraduationCap size={15} aria-hidden="true" />
      {effectiveMode === 'periodic' && <span className="advisor-badge" aria-hidden="true">{tr('巡', 'P')}</span>}
    </button>
    {open && <div className="advisor-pop" role="dialog" aria-label={tr('顾问模式设置', 'Advisor settings')}>
      <div className="advisor-pop-head">
        <span>{tr('顾问模式', 'Advisor mode')}</span>
        <span className="advisor-pop-sub">{tr('只读审阅，不执行工具', 'Read-only review, no tools')}</span>
      </div>
      <div className="advisor-modes">
        {MODES.map(item => <button
          key={item.mode}
          type="button"
          className="advisor-mode"
          data-mode={item.mode}
          data-active={settings.mode === item.mode}
          disabled={busy}
          title={tr(item.hint, item.hintEn)}
          onClick={() => void update({ mode: item.mode })}
        >
          {tr(item.label, item.labelEn)}
        </button>)}
      </div>
      <div className="advisor-field">
        <span>{tr('顾问模型', 'Advisor model')}</span>
        <div className="advisor-model-picker">
          <button
            type="button"
            className="advisor-model-trigger"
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
                onKeyDown={event => {
                  if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); setModelOpen(false) }
                }}
              />
            </div>
            <div className="advisor-model-list" role="listbox" aria-label={tr('顾问模型列表', 'Advisor models')}>
              <button
                type="button"
                role="option"
                aria-selected={!activeModel}
                className="advisor-model-option advisor-model-auto"
                data-active={!activeModel}
                onClick={() => chooseModel(null)}
              >
                {tr('自动选择旗舰模型', 'Auto (flagship)')}
              </button>
              {!modelKnown && activeModel && <button
                type="button"
                role="option"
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
                  role="option"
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
      <div className="advisor-field">
        <span>{tr('生效范围', 'Scope')}</span>
        <div className="advisor-scope">
          <button type="button" className="advisor-scope-btn" data-active={scope === 'all'}
            disabled={busy} onClick={() => chooseScope('all')}>{tr('全部对话', 'All chats')}</button>
          <button type="button" className="advisor-scope-btn" data-active={scope === 'selected'}
            disabled={busy} onClick={() => chooseScope('selected')}>{tr('仅选中工程', 'Selected projects')}</button>
        </div>
      </div>
      {scope === 'selected' && <div className="advisor-projects">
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
      {settings.mode === 'periodic' && <label className="advisor-field">
        <span>{tr('审阅间隔', 'Review interval')}</span>
        <select
          className="dsw-input"
          value={settings.interval}
          disabled={busy}
          onChange={event => void update({ interval: Number(event.target.value) })}
        >
          {Array.from(new Set([5, 10, 20, 30, 50, settings.interval])).sort((a, b) => a - b)
            .map(value => <option key={value} value={value}>{tr(`每 ${value} 步`, `Every ${value} steps`)}</option>)}
        </select>
      </label>}
      <p className="advisor-hint">
        {settings.mode === 'on_demand'
          ? tr('推荐：启动任务后首次自动总览一次，之后由主模型在摸底后、受阻时、换路线前、交付前按需调用。', 'Recommended: one automatic kickoff overview after the task starts, then the main model asks only at key checkpoints.')
          : settings.mode === 'periodic'
            ? tr('运行时自动巡检；顾问不持有工具，只在发现问题时注入一段短评。', 'The runtime reviews automatically; the advisor holds no tools and only injects a short note when needed.')
            : tr('开启后，主模型继续持有全部工具，顾问只读取对话快照。', 'When enabled, the main model keeps all tools; the advisor only reads a conversation snapshot.')}
      </p>
      {error && <p className="advisor-error" role="alert">{error}</p>}
    </div>}
  </div>
}
