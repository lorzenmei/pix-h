import { useEffect, useId, useState } from 'react'
import { apiGet, apiPost } from '../api/client'
import { tr, useLanguage } from '../i18n'

const settingsUrl = '/api/neural-flow/settings'
type Settings = { enabled: boolean; available: boolean }

export function NeuralFlowToggle() {
  useLanguage()
  const id = useId()
  const [settings, setSettings] = useState<Settings | null>(null)
  const [reload, setReload] = useState(0)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<'load' | 'save' | null>(null)

  useEffect(() => {
    let current = true
    apiGet<Settings>(settingsUrl).then(data => { if (current) setSettings(data) },
      () => { if (current) setError('load') })
    return () => { current = false }
  }, [reload])

  async function save(enabled: boolean) {
    setSaving(true)
    setError(null)
    try { setSettings(await apiPost<Settings>(settingsUrl, { enabled })) }
    catch { setError('save') }
    finally { setSaving(false) }
  }

  return <div className="dsw-surface-card">
    <div className="dsw-row-between">
      <div>
        <label htmlFor={id} className="dsw-card-title">{tr('启用任务前后文件检查点', 'Enable before/after task checkpoints')}</label>
        <div id={`${id}-hint`} className="dsw-muted">{tr('仅影响已注册工程中新启动的前台 Pi 会话。关闭后仍可查看已保存的检查点。', 'Applies to newly launched foreground Pi sessions for registered projects. Saved checkpoints remain visible when capture is off.')}</div>
      </div>
      <input id={id} type="checkbox" aria-describedby={`${id}-hint`} checked={settings?.enabled ?? false}
        disabled={!settings?.available || saving} onChange={e => void save(e.target.checked)} />
    </div>
    {!settings && !error && <p role="status" className="dsw-muted">{tr('正在读取检查点设置', 'Loading checkpoint settings')}</p>}
    {error === 'load' && <div role="alert" className="dsw-row-between">
      <span>{tr('无法读取检查点设置。', 'Could not load checkpoint settings.')}</span>
      <button type="button" className="dsw-btn-secondary" onClick={() => { setError(null); setReload(n => n + 1) }}>{tr('重试', 'Retry')}</button>
    </div>}
    {settings && !settings.available && <p className="dsw-muted">{tr('插件市场已停用工程架构图，无法开启检查点记录。', 'Project Architecture is disabled in Plugin Market, so checkpoint capture cannot be enabled.')}</p>}
    {error === 'save' && <p role="alert">{tr('无法保存检查点设置，请重试。', 'Could not save checkpoint settings. Try again.')}</p>}
  </div>
}
