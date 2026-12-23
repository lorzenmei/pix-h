import { useEffect, useState } from 'react'
import { Bot, RefreshCw } from 'lucide-react'
import { tr, useLanguage } from '../i18n'
import { activeSubagent, useSubagentInspector, useSubagentResult, type SubagentDetail, type SubagentSummary } from './useSubagentInspector'

function ResultSection({ sessionFile, detail }: { sessionFile: string; detail: SubagentDetail }) {
  const { expanded, busy, status, request } = useSubagentResult(sessionFile, detail)
  const partial = detail.storageTruncated
  return (
    <div className="pix-sa-section pix-sa-result" aria-busy={busy}>
      <div className="pix-sa-label">{tr('输出结果', 'Output')}</div>
      {partial && <div className="pix-sa-notice">{tr('超出本地保存上限，结果已截断。仅可查看和复制已保存的部分。', 'Local size limit reached. Only the saved portion can be viewed or copied.')}</div>}
      {!partial && detail.callbackTruncated && <div className="pix-sa-notice">{tr('回传给主智能体的结果已截断，完整结果保存在本地。', 'The response to the parent was truncated. The full result is saved locally.')}</div>}
      {!partial && !detail.callbackTruncated && detail.outputTruncated && !expanded && (
        <div className="pix-sa-notice">{tr('预览已截断，完整结果保存在本地。', 'Preview truncated. The full result is saved locally.')}</div>
      )}
      <div className="pix-sa-actions">
        {detail.outputTruncated && <button type="button" className="dsw-ghost-sm" aria-expanded={Boolean(expanded)} disabled={busy} onClick={() => void request(false)}>
          {expanded ? tr('收起结果', 'Collapse result') : partial ? tr('查看已保存部分', 'View saved portion') : tr('查看完整结果', 'View full result')}
        </button>}
        <button type="button" className="dsw-ghost-sm" disabled={busy} onClick={() => void request(true)}>
          {partial ? tr('复制已保存部分', 'Copy saved portion') : tr('复制完整结果', 'Copy full result')}
        </button>
        <span role="status" className="dsw-muted">{busy ? tr('正在读取…', 'Loading…') : status}</span>
      </div>
      <pre className={`pix-sa-pre${expanded ? ' pix-sa-expanded' : ''}`} tabIndex={0}>{expanded || detail.output}</pre>
    </div>
  )
}

function RetryCountdown({ retry }: { retry: NonNullable<SubagentSummary['retry']> }) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    const tick = () => setNow(Date.now())
    tick()
    const timer = window.setInterval(tick, 1000)
    return () => window.clearInterval(timer)
  }, [retry.nextAt])
  const seconds = Math.max(0, Math.ceil((retry.nextAt - now) / 1000))
  return <div className="dsw-muted" role="status">{tr('重试 {attempt}/{max} · 约 {seconds} 秒后继续', 'Retry {attempt}/{max} · resuming in ~{seconds}s')
    .replace('{attempt}', String(retry.attempt)).replace('{max}', String(retry.maxRetries)).replace('{seconds}', String(seconds))}</div>
}

function statusText(status: string, turns: number, maxTurns: number): string {
  if (status === 'running') return `● ${tr('运行中', 'Running')} (${turns}/${maxTurns || 60})`
  if (status === 'completed' || status === 'done') return `✓ ${tr('已完成', 'Completed')}`
  if (status === 'error' || status === 'failed') return `✗ ${tr('出错', 'Error')}`
  return status || '—'
}

