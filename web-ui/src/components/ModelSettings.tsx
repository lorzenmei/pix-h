import { useEffect, useRef, useState, type FormEvent } from 'react'
import { apiGet, apiPost, type ModelItem } from '../api/client'
import { tr } from '../i18n'
import './ModelSettings.css'

const modelsRoute = '/api/settings/models'
const pricingRoute = '/api/settings/pricing'
const fields = ['input', 'output', 'cacheRead', 'cacheWrite'] as const
type PriceField = typeof fields[number]
type Rates = Record<PriceField, number>
type Tokens = Partial<Rates & { reasoning: number }>
type CatalogModel = ModelItem & {name?: string}
type DisabledModels = {disabled_models: ModelItem[]}
type CatalogResponse = DisabledModels & {models: CatalogModel[]}
type PriceResponse = {currency: string; rows: ({model: string} & Partial<Rates>)[]}
type DraftRow = {rowId: number; model: string} & Record<PriceField, string>

export const modelSettingsKey = (model: ModelItem) => `${model.provider}/${model.id}`

export interface ModelSettingsProps {
  section: 'models' | 'pricing'
  /** Unfiltered get_available_models list; never pass the visible picker subset. */
  models: readonly CatalogModel[]
  currentModel: ModelItem | null
  onDisabledModelsChanged?: (models: ModelItem[]) => void
  /** Optional recent usage for this exact model. `reasoning`, if present, must not already be in `output`. */
  currentUsage?: {model: ModelItem; tokens: Tokens}
}

export function ModelSettings(props: ModelSettingsProps) {
  return props.section === 'models' ? <VisibilitySettings {...props} /> : <PricingSettings {...props} />
}

function useSettings<T>(url: string, receive: (data: T) => void) {
  const onReceive = useRef(receive)
  onReceive.current = receive
  const [load, setLoad] = useState<'loading' | 'error' | 'ready'>('loading')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let active = true
    setLoad('loading')
    apiGet<T>(url).then(data => {
      if (active) {
        onReceive.current(data)
        setLoad('ready')
      }
    }).catch(() => { if (active) setLoad('error') })
    return () => { active = false }
  }, [url, attempt])
  return {load, retry: () => setAttempt(n => n + 1)}
}

function LoadStatus({load, retry}: {load: 'loading' | 'error'; retry: () => void}) {
  if (load === 'loading') return <p role="status">{tr('正在加载', 'Loading')}</p>
  return <div className="dsw-row-gap" role="alert">
    {tr('无法加载设置。', 'Could not load settings.')}
    <button type="button" className="dsw-btn-secondary" onClick={retry}>{tr('重试', 'Retry')}</button>
  </div>
}

