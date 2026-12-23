import { useEffect, useMemo, useRef, useState } from 'react'
import { Check, Copy, Download, Eye, EyeOff, Images, Plus, Trash2, Users, Zap } from 'lucide-react'
import { apiGet, apiPost, type ModelItem } from '../api/client'
import type { useComposerPreferences } from '../api/composerPreferences'
import { tr } from '../i18n'
import { modelKey, pickerModalities } from './composerModelPickerData'
import { catalogFor, draftFor, endpointHost, endpointName, protocols, type AuthSnapshot, type Draft, type Endpoint } from './credentialData'
import { CredentialModels } from './CredentialModels'
import { PixDialog } from './PixDialog'
import './CredentialDialog.css'

export interface CredentialProps {
  models: ModelItem[]
  disabledModels: ModelItem[]
  preferences: ReturnType<typeof useComposerPreferences>
  onDisabledChange: (disabled: ModelItem[]) => void
  onCatalogChange: (provider: string, ids: string[] | null) => void
  onBack: () => void
  onCodex: () => void
  onExperts: () => void
}

const load = () => apiGet<AuthSnapshot>('/api/auth')
const discard = () => window.confirm(tr('放弃尚未保存的修改？', 'Discard your unsaved changes?'))

export function CredentialDialog(props: CredentialProps) {
  const {preferences, models, disabledModels, onBack} = props
  const [data, setData] = useState<AuthSnapshot>()
  const [selected, setSelected] = useState('')
  const providerInput = useRef<HTMLInputElement>(null)
  const [draft, setDraft] = useState(() => draftFor(undefined, []))
  const [filter, setFilter] = useState('')
  const [reveal, setReveal] = useState(false)
  const [busy, setBusy] = useState('')
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const [multimodal, setMultimodal] = useState(false)
  const providers = data?.providers ?? []
  const current = providers.find(p => p.id === selected)
  const initial = draftFor(current, providers)
  const id = draft.id.trim()
  const edited = id !== initial.id || draft.url !== initial.url || draft.api !== initial.api || !!draft.key || !!draft.additions.length
  const dirty = edited || !!draft.changes.size
  const primary = preferences.defaultModel === undefined ? data?.default_model : preferences.defaultModel
  const catalogs = useMemo(() => catalogFor(providers, models), [providers, models])
  const hidden = new Set(disabledModels.map(modelKey))
  const options = new Map<string, ModelItem>()
  for (const [provider, items] of catalogs) for (const mid of items.keys()) {
    const model = {provider, id: mid}
    const key = modelKey(model)
    if (!hidden.has(key)) options.set(key, model)
  }

  function select(p: Endpoint | undefined, source = providers) {
    setSelected(p?.id || '')
    setDraft(draftFor(p, source))
    setReveal(false)
    setMessage('')
    setError('')
  }

  function addEndpoint() {
    setFilter('')
    select(undefined)
    requestAnimationFrame(() => {
      providerInput.current?.focus()
      providerInput.current?.select()
    })
  }

  function receive(next: AuthSnapshot, target?: string) {
    setData(next)
    const saved = next.providers.filter(p => p.saved)
    const preferred = target || next.default_model?.provider
    select(saved.find(p => p.id === preferred) ?? saved[0], next.providers)
  }

  useEffect(() => {
    let active = true
    setError('')
    load().then(result => { if (active) receive(result) }).catch(() => {
      if (active) setError(tr('无法读取凭据配置。', 'Could not load credentials.'))
    })
    return () => { active = false }
  }, [retry])

  function leave(action: () => void) {
    if (!busy && (!dirty || discard())) action()
  }

  function update(patch: Partial<Draft>) {
    setDraft({...draft, ...patch})
    setError('')
    setMessage('')
  }

  async function run(operation: string, task: () => Promise<void>) {
    if (busy) return
    setBusy(operation)
    setError('')
    setMessage('')
    try { await task() }
    catch (e) { setError(e instanceof Error ? e.message : tr('操作失败', 'Operation failed')) }
    finally { setBusy('') }
  }

  const items = catalogs.get(selected) ?? new Map()
  const needsKey = !current?.configured || draft.url.trim() !== initial.url
  const custom = !current || current.id === 'custom'
  function connection(probe = false) {
    if (!id || /[\s/]/.test(id) || id === '__custom__') throw new Error(tr('请填写不含空格或 / 的 Provider ID', 'Enter a provider ID without spaces or /'))
    if (!current && providers.some(p => p.id === id && (p.saved || id !== 'custom'))) {
      throw new Error(tr('该 ID 已存在，请在左侧选择对应接入点。', 'ID already exists. Select it on the left.'))
    }
    const url = draft.url.trim()
    if (!url && (probe || custom || initial.url || draft.additions.length || draft.api !== initial.api)) {
      throw new Error(tr('请先填写 Base URL', 'Enter a Base URL first'))
    }
    if (needsKey && !draft.key.trim()) throw new Error(current?.configured
      ? tr('地址已更改，请重新填写 API Key。', 'URL changed. Please re-enter your key.') : tr('请粘贴 API Key', 'Enter your API key'))
    return {provider: id, api_key: draft.key.trim(), base_url: url}
  }

  function addModels(ids: string[]) {
    const known = new Set([...items.keys(), ...draft.additions])
    const additions = [...new Set(ids)].filter(mid => mid && !known.has(mid))
    if (additions.some(mid => /[,|\r\n]|\.json$/i.test(mid) || mid.length > 384)) {
      setError(tr('请检查模型 ID，不支持文件路径或特殊分隔符。', 'Check model IDs for invalid separators or filenames.'))
      return false
    }
    update({additions: [...additions, ...draft.additions]})
    setMessage(additions.length ? tr(`新增 ${additions.length} 个模型，保存后生效。`, `${additions.length} new models. Save to apply.`)
      : ids.length ? tr('这些模型已在列表中。', 'Models already listed.') : tr('未发现模型，可手动添加。', 'No models found. Add IDs manually.'))
    return true
  }

  function probe(fetchList: boolean) {
    void run(fetchList ? 'fetch' : 'test', async () => {
      const result = await apiPost<{models: string[]}>('/api/auth/models', connection(true))
      if (fetchList) addModels(result.models)
      else setMessage(tr(`模型目录可访问，返回 ${result.models.length} 个模型。`, `Model catalog reachable: ${result.models.length} models.`))
    })
  }

  function save() {
    void run('save', async () => {
      if (edited) {
        const body = connection()
        // Native presets work with auth.json alone. Only write an override when needed.
        const native = !current?.base_url && body.base_url === current?.preset_url && draft.api === current.preset_api && !draft.additions.length
        await apiPost('/api/auth/key', {
          ...body, create: !current, base_url: native ? '' : body.base_url, api: draft.api,
          models: draft.additions.length ? [...(current?.models ?? []), ...draft.additions].join(',') : '',
        })
        setReveal(false)
        setDraft(d => ({...d, key: ''}))
        const next = await load().catch(() => {
          throw new Error(tr('接入点已保存，但列表刷新失败，请重新打开此窗口。', 'Saved, but refresh failed. Reopen the dialog.'))
        })
        receive(next, id)
        setMessage(tr('接入点已保存。', 'Endpoint saved.'))
        setDraft(d => ({...d, changes: draft.changes}))
        props.onCatalogChange(id, next.providers.find(p => p.id === id)?.models ?? [])
        setFilter('')
      }
      if (draft.changes.size) {
        const changes = [...draft.changes].map(([mid, enabled]) => ({provider: id, id: mid, enabled}))
        const result = await apiPost<{disabled_models: ModelItem[]}>('/api/settings/models', {changes})
        props.onDisabledChange(result.disabled_models)
        setDraft(d => ({...d, changes: new Map()}))
      }
      setMessage(custom && !items.size && !draft.additions.length
        ? tr('密钥已保存。下一步：拉取模型或手动添加模型 ID。', 'Key saved. Fetch models or add IDs next.')
        : tr('已保存更改。', 'Changes saved.'))
      await preferences.refresh()
    })
  }

  function remove() {
    if (!current || !window.confirm(tr(`删除 ${selected} 的凭据和接入点配置？`, `Delete credentials and configuration for ${selected}?`))) return
    void run('delete', async () => {
      const res = await fetch('/api/auth/key', {method: 'DELETE', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({provider: selected})})
      if (!res.ok) throw new Error(tr('删除失败', 'Delete failed'))
      props.onCatalogChange(selected, null)
      receive(await load())
      setFilter('')
      await preferences.refresh()
    })
  }

  const setDefault = (model: ModelItem | null) => run('default', () => preferences.save({slot: 'primary', model}))
  const query = filter.trim().toLowerCase()
  const visible = providers.filter(p => `${p.label} ${p.id} ${endpointHost(p)}`.toLowerCase().includes(query))
    .sort((a, b) => Number(b.saved) - Number(a.saved))
  const status = <span className="cred-status" role={error ? 'alert' : 'status'}>{error || message || (dirty ? tr('有未保存的更改', 'Unsaved changes') : '')}</span>
  const showLabel = reveal ? tr('隐藏', 'Hide') : tr('显示', 'Show')
  const copyLabel = tr('复制本次输入的密钥', 'Copy the newly entered key')
  return <PixDialog title={tr('API 密钥与接入点管理', 'API keys and endpoints')} onClose={() => leave(onBack)}>
    {!data ? <div className="cred-loading">{error ? <>{status} <button className="dsw-btn-secondary" onClick={() => setRetry(retry + 1)}>{tr('重试', 'Retry')}</button></> : tr('正在读取接入点…', 'Loading endpoints…')}</div> :
    <fieldset className="credentials" disabled={!!busy}>
      <aside>
        <div className="cred-row"><h3>{tr('接入点', 'Endpoints')}</h3><span className="cred-spacer" />
          <button className="dsw-btn-secondary cred-add" onClick={() => leave(addEndpoint)}><Plus />{tr('添加', 'Add')}</button>
        </div>
        <input type="search" className="dsw-input" value={filter} placeholder={tr('筛选接入点…', 'Filter endpoints…')} onChange={e => setFilter(e.target.value)} />
        <nav>
          {!visible.length && <p>{tr('没有匹配的接入点', 'No matching endpoints')}</p>}
          {visible.map(p => {
            const rows = catalogs.get(p.id)!
            const enabled = [...rows.keys()].filter(mid => !hidden.has(modelKey({provider: p.id, id: mid}))).length
            const active = p.id === selected || (!selected && !p.saved && p.id === 'custom')
            return <button key={p.id} aria-pressed={active} title={endpointName(p)} onClick={() => {
              if (!active) leave(() => select(!p.saved && p.id === 'custom' ? undefined : p))
            }}>
              <i className={p.configured ? 'ready' : ''} />
              <b>{endpointName(p)}</b>
              <small>{rows.size ? `${enabled}/${rows.size}` : p.configured ? tr('已配置', 'Set') : tr('未配置', 'Not set')}</small>
              <span>{endpointHost(p)}</span>
              {primary?.provider === p.id && <strong>{tr('默认', 'Default')}</strong>}
            </button>
          })}
        </nav>
        <div className="cred-tools">
          <button className="cred-link" onClick={() => leave(props.onCodex)}><Download />{tr('从 Codex 导入', 'Import from Codex')}</button>
          <button className="cred-link" onClick={() => leave(props.onExperts)}><Users />{tr('子代理专家', 'Experts')}</button>
        </div>
      </aside>
      <main key={selected}>
        <div className="cred-row">
          <div className="cred-spacer">
            <h2>{current ? endpointName(current) : tr('添加自定义接入点', 'New custom endpoint')}</h2>
            <small className={current?.configured ? 'ready' : ''}>{current?.oauth ? tr('账号登录 (Pi OAuth)', 'Sign-in (Pi OAuth)') : current?.configured
              ? `API Key ${tr('已配置', 'configured')} · ${current.masked_key}` : tr('尚未配置 API Key', 'No API key yet')}</small>
          </div>
          {!current?.oauth && <button className="dsw-btn-secondary" title={tr('请求模型目录，不发送对话', 'Check model catalog without sending a chat')} onClick={() => probe(false)}>
            <Zap />{busy === 'test' ? tr('测试中…', 'Testing…') : tr('测试连通', 'Test connection')}
          </button>}
          {current?.saved && <button className="dsw-btn-secondary cred-remove" onClick={remove}><Trash2 />{tr('删除', 'Delete')}</button>}
        </div>
        <form autoComplete="off" onSubmit={e => { e.preventDefault(); if (dirty) save() }}>
          {current?.oauth ? <small>{tr('账号凭据由 Pi 管理。如需使用 API Key，请添加独立接入点。', 'Pi manages this login. Add a separate endpoint to use an API key.')}</small> : <>
            <div className="cred-row">
              <label>Provider ID<input ref={providerInput} className="dsw-input" value={draft.id} readOnly={!!current} maxLength={128} onChange={e => update({id: e.target.value})} /></label>
              <label>{tr('API 协议', 'API protocol')}
                <select className="dsw-input" value={draft.api} onChange={e => update({api: e.target.value})}>
                  <option value="">{tr('自动选择协议', 'Auto')}</option>
                  {draft.api && !protocols.some(([key]) => key === draft.api) && <option>{draft.api}</option>}
                  {protocols.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
                </select>
              </label>
            </div>
            <label>Base URL<input className="dsw-input" spellCheck={false} placeholder={custom ? 'https://api.example.com/v1' : tr('留空使用原生预设', 'Blank for native preset')}
              value={draft.url} onChange={e => update({url: e.target.value})} /></label>
            <label htmlFor="cred-key">API Key</label>
            <div className="cred-input-row">
              <input id="cred-key" className="dsw-input" type={reveal ? 'text' : 'password'} autoComplete="new-password" spellCheck={false}
                placeholder={needsKey ? tr('粘贴 API Key', 'Paste API key') : tr('留空沿用，粘贴替换', 'Blank keeps saved key')}
                value={draft.key} onChange={e => update({key: e.target.value})} />
              <button type="button" className="dsw-btn-secondary" disabled={!draft.key} title={copyLabel} aria-label={copyLabel} onClick={() => run('copy', async () => {
                await navigator.clipboard.writeText(draft.key.trim())
                setMessage(tr('已复制密钥。', 'Copied.'))
              })}><Copy /></button>
              <button type="button" className="dsw-btn-secondary" disabled={!draft.key} onClick={() => setReveal(!reveal)}>{reveal ? <EyeOff /> : <Eye />}{showLabel}</button>
            </div>
          </>}
          <div className="cred-row">
            <button className="dsw-btn-primary" disabled={!dirty} type="submit"><Check />{busy === 'save' ? tr('保存中…', 'Saving…') : tr('保存更改', 'Save changes')}</button>
            {status}
          </div>
        </form>
        <CredentialModels items={items} draft={draft} canEdit={!current?.oauth} canStar={!!current?.configured}
          disabled={new Set(disabledModels.filter(m => m.provider === id).map(m => m.id))}
          starred={primary?.provider === selected ? primary.id : undefined} fetching={busy === 'fetch'}
          fetchModels={() => probe(true)} addModels={addModels} update={update}
          star={mid => setDefault(primary?.provider === selected && primary.id === mid ? null : {provider: selected, id: mid})} />
      </main>
      <footer>
        {multimodal && <div className="cred-modalities">
          {pickerModalities.map(modality => {
            const pref = preferences.multimodalDefaults?.[modality]
            if (!pref) return null
            const names = {image: tr('图片', 'Image'), pdf: 'PDF', audio: tr('音频', 'Audio'), video: tr('视频', 'Video')}
            const choices = new Map(pref.models.map(m => [modelKey(m), {provider: m.provider, id: m.id}]))
            return <label key={modality}>{names[modality]}
              <ModelSelect value={pref.model} options={choices} save={model => run('modality', () => preferences.save({modality, model}))} />
            </label>
          })}
        </div>}
        <div className="cred-row">
          <label>{tr('全局默认模型', 'Default model')}
            <ModelSelect value={primary} options={options} save={setDefault} />
          </label>
          <button className="dsw-btn-secondary" aria-expanded={multimodal} disabled={!preferences.multimodalDefaults} onClick={() => setMultimodal(!multimodal)}>
            <Images />{tr('多模态默认模型', 'Multimodal defaults')}
          </button>
          <button className="dsw-btn-secondary" onClick={() => leave(onBack)}>{tr('关闭', 'Close')}</button>
        </div>
      </footer>
    </fieldset>}
  </PixDialog>
}

function ModelSelect({value, options, save}: {
  value?: ModelItem | null
  options: Map<string, ModelItem>
  save: (model: ModelItem | null) => void
}) {
  const key = value ? modelKey(value) : ''
  return <select className="dsw-input" value={key} onChange={e => save(options.get(e.target.value) ?? null)}>
    <option value="">{tr('自动选择', 'Auto')}</option>
    {value && !options.has(key) && <option disabled value={key}>{value.id} ({value.provider})</option>}
    {[...options].map(([k, m]) => <option key={k} value={k}>{m.id} ({m.provider})</option>)}
  </select>
}
