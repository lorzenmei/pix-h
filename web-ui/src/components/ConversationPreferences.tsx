import { useState } from 'react'
import { apiPost, type ChatPreferences } from '../api/client'
import { tr } from '../i18n'

export const defaultChatPreferences: ChatPreferences = {
  enter_queues_while_running: false, spellcheck_enabled: false, thinking_expanded: false,
}

const rows: { key: keyof ChatPreferences; title: string; description: string }[] = [
  { key: 'enter_queues_while_running', title: '运行中 Enter 加入队列',
    description: '开启后运行中 Enter 排期，Ctrl+Enter 立即追加。关闭后两者对调；Shift+Enter 始终换行。' },
  { key: 'spellcheck_enabled', title: '拼写检查（英语）',
    description: '为输入框启用系统或浏览器的拼写检查。' },
  { key: 'thinking_expanded', title: '展开全部思考过程',
    description: '一次性展开/收起当前对话中的所有思考过程; 新回答将遵循此设定' },
]

export function ConversationPreferences({ values, onChange }: {
  values: ChatPreferences; onChange: (values: ChatPreferences) => void
}) {
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  async function update(key: keyof ChatPreferences, value: boolean) {
    setSaving(true)
    setError('')
    try { onChange(await apiPost<ChatPreferences>('/api/conversation/preferences', { [key]: value })) }
    catch { setError(tr('无法保存对话偏好，请重试。')) }
    finally { setSaving(false) }
  }
  return <div className="dsw-plugin-stack">
    {rows.map(({ key, title, description }) => <label key={key} className="dsw-surface-card dsw-row-between">
      <span><strong>{tr(title)}</strong><br/><small className="dsw-muted">{tr(description)}</small></span>
      <input type="checkbox" checked={values[key]} disabled={saving} onChange={e => void update(key, e.target.checked)}/>
    </label>)}
    {error && <p role="alert">{error}</p>}
  </div>
}