function VisibilitySettings({models, currentModel, onDisabledModelsChanged}: ModelSettingsProps) {
  const [catalog, setCatalog] = useState<CatalogModel[]>([])
  const [disabled, setDisabled] = useState(() => new Set<string>())
  const [changes, setChanges] = useState(() => new Map<string, ModelItem & {enabled: boolean}>())
  const [search, setSearch] = useState('')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<'saved' | 'error' | null>(null)
  const loading = useSettings<CatalogResponse>(modelsRoute, data => {
    setCatalog(data.models)
    setDisabled(new Set(data.disabled_models.map(modelSettingsKey)))
  })
  const byKey = new Map<string, CatalogModel>()
  for (const model of [...catalog, ...models, ...(currentModel ? [currentModel] : [])]) {
    const key = modelSettingsKey(model)
    if (model.provider && model.id) byKey.set(key, {...byKey.get(key), ...model})
  }
  const all = [...byKey.values()].sort((a, b) => modelSettingsKey(a).localeCompare(modelSettingsKey(b)))
  const query = search.trim().toLocaleLowerCase()
  const visible = all.filter(m => `${modelSettingsKey(m)} ${m.name ?? ''}`.toLocaleLowerCase().includes(query))
  const enabled = (m: ModelItem) => changes.get(modelSettingsKey(m))?.enabled ?? !disabled.has(modelSettingsKey(m))
  const currentKey = currentModel && modelSettingsKey(currentModel)

  function toggle(items: readonly ModelItem[], value?: boolean) {
    setResult(null)
    setChanges(previous => {
      const next = new Map(previous)
      for (const {provider, id} of items) {
        const key = modelSettingsKey({provider, id})
        const originallyEnabled = !disabled.has(key)
        const nextEnabled = value ?? !(previous.get(key)?.enabled ?? originallyEnabled)
        if (nextEnabled === originallyEnabled) next.delete(key)
        else next.set(key, {provider, id, enabled: nextEnabled})
      }
      return next
    })
  }

  async function save(event: FormEvent) {
    event.preventDefault()
    if (busy || !changes.size) return
    setBusy(true)
    setResult(null)
    let response: DisabledModels
    try {
      response = await apiPost<DisabledModels>(modelsRoute, {changes: [...changes.values()]})
    } catch {
      setResult('error')
      return
    } finally {
      setBusy(false)
    }
    setDisabled(new Set(response.disabled_models.map(modelSettingsKey)))
    setChanges(new Map())
    setResult('saved')
    onDisabledModelsChanged?.(response.disabled_models)
  }

  return <section className="dsw-surface-card model-settings">
    <h2 className="dsw-card-title">{tr('启用或禁用模型', 'Enable or disable models')}</h2>
    <p>{tr('禁用模型会将其从选择列表隐藏，不会删除配置。', 'Disabling a model hides it from the picker without deleting its configuration.')}</p>
    {loading.load !== 'ready' ? <LoadStatus load={loading.load} retry={loading.retry} /> : <form onSubmit={save}>
      <fieldset disabled={busy}>
        <div className="dsw-row-gap model-settings-actions">
          <input type="search" className="dsw-input" aria-label={tr('搜索模型', 'Search models')}
            placeholder={tr('搜索模型或 Provider', 'Search models or providers')}
            value={search} onChange={e => setSearch(e.target.value)} />
          <button type="button" className="dsw-btn-secondary" disabled={!visible.length} onClick={() => toggle(visible, true)}>{tr('启用匹配项', 'Enable matches')}</button>
          <button type="button" className="dsw-btn-secondary" disabled={!visible.length} onClick={() => toggle(visible, false)}>{tr('禁用匹配项', 'Disable matches')}</button>
          <button type="button" className="dsw-btn-secondary" disabled={!visible.length} onClick={() => toggle(visible)}>{tr('反选匹配项', 'Invert matches')}</button>
        </div>
        <p role="status">{tr('已启用', 'Enabled')}: {all.filter(enabled).length} / {all.length}</p>
        <div className="model-settings-list">
          {!visible.length && <p>{all.length ? tr('没有匹配的模型。', 'No matching models.') : tr('暂无已知模型。', 'No known models yet.')}</p>}
          {visible.map(model => {
            const key = modelSettingsKey(model)
            return <label key={key} className="model-settings-model">
              <input type="checkbox" checked={enabled(model)} onChange={e => toggle([model], e.target.checked)} />
              <span>{model.name ? `${model.name} (${key})` : key}</span>
              {key === currentKey && <small>{tr('当前模型', 'Current model')}</small>}
            </label>
          })}
        </div>
        <div className="dsw-row-gap model-settings-actions">
          <button className="dsw-btn-primary" type="submit" disabled={!changes.size}>{tr('保存模型设置', 'Save model visibility')}</button>
          {result === 'saved' && <span role="status">{tr('已保存。', 'Saved.')}</span>}
          {result === 'error' && <span role="alert">{tr('保存失败；未丢弃修改。', 'Save failed; your edits were kept.')}</span>}
        </div>
      </fieldset>
    </form>}
  </section>
}

function priceLabel(field: PriceField) {
  switch (field) {
    case 'input': return tr('输入', 'Input')
    case 'output': return tr('输出', 'Output')
    case 'cacheRead': return tr('缓存读取', 'Cache read')
    case 'cacheWrite': return tr('缓存写入', 'Cache write')
  }
}

function parseRate(text: string): number | null {
  const value = text.trim()
  if (!value) return 0
  if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(value)) return null
  const number = Number(value)
  return Number.isFinite(number) && number >= 0 ? number : null
}

function rowRates(row: DraftRow): Rates | null {
  const [input, output, cacheRead, cacheWrite] = fields.map(f => parseRate(row[f]))
  if (input === null || output === null || cacheRead === null || cacheWrite === null) return null
  return {input, output, cacheRead, cacheWrite}
}

function estimate(rates: Rates, tokens: Tokens) {
  const reasoning = tokens.reasoning ?? 0
  const counts = fields.map(field => tokens[field] ?? 0)
  if (![...counts, reasoning].every(n => Number.isFinite(n) && n >= 0)) return null
  const value = fields.reduce((sum, field, i) =>
    sum + rates[field] * (counts[i] / 1_000_000 + (field === 'output' ? reasoning / 1_000_000 : 0)), 0)
  return Number.isFinite(value) ? value : null
}

