import {tr} from '../i18n'
import React, { useEffect, useState } from 'react'
import { ArrowLeft, Brain, Plus, Search, Trash2 } from 'lucide-react'
import { apiDelete, apiGet, apiPost } from '../api/client'

interface MemoryItem {
  id: number
  project: string
  category: string
  content: string
  tags: string
  count: number
  confidence?: string
}

interface MemoryPreferences {
  project_memory_enabled: boolean
  memory_auto_extract: boolean
}

const CAT_LABELS: Record<string, string> = {
  rule: '行为规则',
  correction: '用户纠正',
  preference: '偏好',
  fact: '事实',
  decision: '决策',
  lesson: '教训',
}

export function MemoryPage({
  activeProject,
  onBack,
  onToast,
  memoryEnabled = true,
  memoryGlobalDefault = false,
  onMemoryEnabledChange,
  onMemoryGlobalDefaultChange,
}: {
  activeProject: string
  onBack: () => void
  onToast: (m: string) => void
  memoryEnabled?: boolean
  memoryGlobalDefault?: boolean
  onMemoryEnabledChange?: (enabled: boolean) => void
  onMemoryGlobalDefaultChange?: (enabled: boolean) => void
}) {
  const [items, setItems] = useState<MemoryItem[]>([])
  const [query, setQuery] = useState('')
  const [content, setContent] = useState('')
  const [category, setCategory] = useState('rule')
  // 持久化偏好：勾选状态重启后保持一致（不再只作用于当前这一次新增）
  const [isGlobal, setIsGlobal] = useState(memoryGlobalDefault)
  const [savingScope, setSavingScope] = useState(false)
  const [savingMaster, setSavingMaster] = useState(false)
  const [autoExtract, setAutoExtract] = useState<boolean | null>(null)
  const [autoExtractLoadError, setAutoExtractLoadError] = useState(false)
  const [savingAutoExtract, setSavingAutoExtract] = useState(false)
  const [stats, setStats] = useState<{ total?: number; projects?: number }>({})

  async function load(q = query) {
    const res = await apiGet<{ items: MemoryItem[]; stats: any }>(
      `/api/memory?q=${encodeURIComponent(q)}&project=${encodeURIComponent(activeProject)}`
    )
    setItems(res.items || [])
    setStats(res.stats || {})
  }

  useEffect(() => {
    load('')
  }, [activeProject])

  useEffect(() => { setIsGlobal(memoryGlobalDefault) }, [memoryGlobalDefault])

  useEffect(() => {
    let live = true
    void apiGet<MemoryPreferences>('/api/settings/memory').then(state => {
      if (typeof state.memory_auto_extract !== 'boolean') throw new Error('Missing extraction preference')
      if (live) setAutoExtract(state.memory_auto_extract)
    }).catch(() => { if (live) setAutoExtractLoadError(true) })
    return () => { live = false }
  }, [])

  async function toggleGlobal(next: boolean) {
    setIsGlobal(next)
    setSavingScope(true)
    try {
      await apiPost('/api/settings', { memory_default_global: next })
      onMemoryGlobalDefaultChange?.(next)
      onToast(next ? '新增记忆将默认全局生效（已保存）' : '新增记忆将默认只作用于当前工程（已保存）')
    } catch {
      setIsGlobal(!next)
      onToast('无法保存偏好，请重试')
    } finally { setSavingScope(false) }
  }

  async function toggleMemoryEnabled(next: boolean) {
    setSavingMaster(true)
    try {
      const state = await apiPost<MemoryPreferences>('/api/settings', { project_memory_enabled: next })
      if (typeof state.project_memory_enabled !== 'boolean') throw new Error('Missing project memory preference')
      onMemoryEnabledChange?.(state.project_memory_enabled)
      onToast(state.project_memory_enabled
        ? tr('工程记忆已启用：会话可使用已有记忆', 'Project memory is on: chats can use existing memories')
        : next
          ? tr('请先在插件市场启用工程记忆插件', 'Enable the project memory plugin in the marketplace first')
          : tr('工程记忆已关闭：暂停注入和自动提炼', 'Project memory is off: injection and automatic extraction are paused'))
    } catch {
      onToast(tr('无法保存工程记忆开关，请重试', 'Could not save the project memory setting. Please try again.'))
    } finally { setSavingMaster(false) }
  }

  async function toggleAutoExtract(next: boolean) {
    setSavingAutoExtract(true)
    try {
      const state = await apiPost<MemoryPreferences>('/api/settings', { memory_auto_extract: next })
      if (state.memory_auto_extract !== next) throw new Error('Extraction preference was not saved')
      setAutoExtract(state.memory_auto_extract)
      onToast(tr('已保存自动提炼偏好', 'Automatic extraction preference saved'))
    } catch {
      onToast(tr('无法保存自动提炼偏好，请重试', 'Could not save the automatic extraction preference. Please try again.'))
    } finally { setSavingAutoExtract(false) }
  }

  async function addMemory(e: React.FormEvent) {
    e.preventDefault()
    if (!content.trim()) return
    await apiPost('/api/memory', {
      content: content.trim(),
      category,
      global: isGlobal,
      project: activeProject,
    })
    setContent('')
    onToast('已写入长期记忆库（跨模型生效）')
    await load()
  }

  async function removeItem(id: number) {
    await apiDelete(`/api/memory/${id}`)
    onToast('已删除该条记忆')
    await load()
  }

  return (
    <div className="center-pane">
      <header className="topbar">
        <button className="dsw-icon-btn" onClick={onBack} title="返回对话">
          <ArrowLeft size={16} />
        </button>
        <Brain size={16} color="var(--dsw-alias-accent)" />
        <span className="topbar-title">{tr("长期记忆与行为规则","Memory and rules")}</span>
        <span className="topbar-sub">
          共 {stats.total ?? items.length} 条记忆 · 跨会话/跨模型持久生效
        </span>
        <label className="dsw-row-gap" style={{ marginLeft: 'auto', cursor: 'pointer', fontSize: 12 }}>
          <input type="checkbox" checked={memoryEnabled} disabled={savingMaster} onChange={e => void toggleMemoryEnabled(e.target.checked)} />
          <span style={{ color: memoryEnabled ? 'var(--pix-status-ok)' : 'var(--dsw-alias-text-muted)' }}>
            {memoryEnabled ? tr('工程记忆已启用', 'Project memory on') : tr('工程记忆已关闭', 'Project memory off')}
          </span>
        </label>
      </header>

      <div className="market-page">
        <div className="market-inner">
          <section className="dsw-surface-card dsw-plugin-stack">
            <label className="dsw-row-gap">
              <input
                type="checkbox"
                checked={autoExtract === true}
                disabled={autoExtract === null || savingAutoExtract}
                aria-describedby="memory-auto-extract-description"
                onChange={e => void toggleAutoExtract(e.target.checked)}
              />
              <span>{tr('任务完成后自动提炼记忆', 'Automatically extract memories after tasks')}</span>
            </label>
            <span className="dsw-muted" id="memory-auto-extract-description">
              {tr('仅在工程记忆启用时生效。关闭后仍可使用已有记忆或手动添加。',
                'Runs only when project memory is on. Turning extraction off does not affect existing memories or manual additions.')}
            </span>
            {autoExtract === null && <span className="dsw-muted" role="status">{autoExtractLoadError
              ? tr('无法读取自动提炼偏好，请重新打开此页面', 'Could not load the extraction preference. Reopen this page to retry.')
              : tr('正在读取自动提炼偏好', 'Loading the extraction preference')}</span>}
          </section>
          <form className="dsw-surface-card dsw-plugin-stack" onSubmit={addMemory}>
            <div className="dsw-row-between">
              <span className="dsw-card-title">新增行为规则 / 记忆（等效对话中 `/remember`）</span>
              <label className="dsw-row-gap dsw-muted" style={{ cursor: 'pointer' }}>
                <input
                  type="checkbox"
                  checked={isGlobal}
                  disabled={savingScope}
                  onChange={(e) => void toggleGlobal(e.target.checked)}
                />
                <span>{tr("全局生效（所有工程）","Global (all projects)")}</span>
              </label>
            </div>
            <div className="dsw-row-gap">
              <select
                className="composer-select"
                value={category}
                onChange={(e) => setCategory(e.target.value)}
              >
                <option value="rule">行为规则 (永不衰减)</option>
                <option value="correction">用户纠正 (最高优先)</option>
                <option value="preference">偏好</option>
                <option value="fact">项目事实</option>
                <option value="decision">架构决策</option>
                <option value="lesson">踩坑教训</option>
              </select>
              <input
                className="dsw-input"
                placeholder="例如：当修改插件槽位后，必须同时跑语言切换与编译链测试"
                value={content}
                onChange={(e) => setContent(e.target.value)}
              />
              <button className="dsw-btn-primary" type="submit" style={{ whiteSpace: 'nowrap' }}>
                <Plus size={14} />
                <span>{tr("记住","Remember")}</span>
              </button>
            </div>
          </form>

          <div className="dsw-row-gap">
            <div style={{ position: 'relative', flex: 1 }}>
              <Search
                size={13}
                style={{
                  position: 'absolute',
                  left: 10,
                  top: '50%',
                  transform: 'translateY(-50%)',
                  color: 'var(--dsw-alias-text-muted)',
                }}
              />
              <input
                className="dsw-input"
                style={{ paddingLeft: 30 }}
                placeholder={tr("搜索记忆关键词","Search memories")}
                value={query}
                onChange={(e) => {
                  setQuery(e.target.value)
                  load(e.target.value)
                }}
              />
            </div>
          </div>

          <div className="dsw-plugin-stack">
            {items.length === 0 ? (
              <div className="dsw-surface-card dsw-muted" style={{ textAlign: 'center', padding: 28 }}>
                {tr("暂无匹配的记忆条目","No matching memories")}
              </div>
            ) : (
              items.map((it) => (
                <div key={it.id} className="dsw-surface-card dsw-row-between">
                  <div className="dsw-plugin-stack" style={{ gap: 4, flex: 1 }}>
                    <div className="dsw-row-gap">
                      <span className="dsw-tag">{CAT_LABELS[it.category] || it.category}</span>
                      {it.confidence === 'high' && (
                        <span className="dsw-muted" style={{ fontSize: 11 }}>高置信 · 永不衰减</span>
                      )}
                      {it.count > 1 && <span className="dsw-muted">×{it.count}</span>}
                    </div>
                    <div style={{ fontSize: 13 }}>{it.content}</div>
                  </div>
                  <button className="dsw-icon-btn" title="删除" onClick={() => removeItem(it.id)}>
                    <Trash2 size={14} color="var(--dsw-alias-danger)" />
                  </button>
                </div>
              ))
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
