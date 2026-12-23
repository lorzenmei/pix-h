import { useEffect, useRef, useState } from 'react'
import { AlertCircle, CheckCircle2, Clock, Sparkles, XCircle } from 'lucide-react'
import { tr, useLanguage } from '../i18n'
import type { ModelItem } from '../api/client'
import type { PluginManifest } from '../kernel/pluginLoader'
import { PixDialog } from './PixDialog'
import './AdaptProgressDialog.css'

export interface AdaptDraft {
  manifest: PluginManifest
  client_tsx: string
  skill_md: string
  audit: { ok: boolean; errors: string[]; warnings: string[]; level?: number }
  evidence_summary: string
  model: string
  repaired: boolean
}

export interface AdaptJobStep {
  ts: number
  stage: string
  message: string
  detail?: string
}

export interface AdaptJobState {
  id: string
  status: 'running' | 'done' | 'error' | 'cancelled'
  stage: string
  model: string
  evidence_summary: string
  elapsed_ms: number
  steps: AdaptJobStep[]
  result?: AdaptDraft
  error?: string
}

interface AdaptProgressDialogProps {
  job: AdaptJobState
  elapsedMs: number
  sourceLabel: string
  draft: AdaptDraft | null
  edited: boolean
  approved: boolean
  installing: boolean
  cancelling: boolean
  installError: string
  models: ModelItem[]
  onChangeTsx: (nextTsx: string) => void
  onToggleApproved: (checked: boolean) => void
  onInstall: () => void
  onCancel: () => void
  /** Retry with a (possibly different) model; `undefined` keeps the default selection. */
  onRetry: (modelKey: string | undefined) => void
  onClose: () => void
}

function stageLabel(stage: string): string {
  switch (stage) {
    case 'evidence':
      return tr('核验资料', 'Evidence')
    case 'model':
      return tr('选定模型', 'Model')
    case 'generate':
      return tr('AI 生成', 'Generate')
    case 'compile':
      return tr('编译审计', 'Compile')
    case 'repair':
      return tr('自动修复', 'Repair')
    case 'done':
      return tr('已完成', 'Done')
    case 'cancelled':
      return tr('已取消', 'Cancelled')
    case 'error':
      return tr('失败', 'Error')
    default:
      return stage || tr('处理中', 'Running')
  }
}

function formatClock(ts: number): string {
  const d = new Date(ts)
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  const ss = String(d.getSeconds()).padStart(2, '0')
  return `${hh}:${mm}:${ss}`
}

const PHASE_ORDER = ['evidence', 'model', 'generate', 'compile', 'repair'] as const