function PricingSettings({currentModel, currentUsage}: ModelSettingsProps) {
  const nextId = useRef(0)
  const [rows, setRows] = useState<DraftRow[]>([])
  const [currency, setCurrency] = useState('$')
  const [dirty, setDirty] = useState(false)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<'saved' | 'invalid' | 'error' | null>(null)

  function receive(data: PriceResponse) {
    setCurrency(data.currency)
    setRows(data.rows.map(row => ({rowId: nextId.current++, model: row.model,
      input: String(row.input ?? ''), output: String(row.output ?? ''),
      cacheRead: String(row.cacheRead ?? ''), cacheWrite: String(row.cacheWrite ?? '')})))
    setDirty(false)
  }

  const loading = useSettings<PriceResponse>(pricingRoute, receive)
  const currentKey = currentModel && modelSettingsKey(currentModel)
  const exact = rows.find(row => row.model.trim() === currentKey)
  const match = exact ?? rows.find(row => row.model.trim() === currentModel?.id)
  const rates = match && rowRates(match)
  const realUsage = currentUsage && currentKey === modelSettingsKey(currentUsage.model) ? currentUsage.tokens : null
  const amount = rates ? estimate(rates, realUsage ?? {input: 1000, output: 1000}) : null

  function editing() {
    setDirty(true)
    setResult(null)
  }

  function add(model = '') {
    const row = {rowId: nextId.current++, model, input: '', output: '', cacheRead: '', cacheWrite: ''}
    setRows(prev => [...prev, row])
    editing()
  }

  async function save(event: FormEvent) {
    event.preventDefault()
    if (busy || !dirty) return
    const keys = new Set<string>()
    const payload: PriceResponse['rows'] = []
    for (const row of rows) {
      const model = row.model.trim()
      const prices = rowRates(row)
      if (!model || keys.has(model) || !prices) {
        setResult('invalid')
        return
      }
      keys.add(model)
      payload.push({model, ...prices})
    }
    setBusy(true)
    setResult(null)
    try {
      receive(await apiPost<PriceResponse>(pricingRoute, {currency, rows: payload}))
      setResult('saved')
    } catch {
      setResult('error')
    } finally {
      setBusy(false)
    }
  }

  return <section className="dsw-surface-card model-settings">
    <h2 className="dsw-card-title">{tr('本地单价设置', 'Local token prices')}</h2>
    <p>{tr('填写每百万 token 的单价。优先匹配 Provider/模型 ID，其次匹配模型 ID。留空的单价视为 0；思考 token 按输出计价。', 'Enter prices per million tokens. Provider/model ID takes precedence over model ID. Blank rates count as zero; reasoning uses the output rate.')}</p>
    {loading.load !== 'ready' ? <LoadStatus load={loading.load} retry={loading.retry} /> : <form onSubmit={save}>
      <fieldset disabled={busy}>
        <label className="model-settings-currency">{tr('货币符号', 'Currency symbol')}
          <input className="dsw-input" maxLength={16} value={currency} onChange={e => {setCurrency(e.target.value); editing()}} />
        </label>
        {currentKey && <p className="model-settings-preview">
          <strong>{currentKey}</strong>{': '}
          {!match ? tr('没有手动单价。', 'No manual prices.') : amount === null ? tr('无法估算。', 'Cannot estimate.') :
            `≈${currency.trim() || '$'}${amount.toLocaleString(undefined, {maximumSignificantDigits: 5})} (${realUsage
              ? tr('按所提供的用量估算', 'for the supplied usage')
              : tr('示例：1,000 输入 + 1,000 输出 token', 'example: 1,000 input + 1,000 output tokens')})`}
          {dirty && match && ` · ${tr('未保存预览', 'Unsaved preview')}`}
        </p>}
        <div className="model-settings-prices">
          {rows.map((row, index) => <fieldset className="model-settings-price" key={row.rowId}>
            <legend>{tr('单价覆盖', 'Price override')} {index + 1}</legend>
            <label className="model-settings-price-key">{tr('模型键', 'Model key')}
              <input className="dsw-input" maxLength={513} placeholder="provider/model-id" value={row.model}
                onChange={e => {setRows(prev => prev.map(r => r.rowId === row.rowId ? {...r, model: e.target.value} : r)); editing()}} />
            </label>
            {fields.map(field => <label key={field}>{priceLabel(field)}
              <input className="dsw-input" inputMode="decimal" placeholder="0" value={row[field]}
                onChange={e => {setRows(prev => prev.map(r => r.rowId === row.rowId ? {...r, [field]: e.target.value} : r)); editing()}} />
            </label>)}
            <button type="button" className="dsw-btn-secondary" aria-label={`${tr('删除单价覆盖', 'Remove price override')} ${index + 1}`}
              onClick={() => {setRows(prev => prev.filter(r => r.rowId !== row.rowId)); editing()}}>{tr('删除', 'Remove')}</button>
          </fieldset>)}
        </div>
        <div className="dsw-row-gap model-settings-actions">
          <button type="button" className="dsw-btn-secondary" onClick={() => add()}>{tr('添加模型', 'Add model')}</button>
          {currentKey && !exact && <button type="button" className="dsw-btn-secondary" onClick={() => add(currentKey)}>{tr('添加当前模型', 'Add current model')}</button>}
          <button type="submit" className="dsw-btn-primary" disabled={!dirty}>{tr('保存单价', 'Save prices')}</button>
        </div>
        {result === 'saved' && <p role="status">{tr('已保存。', 'Saved.')}</p>}
        {result === 'invalid' && <p role="alert">{tr('请填写不重复的模型键和有限的非负单价。', 'Use unique model keys and finite, nonnegative prices.')}</p>}
        {result === 'error' && <p role="alert">{tr('保存失败；未丢弃修改。', 'Save failed; your edits were kept.')}</p>}
      </fieldset>
    </form>}
  </section>
}
