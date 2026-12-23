import {tr} from '../i18n'
import React, { useEffect, useState } from 'react'
import { KeyRound, Plus, Trash2 } from 'lucide-react'
import { apiDelete, apiGet, apiPost } from '../api/client'
import { CredentialDialog, type CredentialProps } from './CredentialDialog'
import { PixDialog } from './PixDialog'

interface ExpertInfo {
  name: string
  builtin: boolean
  description: string
  model: string
  tools: string[]
  maxTurns: number
}

export function SettingsPage({
  initial = 'auth', onDelegateExpert, onToast, ...credentials
}: Omit<CredentialProps, 'onExperts'> & {
  initial?: 'auth' | 'experts'
  onDelegateExpert: (expertName: string) => void
  onToast: (m: string) => void
}) {
  const [section, setSection] = useState<'auth' | 'experts'>(initial)
  const [experts, setExperts] = useState<ExpertInfo[]>([])
  const [expName, setExpName] = useState('')
  const [expDesc, setExpDesc] = useState('')
  const [expModel, setExpModel] = useState('auto')
  const [expTools, setExpTools] = useState('read,grep,find,ls')
  const [expPrompt, setExpPrompt] = useState('')

  async function loadExperts() {
    const res = await apiGet<{ experts: ExpertInfo[] }>('/api/experts')
    setExperts(res.experts || [])
  }

  useEffect(() => {
    if (section === 'experts') void loadExperts().catch(() => onToast(tr('无法读取专家列表。', 'Could not load the expert list.')))
  }, [onToast, section])

  async function addExpert(e: React.FormEvent) {
    e.preventDefault()
    if (!expName.trim() || !expDesc.trim()) return
    await apiPost('/api/experts', {
      name: expName.trim(),
      description: expDesc.trim(),
      model: expModel.trim() || 'auto',
      tools: expTools.split(',').map((s) => s.trim()).filter(Boolean),
      appendSystemPrompt: expPrompt.trim(),
    })
    setExpName('')
    setExpDesc('')
    setExpPrompt('')
    onToast('已保存子代理专家预设')
    await loadExperts()
  }

  async function removeExpert(name: string) {
    await apiDelete(`/api/experts/${encodeURIComponent(name)}`)
    onToast(`已删除专家 ${name}`)
    await loadExperts()
  }

  if (section === 'auth') return <CredentialDialog {...credentials} onExperts={() => setSection('experts')} />
  return (
    <PixDialog title={tr('子代理专家', 'Experts')} onClose={credentials.onBack}>
      <div className="market-page">
        <div className="market-inner">
          <button className="dsw-btn-secondary" onClick={() => setSection('auth')}>
            <KeyRound size={13} />{tr('API 密钥与接入点管理', 'API keys and endpoints')}
          </button>
          <form className="dsw-surface-card dsw-plugin-stack" onSubmit={addExpert}>
            <span className="dsw-card-title">{tr("新增自定义子代理专家（写入 ~/.pi/pix/subagents.json）","Create an expert (~/.pi/pix/subagents.json)")}</span>
            <div className="dsw-row-gap">
              <input className="dsw-input" style={{ maxWidth: 200 }} placeholder="专家名，如 security-auditor" value={expName} onChange={(e) => setExpName(e.target.value)} />
              <input className="dsw-input" placeholder="职责描述" value={expDesc} onChange={(e) => setExpDesc(e.target.value)} />
            </div>
            <div className="dsw-row-gap">
              <input className="dsw-input" style={{ maxWidth: 200 }} placeholder="模型 (auto 或 provider/id)" value={expModel} onChange={(e) => setExpModel(e.target.value)} />
              <input className="dsw-input" placeholder="工具白名单 (逗号分隔: read,grep,find,bash)" value={expTools} onChange={(e) => setExpTools(e.target.value)} />
            </div>
            <textarea className="dsw-textarea" rows={2} placeholder={tr("专属系统提示词","Expert instructions")} value={expPrompt} onChange={(e) => setExpPrompt(e.target.value)} />
            <button className="dsw-btn-primary" type="submit" style={{ alignSelf: 'flex-start' }}>
              <Plus size={14} />
              <span>{tr("保存专家","Save expert")}</span>
            </button>
          </form>

          <div className="market-grid">
            {experts.map((ex) => (
              <div key={ex.name} className="dsw-surface-card dsw-plugin-stack">
                <div className="dsw-row-between">
                  <strong style={{ fontSize: 13 }}>{ex.name}</strong>
                  <span className="dsw-tag">{ex.builtin ? '内置' : '自定义'}</span>
                </div>
                <div className="dsw-muted">{ex.description}</div>
                <div className="dsw-muted" style={{ fontSize: 11 }}>
                  模型: {typeof ex.model === 'string' ? ex.model : 'custom'} · 工具: {(ex.tools || []).join(', ')}
                </div>
                <div className="dsw-row-gap">
                  <button className="dsw-btn-secondary" onClick={() => onDelegateExpert(ex.name)}>
                    填入委派指令
                  </button>
                  {!ex.builtin && (
                    <button className="dsw-icon-btn" title="删除" onClick={() => removeExpert(ex.name)}>
                      <Trash2 size={14} color="var(--dsw-alias-danger)" />
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </PixDialog>
  )
}
