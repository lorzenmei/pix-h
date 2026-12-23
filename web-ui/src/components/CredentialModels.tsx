import { useState } from 'react'
import { Plus, RefreshCw, Star, X } from 'lucide-react'
import { tr } from '../i18n'
import { describeModel, type Draft, type ModelInfo } from './credentialData'

interface Props {
  items: Map<string, ModelInfo>
  draft: Draft
  disabled: Set<string>
  starred?: string
  canStar: boolean
  canEdit: boolean
  fetching: boolean
  fetchModels: () => void
  addModels: (ids: string[]) => boolean
  update: (next: Partial<Draft>) => void
  star: (id: string) => void
}

export function CredentialModels({items, draft, disabled, starred, canStar, canEdit, fetching, fetchModels, addModels, update, star}: Props) {
  const [search, setSearch] = useState('')
  const [manual, setManual] = useState('')
  const query = search.trim().toLowerCase()
  const all = [...draft.additions.map(id => ({id})), ...items.values()]
  const shown = all.filter(m => `${m.id} ${describeModel(m)}`.toLowerCase().includes(query))
  const enabled = ({id}: ModelInfo) => draft.changes.get(id) ?? !disabled.has(id)

  function toggle(rows: ModelInfo[], enable: boolean) {
    const changes = new Map(draft.changes)
    for (const {id} of rows) {
      if (enable === !disabled.has(id)) changes.delete(id)
      else changes.set(id, enable)
    }
    update({changes})
  }

  function add() {
    if (addModels(manual.split(/[,，\n]/).map(s => s.trim()).filter(Boolean))) {
      setManual('')
      setSearch('')
    }
  }

  return <section className="cred-models">
    <div className="cred-row">
      <h3>{tr('可用模型', 'Models')}</h3>
      <small className="cred-pill">{all.filter(enabled).length} / {all.length} {tr('已启用', 'enabled')}</small>
      <span className="cred-spacer" />
      <button className="cred-link" disabled={!shown.length} onClick={() => toggle(shown, true)}>{query ? tr('全选匹配项', 'Select matches') : tr('全选', 'Select all')}</button>
      <button className="cred-link" disabled={!shown.length} onClick={() => toggle(shown, false)}>{query ? tr('取消匹配项', 'Clear matches') : tr('全不选', 'Clear all')}</button>
      {canEdit && <button className="dsw-btn-secondary" onClick={fetchModels}><RefreshCw />{fetching ? tr('拉取中…', 'Fetching…') : tr('拉取模型', 'Fetch models')}</button>}
    </div>
    <div className="cred-row">
      <input className="dsw-input" type="search" placeholder={tr('搜索模型 ID、vision、reasoning', 'Search ID, vision, reasoning')}
        aria-label={tr('搜索模型', 'Search models')} value={search} onChange={e => setSearch(e.target.value)} />
      {canEdit && <div className="cred-input-row">
        <input className="dsw-input" placeholder={tr('模型 ID，多个用逗号分隔', 'Model IDs, comma separated')}
          aria-label={tr('手动添加模型 ID', 'Add model IDs')} value={manual} onChange={e => setManual(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) add() }} />
        <button className="dsw-btn-secondary" disabled={!manual.trim()} onClick={add}><Plus />{tr('添加', 'Add')}</button>
      </div>}
    </div>
    <div className="cred-list">
      {!shown.length && <p>{query ? tr('没有匹配的模型', 'No matches') : canEdit
        ? tr('填写地址和密钥后拉取模型，或手动添加模型 ID。', 'Enter a URL and key to fetch models, or add model IDs manually.')
        : tr('暂无可用模型', 'No available models')}</p>}
      {shown.map(m => {
        const {id} = m
        const pending = !items.has(id)
        const summary = pending ? tr('待保存', 'Pending') : describeModel(m)
        const title = id === starred ? tr('取消默认模型', 'Clear default') : tr('设为全局默认模型', 'Set as default')
        return <div className="cred-model" key={id}>
          <label><input type="checkbox" checked={enabled(m)} onChange={e => toggle([m], e.target.checked)} />
            <span>{id}{summary && <small>{summary}</small>}</span>
          </label>
          {pending ? <button className="dsw-icon-btn" title={tr('撤销添加', 'Undo addition')} onClick={() => {
            const changes = new Map(draft.changes)
            changes.delete(id)
            update({changes, additions: draft.additions.filter(i => i !== id)})
          }}><X /></button> : <button className="dsw-icon-btn" title={title} aria-label={`${title}: ${id}`}
            disabled={id !== starred && (!canStar || !enabled(m) || disabled.has(id))} onClick={() => star(id)}>
            <Star className={id === starred ? 'cred-star' : ''} />
          </button>}
        </div>
      })}
    </div>
  </section>
}
