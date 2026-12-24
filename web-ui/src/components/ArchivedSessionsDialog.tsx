import { useCallback, useEffect, useMemo, useState } from 'react'
import { ArchiveRestore, FolderOpen, Trash2 } from 'lucide-react'
import { apiGet, apiPost, type ArchivedSessionInfo } from '../api/client'
import { tr } from '../i18n'

export function ArchivedSessionsDialog({
  onOpenSession,
  onChanged,
  onTrash,
  onToast,
}: {
  onOpenSession: (project: string, file: string) => void
  onChanged: () => void
  onTrash: (file: string) => Promise<boolean>
  onToast: (msg: string) => void
}) {
  const [items, setItems] = useState<ArchivedSessionInfo[]>([])
  const [loading, setLoading] = useState(true)
  const [query, setQuery] = useState('')

  const reload = useCallback(async () => {
    setLoading(true)
    try {
      const res = await apiGet<{ sessions: ArchivedSessionInfo[] }>('/api/sessions/archived')
      setItems(res.sessions || [])
    } catch {
      onToast(tr('无法读取已归档对话。', 'Could not load archived chats.'))
    } finally {
      setLoading(false)
    }
  }, [onToast])

  useEffect(() => {
    void reload()
  }, [reload])

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return items
    return items.filter(it => it.title.toLowerCase().includes(q) || it.cwd.toLowerCase().includes(q))
  }, [items, query])

  async function restore(file: string) {
    try {
      await apiPost('/api/session/archive', { file, archived: false })
      setItems(prev => prev.filter(x => x.file !== file))
      onChanged()
      onToast(tr('已恢复到侧栏对话列表。', 'Restored to sidebar.'))
    } catch {
      onToast(tr('取消归档失败。', 'Could not unarchive chat.'))
    }
  }

  async function remove(file: string) {
    if (await onTrash(file)) setItems(prev => prev.filter(x => x.file !== file))
  }

  return (
    <div className="dsw-plugin-stack">
      <input
        className="dsw-input"
        placeholder={tr('搜索已归档对话', 'Search archived chats')}
        value={query}
        onChange={e => setQuery(e.target.value)}
        autoFocus
      />
      {loading ? (
        <p className="dsw-muted">{tr('正在加载', 'Loading')}</p>
      ) : filtered.length === 0 ? (
        <p className="dsw-muted">{tr('暂无已归档对话。', 'No archived chats.')}</p>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6, maxHeight: '54vh', overflowY: 'auto' }}>
          {filtered.map(it => (
            <div key={it.file} className="dsw-surface-card" style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontWeight: 600, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{it.title}</div>
                <div className="dsw-muted" style={{ fontSize: 11.5, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {it.cwd || tr('通用对话', 'General chat')} · {it.messages} {tr('条消息', 'msgs')} ·{' '}
                  {it.mtime ? new Date(it.mtime * 1000).toLocaleString() : ''}
                </div>
              </div>
              <button type="button" className="dsw-btn-secondary" onClick={() => onOpenSession(it.project || '__projectless__', it.file)}>
                <FolderOpen size={13} />{tr('打开', 'Open')}
              </button>
              <button type="button" className="dsw-btn-secondary" onClick={() => void restore(it.file)}>
                <ArchiveRestore size={13} />{tr('恢复', 'Restore')}
              </button>
              <button type="button" className="dsw-btn-secondary" onClick={() => void remove(it.file)}>
                <Trash2 size={13} />{tr('移入回收站', 'Move to trash')}
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