export function SubagentInspectorPanel({
  sessionFile,
  candidateIds,
}: {
  sessionFile: string
  candidateIds: readonly string[]
}) {
  useLanguage()
  const { list, detail, selectedId, showArchived, loading, saving, error, select, toggleArchived, refresh, archiveAction } =
    useSubagentInspector(sessionFile, candidateIds)
  const archived = showArchived ? list.archived || [] : []
  const singledOut = detail && ![...list.agents, ...archived].some(agent => agent.id === detail.id) ? detail : undefined
  const isArchived = Boolean(detail && !list.agents.some(agent => agent.id === detail.id) && !activeSubagent(detail.status))
  const option = (agent: SubagentSummary) => <option key={agent.id} value={agent.id}>
    {`[${agent.role || 'subagent'}] ${agent.name || agent.id} · ${agent.retry ? tr('重试中', 'Retrying') : statusText(agent.status, agent.turns, agent.maxTurns)}`}
  </option>

  if (!sessionFile) {
    return (
      <div className="dsw-surface-card dsw-muted">
        {tr('请先选择或开始一个对话以查看子智能体详情。', 'Select or start a chat to inspect subagents.')}
      </div>
    )
  }

  return (
    <div className="dsw-plugin-stack pix-subagent-panel">
      <div className="dsw-surface-card dsw-plugin-stack" style={{ gap: 8 }}>
        <div className="dsw-row-between">
          <span className="dsw-row-gap">
            <Bot size={15} color="var(--dsw-alias-accent)" />
            <strong className="dsw-card-title">{tr('子智能体检视', 'Subagent Inspector')}</strong>
          </span>
          <button
            type="button"
            className="dsw-icon-btn"
            title={tr('刷新', 'Refresh')}
            onClick={refresh}
          >
            <RefreshCw size={13} />
          </button>
        </div>

        <button type="button" className="dsw-ghost-sm" aria-pressed={showArchived} onClick={toggleArchived}>
          {showArchived ? tr('收起归档', 'Hide archived') : tr('显示归档', 'Show archived')} ({list.archivedCount || 0})
        </button>
        {(list.agents.length > 0 || archived.length > 0 || singledOut) && (
          <select
            className="composer-select"
            style={{ maxWidth: '100%' }}
            aria-label={tr('选择子智能体', 'Select subagent')}
            value={selectedId}
            onChange={e => select(e.target.value)}
          >
            {singledOut && option(singledOut)}
            {list.agents.length > 0 && <optgroup label={tr('当前与近期', 'Active and recent')}>{list.agents.map(option)}</optgroup>}
            {archived.length > 0 && <optgroup label={tr('归档与隐藏', 'Archived and hidden')}>{archived.map(option)}</optgroup>}
          </select>
        )}

        {error && <div className="chat-error" role="alert">{error}</div>}
        {!list.agents.length && !archived.length && !singledOut && !error && (
          <div className="dsw-muted">{list.archivedCount ? tr('较早记录在归档中。', 'Older records are in the archive.')
            : tr('当前对话暂无可检视的子智能体快照。', 'No subagent snapshots found for this chat yet.')}</div>
        )}
        {list.limited && <div className="dsw-muted">{tr('列表仅扫描近期记录；也可从历史回合打开指定子智能体。', 'The list scans recent records only; open an exact subagent from its historical turn.')}</div>}
      </div>

      {detail && (
        <div className="dsw-surface-card dsw-plugin-stack" style={{ gap: 8 }}>
          <div className="dsw-row-between">
            <strong>{detail.name || detail.id}</strong>
            <span className="dsw-tag" data-status={detail.status}>
              {detail.retry ? tr('重试中', 'Retrying') : statusText(detail.status, detail.turns, detail.maxTurns)}
            </span>
          </div>
          <div className="dsw-muted">
            {[detail.role, detail.model].filter(Boolean).join(' · ')} · {tr('轮次', 'Turns')}: {detail.turns}/{detail.maxTurns || 60} · {tr('工具', 'Tools')}: {detail.toolCallsCount} · {Math.round((detail.elapsedMs || 0) / 100) / 10}s
          </div>
          {detail.retry && <RetryCountdown retry={detail.retry} />}
          {!activeSubagent(detail.status) && <div className="dsw-row-gap">
            {isArchived && <button type="button" className="dsw-ghost-sm" disabled={saving} onClick={() => void archiveAction(false)}>{tr('恢复显示', 'Restore')}</button>}
            {!detail.hidden && <button type="button" className="dsw-ghost-sm" disabled={saving} onClick={() => void archiveAction(true)}>{tr('隐藏', 'Hide')}</button>}
          </div>}
          {detail.task && (
            <div className="pix-sa-section">
              <div className="pix-sa-label">{tr('任务目标', 'Task')}</div>
              <pre className="pix-sa-pre">{detail.task}</pre>
            </div>
          )}
          {detail.transcript.length > 0 && (
            <div className="pix-sa-section">
              <div className="pix-sa-label">{tr('执行轨迹', 'Transcript')} ({detail.transcript.length})</div>
              <div className="pix-sa-transcript">
                {detail.transcript.map((entry, idx) => (
                  <div key={idx} className="pix-sa-entry">
                    <div className="pix-sa-entry-head">
                      <strong>{entry.toolName || entry.role}</strong>
                      {entry.pending && <span className="dsw-tag">{tr('执行中', 'Working')}</span>}
                    </div>
                    {entry.text && <pre className="pix-sa-pre">{entry.text}</pre>}
                  </div>
                ))}
              </div>
            </div>
          )}
          {detail.output && <ResultSection sessionFile={sessionFile} detail={detail} />}
          {detail.error && <div className="chat-error" role="status">{detail.error}</div>}
          {loading && <div className="dsw-muted">{tr('正在加载', 'Loading')}</div>}
        </div>
      )}
    </div>
  )
}
