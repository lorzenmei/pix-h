import { Brain, Check, ChevronDown, ChevronUp, Images, Search, Star, Zap } from 'lucide-react'
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent } from 'react'
import { tr } from '../i18n'
import {
  modelKey, pickerModalities, pickerModelGroups, sameModel,
  type ComposerModelPickerProps, type PickerModality, type PickerModel,
} from './composerModelPickerData'
import './ComposerModelPicker.css'

export type { ComposerModelPickerProps, PickerModality, PickerModalitySettings, PickerModel } from './composerModelPickerData'

const modalityLabel = (modality: PickerModality) => ({
  image: tr('图片', 'Image'), pdf: 'PDF', audio: tr('音频', 'Audio'), video: tr('视频', 'Video'),
})[modality]

export function ComposerModelPicker(props: ComposerModelPickerProps) {
  const { models, currentModel, thinkingLevel, thinkingLevels, defaultModel, onSetDefaultModel,
    secondaryDefaultModel, onSetSecondaryDefaultModel, boost, multimodalDefaults, onSetMultimodalDefault,
    asrProviders = [], onVerifyAsr } = props
  const root = useRef<HTMLDivElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const search = useRef<HTMLInputElement>(null)
  const panel = useRef<HTMLDivElement>(null)
  const pending = useRef(false)
  const previousRequest = useRef(props.openRequest)
  const previousConversation = useRef(props.conversationKey)
  const id = useId()
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [expandedStar, setExpandedStar] = useState<string>()
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [asrProvider, setAsrProvider] = useState('')
  const [asrResult, setAsrResult] = useState('')
  const [position, setPosition] = useState<CSSProperties>()
  const groups = useMemo(() => pickerModelGroups(models, currentModel, query), [models, currentModel, query])
  const hasModels = models.length > 0 || !!currentModel
  const levels = [...new Set(thinkingLevels.filter(Boolean))]
  const activeLevel = levels.includes(thinkingLevel) ? thinkingLevel : ''
  const configuredModalities = pickerModalities.filter(modality => multimodalDefaults?.[modality])
  const selectModel = tr('选择模型', 'Select model')
  const searchModels = tr('搜索模型', 'Search models')
  const thinking = tr('思考级别', 'Thinking level')
  const primaryLabel = tr('主默认', 'Primary default')
  const secondaryLabel = tr('备用默认', 'Fallback default')
  const setPrimary = defaultModel !== undefined ? onSetDefaultModel : undefined
  const setSecondary = secondaryDefaultModel !== undefined ? onSetSecondaryDefaultModel : undefined
  const label = currentModel?.id ? [currentModel.id, currentModel.provider].filter(Boolean).join(' · ') : selectModel
  const triggerLabel = [label, activeLevel && activeLevel !== 'off' ? activeLevel : '', boost?.enabled ? 'Boost' : ''].filter(Boolean).join(' · ')

  function show() {
    setError('')
    setAsrResult('')
    setQuery('')
    setExpandedStar(undefined)
    setOpen(true)
  }

  function dismiss(restore: boolean) {
    if (restore) trigger.current?.focus({ preventScroll: true })
    setOpen(false)
  }

  useLayoutEffect(() => {
    if (props.conversationKey === previousConversation.current) return
    previousConversation.current = props.conversationKey
    if (root.current?.contains(document.activeElement) && open) dismiss(true)
    else setOpen(false)
  }, [props.conversationKey, open])

  useLayoutEffect(() => {
    if (props.openRequest === previousRequest.current) return
    previousRequest.current = props.openRequest
    if (props.openRequest !== undefined) {
      if (open) search.current?.focus()
      else show()
    }
  }, [props.openRequest, open])

  useLayoutEffect(() => {
    if (!open) return
    function place() {
      const rect = trigger.current?.getBoundingClientRect()
      if (!rect) return
      const viewport = document.documentElement
      const topRoom = rect.top
      const bottomRoom = viewport.clientHeight - rect.bottom
      const above = topRoom >= 304 || topRoom >= bottomRoom
      const width = Math.min(340, Math.max(0, viewport.clientWidth - 16))
      setPosition({ width, left: Math.min(Math.max(8, rect.left), viewport.clientWidth - width - 8),
        ...(above ? { bottom: viewport.clientHeight - rect.top + 6 } : { top: rect.bottom + 6 }),
        maxHeight: Math.max(0, Math.min(432, (above ? topRoom : bottomRoom) - 14)),
      })
    }
    place()
    search.current?.focus({ preventScroll: true })
    window.addEventListener('resize', place)
    return () => window.removeEventListener('resize', place)
  }, [open])

  useEffect(() => {
    if (!open) return
    function outside(event: PointerEvent) {
      if (event.target instanceof Node && !root.current?.contains(event.target)) setOpen(false)
    }
    document.addEventListener('pointerdown', outside, true)
    return () => document.removeEventListener('pointerdown', outside, true)
  }, [open])

  async function save(write: () => void | Promise<void>) {
    if (pending.current) return
    pending.current = true
    setSaving(true)
    setError('')
    try { await write() }
    catch { setError(tr('无法保存模型设置，请重试。', 'Could not save model settings. Try again.')) }
    finally { pending.current = false; setSaving(false) }
  }

  function choose(model: PickerModel) {
    if (!sameModel(model, currentModel)) props.onSelectModel(model.provider, model.id)
    dismiss(true)
  }

  function navigate(event: KeyboardEvent<HTMLDivElement>) {
    if (event.nativeEvent.isComposing) return
    if (!open && event.target === trigger.current && ['ArrowDown', 'ArrowUp'].includes(event.key)) {
      event.preventDefault()
      show()
      return
    }
    if (!open) return
    if (event.key === 'Escape') {
      event.preventDefault()
      event.stopPropagation()
      dismiss(true)
      return
    }
    const fromSearch = event.target === search.current
    const target = event.target instanceof HTMLElement ? event.target : null
    const column = target?.dataset.modelColumn
    if (fromSearch && event.key === 'Enter') {
      event.preventDefault()
      if (query.trim()) {
        const first = groups[0]?.[1][0]
        if (first) choose(first)
      }
      return
    }
    if (!fromSearch && !column) return
    const arrows = ['ArrowDown', 'ArrowUp', ...(fromSearch ? [] : ['Home', 'End'])]
    if (!arrows.includes(event.key)) return
    event.preventDefault()
    const buttons = [...(panel.current?.querySelectorAll<HTMLButtonElement>('[data-model-column]') ?? [])]
      .filter(button => button.dataset.modelColumn === (column ?? 'choose'))
    const index = buttons.findIndex(button => button === target)
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1
      : event.key === 'ArrowDown' ? Math.min(buttons.length - 1, index + 1)
      : index === -1 ? buttons.length - 1 : index - 1
    if (next === -1 && index === 0) search.current?.focus()
    else buttons[next]?.focus()
  }

  return <div className="pix-model-picker" ref={root} onKeyDown={navigate}
    onBlur={event => { if (event.relatedTarget instanceof Node && !event.currentTarget.contains(event.relatedTarget)) dismiss(false) }}>
    <button type="button" ref={trigger} className="pix-model-trigger composer-model-select"
      title={triggerLabel} aria-label={currentModel?.id ? `${selectModel}: ${triggerLabel}` : triggerLabel}
      aria-haspopup="dialog" aria-expanded={open} aria-controls={open ? id : undefined}
      onClick={() => open ? dismiss(false) : show()}>
      <span>{label}</span>
      {activeLevel && activeLevel !== 'off' && <small>{activeLevel}</small>}
      {boost?.enabled && <Zap size={12} className="pix-model-accent" aria-label="Boost" />}
      <ChevronUp size={13} aria-hidden="true" />
    </button>
    {open && <div id={id} ref={panel} className="pix-model-popup" style={position} role="dialog" aria-label={`${selectModel} · ${thinking}`}>
      <div className="pix-model-search">
        <Search size={15} aria-hidden="true" />
        <input ref={search} type="search" placeholder={`${searchModels}`} aria-label={searchModels}
          value={query} onChange={event => { setQuery(event.target.value); setExpandedStar(undefined) }} autoComplete="off" />
      </div>
      {error && <p className="pix-model-error" role="alert">{error}</p>}
      <div className="pix-model-scroll">
        {(levels.length > 1 || boost || configuredModalities.length > 0) && <div className="pix-model-tools">
          {levels.length > 1 && <details>
            <summary className="pix-model-tool"><Brain size={15} aria-hidden="true" />{thinking}
              <small>{activeLevel}</small><ChevronDown size={13} className="pix-model-disclosure" aria-hidden="true" />
            </summary>
            <div className="pix-model-levels" role="radiogroup" aria-label={thinking}>
              {levels.map(level => <label key={level}>
                <input type="radio" name={`${id}-level`} value={level} checked={activeLevel === level}
                  onChange={() => props.onSelectThinking(level)} />{level}
              </label>)}
            </div>
          </details>}
          {boost && <button type="button" className="pix-model-tool" role="switch" aria-checked={boost.enabled} aria-disabled={saving}
            title={tr('在支持的接入点请求优先处理，可能产生额外费用。', 'Requests priority processing on supported endpoints and may cost extra.')}
            onClick={() => void save(() => boost.onToggle(!boost.enabled))}>
            <Zap size={15} aria-hidden="true" />GPT Boost<span className="pix-model-switch" aria-hidden="true" />
          </button>}
          {configuredModalities.length > 0 && <details>
            <summary className="pix-model-tool"><Images size={15} aria-hidden="true" />{tr('多模态默认模型', 'Multimodal defaults')}
              <ChevronDown size={13} className="pix-model-disclosure" aria-hidden="true" />
            </summary>
            <div className="pix-model-modalities">
              {configuredModalities.map(modality => {
                const entry = multimodalDefaults?.[modality]
                if (!entry) return null
                const selected = entry.model ? modelKey(entry.model) : ''
                const candidates = new Map(entry.models.map(model => [modelKey(model), model]))
                return <fieldset key={modality}>
                  <legend>{modalityLabel(modality)}</legend>
                  <select aria-label={`${modalityLabel(modality)} · ${tr('默认模型', 'Default model')}`} value={selected}
                    disabled={!onSetMultimodalDefault} aria-disabled={saving || !onSetMultimodalDefault}
                    onChange={event => {
                      const row = candidates.get(event.target.value)
                      const model = row ? { provider: row.provider, id: row.id } : null
                      if (onSetMultimodalDefault) void save(() => onSetMultimodalDefault(modality, { model }))
                    }}>
                    <option value="">{tr('自动', 'Auto')}</option>
                    {entry.model && !candidates.has(selected) && <option value={selected} disabled>{entry.model.id} ({entry.model.provider})</option>}
                    {[...candidates].map(([key, model]) => <option key={key} value={key}>{model.name || model.id} ({model.provider})</option>)}
                  </select>
                  {modality === 'audio' && !!asrProviders.length && onVerifyAsr && <div className="pix-model-asr">
                    <label>{tr('专用转写服务商', 'Transcription provider')}
                      <select value={asrProviders.includes(asrProvider) ? asrProvider : ''} disabled={saving}
                        onChange={event => { setAsrProvider(event.target.value); setAsrResult('') }}>
                        <option value="">{tr('选择服务商', 'Choose provider')}</option>
                        {asrProviders.map(provider => <option key={provider}>{provider}</option>)}
                      </select>
                    </label>
                    <button type="button" className="dsw-ghost-sm" disabled={saving || !asrProviders.includes(asrProvider)}
                      title={tr('仅查询模型目录，不会上传音频', 'Checks model metadata only; no audio is sent')}
                      onClick={() => void save(async () => {
                        const count = await onVerifyAsr(asrProvider).catch(() => -1)
                        setAsrResult(count > 0 ? tr(`找到 ${count} 个转写模型，请在音频默认模型中选择。`, `Found ${count} transcription models. Select one above.`)
                          : count === 0 ? tr('模型目录未声明支持专用转写。', 'The catalog did not declare any dedicated transcription models.')
                          : tr('转写模型目录验证失败，请检查接入点和凭据。', 'Could not verify the transcription catalog. Check the endpoint and credentials.'))
                      })}>{tr('检查转写模型', 'Check transcription models')}</button>
                    {asrResult && <small role="status">{asrResult}</small>}
                  </div>}
                  {entry.thinkingLevels.length > 0 && <select aria-label={`${modalityLabel(modality)} · ${thinking}`}
                    value={entry.thinkingLevel} disabled={!onSetMultimodalDefault} aria-disabled={saving || !onSetMultimodalDefault}
                    onChange={event => {
                      const level = event.target.value
                      if (onSetMultimodalDefault) void save(() => onSetMultimodalDefault(modality, { thinkingLevel: level }))
                    }}>
                    {entry.thinkingLevels.map(level => <option key={level} value={level}>{level}</option>)}
                  </select>}
                </fieldset>
              })}
            </div>
          </details>}
        </div>}
        {!groups.length && <p className="pix-model-empty" role="status">{hasModels
          ? tr('没有匹配的模型。', 'No matching models.') : tr('暂无可用模型。', 'No models available.')}</p>}
        {groups.map(([provider, items], groupIndex) => <section key={provider} aria-label={provider} className="pix-model-group">
          <h3>{provider}</h3>
          {items.map((model, modelIndex) => {
            const key = modelKey(model)
            const modelRef = { provider, id: model.id }
            const actionsId = `${id}-defaults-${groupIndex}-${modelIndex}`
            const selected = sameModel(currentModel, model)
            const primary = sameModel(defaultModel, model)
            const secondary = sameModel(secondaryDefaultModel, model)
            const name = model.name || model.id
            const status = primary ? primaryLabel : secondary ? secondaryLabel : ''
            const starLabel = [`${tr('模型默认设置', 'Model defaults')}: ${name} (${provider})`, status].filter(Boolean).join(' · ')
            const expanded = expandedStar === key
            return <div key={key}>
              <div className="pix-model-row" data-selected={selected || undefined}>
                {setPrimary || setSecondary ? <button type="button" className="pix-model-star"
                  data-model-column="star" aria-expanded={expanded} aria-controls={expanded ? actionsId : undefined}
                  aria-label={starLabel} title={starLabel}
                  onClick={() => setExpandedStar(expanded ? undefined : key)}>
                  <StarIcon level={primary ? 'full' : secondary ? 'half' : 'outline'} />
                </button> : (defaultModel || secondaryDefaultModel) && <span className="pix-model-star" title={status || undefined}>
                  {status && <><span className="pix-model-sr-only">{status}</span><StarIcon level={primary ? 'full' : 'half'} /></>}
                </span>}
                <button type="button" className="pix-model-option" data-model-column="choose" aria-current={selected || undefined}
                  title={`${model.id} (${provider})`} onClick={() => choose(model)}>
                  <span>{name}</span>{selected && <Check size={15} aria-hidden="true" />}
                </button>
              </div>
              {expanded && (setPrimary || setSecondary) && <div id={actionsId} className="pix-model-star-actions" role="group" aria-label={starLabel}>
                {setPrimary && <button type="button" aria-pressed={primary} aria-disabled={saving}
                  onClick={() => void save(() => setPrimary(primary ? null : modelRef))}>
                  <StarIcon level="full" />{primaryLabel}
                </button>}
                {setSecondary && <button type="button" aria-pressed={secondary} aria-disabled={saving}
                  onClick={() => void save(() => setSecondary(secondary ? null : modelRef))}>
                  <StarIcon level="half" />{secondaryLabel}
                </button>}
              </div>}
            </div>
          })}
        </section>)}
      </div>
      {groups.length > 0 && (setPrimary || setSecondary) && <div className="pix-model-footer">
        {tr('选择模型 · 点击星标设置默认', 'Choose a model · Click a star to set defaults')}
      </div>}
    </div>}
  </div>
}

function StarIcon({ level }: { level: 'outline' | 'half' | 'full' }) {
  const clip = useId()
  if (level !== 'half') return <Star size={15} fill={level === 'full' ? 'currentColor' : 'none'}
    data-star={level} aria-hidden="true" />
  const points = '12,2 15,8.5 22,9.5 17,14.5 18.2,22 12,18.5 5.8,22 7,14.5 2,9.5 9,8.5'
  return <svg width="15" height="15" viewBox="0 0 24 24" data-star="half" aria-hidden="true">
    <defs><clipPath id={clip}><rect width="12" height="24" /></clipPath></defs>
    <polygon points={points} fill="currentColor" clipPath={`url(#${clip})`} />
    <polygon points={points} fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round" />
  </svg>
}
