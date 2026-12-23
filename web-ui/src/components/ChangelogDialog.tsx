import { useEffect, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { apiGet } from '../api/client'
import { tr } from '../i18n'

interface ChangelogEntry {
  hash: string
  date: string
  message: string
  usage?: string
}

export function ChangelogDialog() {
  const [entries, setEntries] = useState<ChangelogEntry[]>([])
  const [loading, setLoading] = useState(true)

  async function load(force = false) {
    setLoading(true)
    try {
      const res = await apiGet<{ entries: ChangelogEntry[] }>(`/api/changelog${force ? '?force=1' : ''}`)
      setEntries(res.entries || [])
    } catch {
      setEntries([])
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void load(false)
  }, [])

  return (
    <div className="dsw-plugin-stack">
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
        <span className="dsw-muted" style={{ fontSize: 12 }}>
          {tr(`最近 ${entries.length} 条推送 (新 → 旧) · 数据来自 git 提交历史`, `Recent ${entries.length} commits from git history`)}
        </span>
        <button type="button" className="dsw-btn-secondary" disabled={loading} onClick={() => void load(true)}>
          <RefreshCw size={13} />{tr('刷新', 'Refresh')}
        </button>
      </div>
      {loading ? (
        <p className="dsw-muted">{tr('正在加载', 'Loading')}</p>
      ) : entries.length === 0 ? (
        <p className="dsw-muted">{tr('(未获取到更新记录 — 非 git 环境运行)', '(No changelog — not running from a git repo)')}</p>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8, maxHeight: '58vh', overflowY: 'auto' }}>
          {entries.map(item => (
            <div key={item.hash} className="dsw-surface-card" style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12 }}>
                <code>{item.hash}</code>
                <span className="dsw-muted">{item.date}</span>
              </div>
              <div style={{ fontWeight: 600 }}>{item.message}</div>
              {item.usage && <div className="dsw-muted" style={{ fontSize: 12 }}>{item.usage}</div>}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