export function AdaptProgressDialog({
  job,
  elapsedMs,
  sourceLabel,
  draft,
  edited,
  approved,
  installing,
  cancelling,
  installError,
  models,
  onChangeTsx,
  onToggleApproved,
  onInstall,
  onCancel,
  onRetry,
  onClose,
}: AdaptProgressDialogProps) {
  useLanguage()
  const stepsRef = useRef<HTMLDivElement>(null)
  // Model chosen for a retry after failure. '' = automatic (default model).
  const [retryModel, setRetryModel] = useState('')
  // Preset the picker to the model that just failed so the user sees what to change.
  useEffect(() => {
    if (job.status === 'error' || job.status === 'cancelled') {
      const slash = job.model.indexOf('/')
      const provider = slash > 0 ? job.model.slice(0, slash) : ''
      const id = slash > 0 ? job.model.slice(slash + 1) : ''
      setRetryModel(provider && id ? `${provider}::${id}` : '')
    }
  }, [job.status, job.model, job.id])

  useEffect(() => {
    const el = stepsRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [job.steps.length])

  const isRunning = job.status === 'running'
  const isDone = job.status === 'done'
  const isCancelled = job.status === 'cancelled'
  const isError = job.status === 'error'
  const auditOk = Boolean(draft?.audit?.ok)

  const seenStages = new Set(job.steps.map((s) => s.stage))
  const showRepairPhase = seenStages.has('repair') || job.stage === 'repair' || Boolean(draft?.repaired)
  const phases = showRepairPhase ? PHASE_ORDER : PHASE_ORDER.slice(0, 4)
  const activePhaseIdx = phases.indexOf(job.stage as (typeof PHASE_ORDER)[number])

  function phaseState(phase: string, idx: number): 'active' | 'done' | 'pending' {
    if (isDone) return seenStages.has(phase) || phase !== 'repair' ? 'done' : 'pending'
    if (isRunning && job.stage === phase) return 'active'
    if (activePhaseIdx > idx) return 'done'
    if (seenStages.has(phase) && job.stage !== phase) return 'done'
    return 'pending'
  }

  const latestStep = job.steps[job.steps.length - 1]
  const dialogTitle = isRunning
    ? tr('AI 插件改造中', 'Adapting plugin with AI')
    : isDone
      ? tr('AI 插件改造结果', 'AI plugin adaptation result')
      : isCancelled
        ? tr('AI 改造已取消', 'AI adaptation cancelled')
        : tr('AI 插件改造失败', 'AI plugin adaptation failed')

  const bannerTitle = isRunning
    ? latestStep?.message || tr('正在执行 AI 改造与 esbuild 校验', 'Running AI adaptation and esbuild checks')
    : isDone
      ? auditOk
        ? tr('esbuild 编译 & 安全校验通过', 'esbuild compile & security checks passed')
        : tr('草稿已生成，但未通过编译或安全校验', 'Draft generated, but compile or security checks failed')
      : isCancelled
        ? tr('已取消改造，未安装任何插件。', 'Adaptation cancelled. No plugin was installed.')
        : tr('AI 改造未完成', 'AI adaptation did not complete')

  const bannerSub = isRunning
    ? tr('实时同步后台编译与审计进度；可点击「后台运行」继续浏览市场。', 'Live progress from backend adaptation & esbuild audit. You can run this in the background.')
    : isDone && draft
      ? `${draft.manifest?.name || draft.manifest?.id} · ${(draft.manifest?.slots || []).join(', ') || tr('无 UI 槽位', 'No UI slots')}`
      : isError
        ? job.error || tr('请检查包名、网络或模型配置后重试。', 'Check package name, network, or model configuration and retry.')
        : tr('你可以调整需求或模型后重新发起改造。', 'Adjust your instructions or model and try again.')

  return (
    <PixDialog title={dialogTitle} onClose={onClose}>
      <div className="adapt-dialog-body">
        <div
          className="adapt-status-banner"
          data-status={job.status}
          data-audit-ok={isDone ? String(auditOk) : undefined}
        >
          <div className="adapt-status-left">
            {isRunning ? (
              <span className="adapt-spinner-ring" aria-hidden="true" />
            ) : isDone && auditOk ? (
              <CheckCircle2 size={20} color="var(--dsw-alias-accent)" />
            ) : isCancelled ? (
              <XCircle size={20} color="var(--dsw-alias-text-secondary)" />
            ) : (
              <AlertCircle size={20} color="var(--dsw-alias-text-secondary)" />
            )}
            <div className="adapt-status-text">
              <div className="adapt-status-title">{bannerTitle}</div>
              <div className="adapt-status-sub">{bannerSub}</div>
            </div>
          </div>
          <span className="adapt-elapsed" title={tr('已耗时', 'Elapsed')}>
            <Clock size={12} />
            <span>{(elapsedMs / 1000).toFixed(1)}s</span>
          </span>
        </div>

        <div className="adapt-meta-grid">
          <div className="adapt-meta-item">
            <span className="adapt-meta-label">{tr('来源 / 核验摘要', 'Source / evidence summary')}</span>
            <span className="adapt-meta-value">{job.evidence_summary || sourceLabel}</span>
          </div>
          <div className="adapt-meta-item">
            <span className="adapt-meta-label">{tr('改造模型', 'Adaptation model')}</span>
            <span className="adapt-meta-value">
              {job.model || tr('正在选择可用模型', 'Selecting available model')}
            </span>
          </div>
        </div>

        <div className="adapt-phases" aria-label={tr('改造阶段', 'Adaptation phases')}>
          {phases.map((phase, idx) => (
            <span key={phase} className="adapt-phase-pill" data-state={phaseState(phase, idx)}>
              <span className="adapt-phase-dot" />
              <span>
                {idx + 1}. {stageLabel(phase)}
              </span>
            </span>
          ))}
        </div>

        <div className="adapt-steps-box" ref={stepsRef} role="log" aria-live="polite">
          {job.steps.map((step, idx) => (
            <div key={`${step.ts}-${idx}`} className="adapt-step-row">
              <span className="adapt-step-time">{formatClock(step.ts)}</span>
              <span className="adapt-step-stage" data-stage={step.stage}>
                {stageLabel(step.stage)}
              </span>
              <div className="adapt-step-content">
                <div>{step.message}</div>
                {step.detail && <pre className="adapt-step-detail">{step.detail}</pre>}
              </div>
            </div>
          ))}
        </div>

        {isError && job.error && (
          <div className="adapt-alert-box" role="alert">
            {job.error}
          </div>
        )}

        {(isError || isCancelled) && (
          <div className="adapt-retry-panel">
            <label className="adapt-retry-label" htmlFor="adapt-retry-model">
              {isError ? tr('换个模型重新改造', 'Retry with a different model') : tr('重新改造所用模型', 'Model for retry')}
            </label>
            <div className="adapt-retry-row">
              <select
                id="adapt-retry-model"
                className="composer-select adapt-retry-select"
                value={retryModel}
                onChange={(e) => setRetryModel(e.target.value)}
              >
                <option value="">{tr('自动（使用当前默认模型）', 'Use default model')}</option>
                {models.map((m) => (
                  <option key={`${m.provider}::${m.id}`} value={`${m.provider}::${m.id}`}>
                    {m.id} ({m.provider})
                  </option>
                ))}
              </select>
              <button
                type="button"
                className="dsw-btn-primary"
                onClick={() => onRetry(retryModel || undefined)}
              >
                <Sparkles size={14} />
                <span>{isError ? tr('用此模型重新改造', 'Retry with this model') : tr('重新改造', 'Retry adaptation')}</span>
              </button>
            </div>
            <div className="dsw-muted">
              {isError
                ? tr('模型多次截断或输出不完整时，建议选择输出上限更高（长上下文）的模型；网络下载失败则与模型无关。', 'If the model kept truncating its output, pick a model with a larger output limit; download failures are model-independent.')
                : tr('将沿用同一来源与定制说明重新发起改造。', 'Restarts adaptation with the same source and instructions.')}
            </div>
          </div>
        )}

        {isDone && draft && (
          <section className="adapt-draft-panel">
            <div className="adapt-draft-header">
              <div className="dsw-row-gap" style={{ flexWrap: 'wrap' }}>
                <CheckCircle2
                  size={15}
                  color={auditOk ? 'var(--dsw-alias-accent)' : 'var(--dsw-alias-text-secondary)'}
                />
                <strong>{draft.manifest?.name || draft.manifest?.id}</strong>
                <span className={auditOk && !edited ? 'dsw-tag' : 'adapt-badge-neutral'}>
                  {edited
                    ? tr('已修改，安装时重新校验', 'Edited; rechecked on install')
                    : auditOk
                      ? tr('esbuild 编译 & 安全校验通过', 'esbuild compile & security checks passed')
                      : tr('未通过校验', 'Checks failed')}
                </span>
                {draft.repaired && (
                  <span className="adapt-badge-neutral">{tr('已自动修复编译', 'Auto-repaired compile')}</span>
                )}
              </div>
              <span className="dsw-muted">
                ID: <code>{draft.manifest?.id}</code>
              </span>
            </div>

            <div className="dsw-muted">
              {draft.evidence_summary} · {tr('模型', 'Model')}: {draft.model} · {tr('槽位', 'Slots')}:{' '}
              {(draft.manifest?.slots || []).join(', ') || tr('无', 'None')}
            </div>

            {draft.audit?.errors?.length > 0 && (
              <div className="adapt-alert-box" role="alert">
                {draft.audit.errors.join('\n')}
              </div>
            )}

            {draft.audit?.warnings?.length > 0 && (
              <div className="dsw-muted">{draft.audit.warnings.join('\n')}</div>
            )}

            {installError && (
              <div className="adapt-alert-box" role="alert">
                {installError}
              </div>
            )}

            <textarea
              aria-label="client.tsx"
              className="code-editor"
              disabled={installing}
              value={draft.client_tsx}
              onChange={(e) => onChangeTsx(e.target.value)}
            />

            {draft.skill_md && (
              <details>
                <summary className="dsw-muted">
                  {tr('展开审阅随插件安装的 SKILL.md', 'Review SKILL.md installed with this plugin')}
                </summary>
                <textarea aria-label="SKILL.md" className="code-editor" readOnly value={draft.skill_md} />
              </details>
            )}

            <label className="adapt-review-check">
              <input
                type="checkbox"
                disabled={installing || !auditOk}
                checked={approved}
                onChange={(e) => onToggleApproved(e.target.checked)}
              />
              <span>
                {tr(
                  '我已审阅此草稿。Pix 插件在宿主中运行，静态检查不是沙箱。',
                  'I reviewed this draft. Pix plugins run in the host; static checks are not a sandbox.'
                )}
              </span>
            </label>
          </section>
        )}

        <div className="adapt-dialog-footer">
          {isRunning ? (
            <>
              <button type="button" className="dsw-btn-secondary" onClick={onClose}>
                {tr('后台运行', 'Run in background')}
              </button>
              <button
                type="button"
                className="dsw-btn-secondary"
                disabled={cancelling}
                onClick={onCancel}
              >
                {cancelling ? tr('正在取消', 'Cancelling') : tr('取消改造', 'Cancel adaptation')}
              </button>
            </>
          ) : isDone && draft ? (
            <>
              <button type="button" className="dsw-btn-secondary" onClick={onClose}>
                {tr('关闭（保留草稿）', 'Close (keep draft)')}
              </button>
              <button
                type="button"
                className="dsw-btn-primary"
                disabled={!approved || !auditOk || installing}
                onClick={onInstall}
              >
                <Sparkles size={14} />
                <span>{installing ? tr('安装中', 'Installing') : tr('热安装并立即挂载', 'Hot-install & mount')}</span>
              </button>
            </>
          ) : (
            <>
              <button type="button" className="dsw-btn-secondary" onClick={onClose}>
                {tr('关闭', 'Close')}
              </button>
            </>
          )}
        </div>
      </div>
    </PixDialog>
  )
}
