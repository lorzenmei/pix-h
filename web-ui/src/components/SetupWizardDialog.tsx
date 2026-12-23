import { useCallback, useEffect, useState } from 'react'
import { CheckCircle2, KeyRound, RefreshCw, Terminal, XCircle } from 'lucide-react'
import { apiGet, apiPost } from '../api/client'
import { tr } from '../i18n'

interface SetupStatus {
  pi_installed: boolean
  pi_path: string
  node_installed: boolean
  npm_installed: boolean
  has_providers: boolean
  has_default_model: boolean
  default_model: { provider: string; id: string } | null
}

export function SetupWizardDialog({
  onOpenAuth,
  onOpenCodexSync,
  onDone,
  onToast,
}: {
  onOpenAuth: () => void
  onOpenCodexSync: () => void
  onDone: () => void
  onToast: (msg: string) => void
}) {
  const [status, setStatus] = useState<SetupStatus | null>(null)
  const [step, setStep] = useState<1 | 2 | 3>(1)
  const [installing, setInstalling] = useState(false)
  const [installLog, setInstallLog] = useState('')

  const refresh = useCallback(async () => {
    try {
      const s = await apiGet<SetupStatus>('/api/setup/status')
      setStatus(s)
      return s
    } catch {
      onToast(tr('检测运行环境失败。', 'Could not inspect environment.'))
      return null
    }
  }, [onToast])

  useEffect(() => {
    void refresh()
  }, [refresh])

  async function installPi() {
    setInstalling(true)
    setInstallLog('$ npm install -g @earendil-works/pi-coding-agent\n')
    try {
      const res = await apiPost<{ ok: boolean; log: string; error?: string }>('/api/setup/install-pi', {})
      setInstallLog(res.log || res.error || '')
      await refresh()
      if (res.ok) onToast(tr('Pi CLI 安装完成！', 'Pi CLI installed!'))
      else onToast(res.error || tr('安装未完成，请检查日志。', 'Installation incomplete.'))
    } catch (err: any) {
      onToast(String(err?.message || tr('安装失败。', 'Install failed.')))
    } finally {
      setInstalling(false)
    }
  }

  const badge = (ok: boolean | undefined, okText: string, failText: string) => (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, color: ok ? 'var(--pix-status-ok)' : 'var(--dsw-alias-danger)' }}>
      {ok ? <CheckCircle2 size={15} /> : <XCircle size={15} />}
      <span>{ok ? okText : failText}</span>
    </span>
  )

  return (
    <div className="dsw-plugin-stack">
      <div className="advanced-tabs">
        <button type="button" className="dsw-btn-secondary" aria-pressed={step === 1} onClick={() => setStep(1)}>
          {tr('1. 环境检测', '1. Detect')}
        </button>
        <button type="button" className="dsw-btn-secondary" aria-pressed={step === 2} onClick={() => setStep(2)}>
          {tr('2. 安装 Pi CLI', '2. Install Pi')}
        </button>
        <button type="button" className="dsw-btn-secondary" aria-pressed={step === 3} onClick={() => setStep(3)}>
          {tr('3. 密钥与模型', '3. Credentials')}
        </button>
      </div>

      {step === 1 && (
        <div className="dsw-surface-card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <div><strong>Node.js:</strong> {badge(status?.node_installed, tr('已安装', 'Installed'), tr('未检测到', 'Missing'))}</div>
          <div><strong>npm:</strong> {badge(status?.npm_installed, tr('已就绪', 'Ready'), tr('未检测到', 'Missing'))}</div>
          <div>
            <strong>Pi CLI:</strong>{' '}
            {badge(status?.pi_installed, tr('已安装', 'Installed'), tr('未检测到', 'Not found'))}
            {status?.pi_path && <div className="dsw-muted" style={{ fontSize: 11.5, marginTop: 4 }}><code>{status.pi_path}</code></div>}
          </div>
          <div className="dsw-row-gap" style={{ justifyContent: 'space-between', marginTop: 6 }}>
            <button type="button" className="dsw-btn-secondary" onClick={() => void refresh()}>
              <RefreshCw size={13} />{tr('重新检测', 'Re-check')}
            </button>
            <button
              type="button"
              className="dsw-btn-primary"
              onClick={() => setStep(status?.pi_installed ? 3 : 2)}
            >
              {status?.pi_installed ? tr('已就绪，配置凭据 →', 'Ready, Credentials →') : tr('下一步：安装 Pi →', 'Next: Install Pi →')}
            </button>
          </div>
        </div>
      )}

      {step === 2 && (
        <div className="dsw-surface-card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <div>{tr('执行 npm install -g @earendil-works/pi-coding-agent', 'Run npm install -g @earendil-works/pi-coding-agent')}</div>
          <div className="dsw-row-gap">
            <button type="button" className="dsw-btn-primary" disabled={installing || !status?.npm_installed} onClick={() => void installPi()}>
              <Terminal size={13} />{installing ? tr('正在安装', 'Installing') : tr('一键安装 Pi CLI', 'Install Pi CLI')}
            </button>
            <a className="dsw-btn-secondary" href="https://nodejs.org/zh-download" target="_blank" rel="noreferrer">
              {tr('下载 Node.js LTS', 'Download Node.js')}
            </a>
          </div>
          {installLog && <pre className="pix-sa-pre" style={{ maxHeight: 180 }}>{installLog}</pre>}
          <div className="dsw-row-gap" style={{ justifyContent: 'flex-end' }}>
            <button type="button" className="dsw-btn-primary" onClick={() => setStep(3)}>
              {tr('下一步：配置模型凭据 →', 'Next: Credentials →')}
            </button>
          </div>
        </div>
      )}

      {step === 3 && (
        <div className="dsw-surface-card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <div><strong>{tr('API 凭据:', 'Providers:')}</strong> {badge(status?.has_providers, tr('已配置', 'Configured'), tr('尚未配置', 'Not configured'))}</div>
          <div>
            <strong>{tr('默认模型:', 'Default Model:')}</strong>{' '}
            {badge(
              status?.has_default_model,
              status?.default_model ? `${status.default_model.provider}/${status.default_model.id}` : tr('已选择', 'Selected'),
              tr('未设置', 'Not set'),
            )}
          </div>
          <div className="dsw-row-gap" style={{ flexWrap: 'wrap' }}>
            <button type="button" className="dsw-btn-primary" onClick={onOpenAuth}>
              <KeyRound size={13} />{tr('配置 API Key / 接入点', 'Configure API Key / Endpoints')}
            </button>
            <button type="button" className="dsw-btn-secondary" onClick={onOpenCodexSync}>
              {tr('从 Codex 一键导入', 'Import from Codex')}
            </button>
            <button type="button" className="dsw-btn-secondary" onClick={onDone}>
              {tr('完成', 'Done')}
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
