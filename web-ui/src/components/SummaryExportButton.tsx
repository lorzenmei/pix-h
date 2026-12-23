import { useId, useMemo, useState } from 'react'
import { FileDown } from 'lucide-react'
import type { conversationTimeline } from '../api/turns'
import { tr, useLanguage } from '../i18n'
import { PixDialog } from './PixDialog'
import { exportableSummaryTurns, formatSummary, type SummaryExportFile, type SummaryFormat } from './summaryExport'
import { railExcerpt } from './turnRailData'
import './SummaryExportButton.css'

interface Props {
  timeline: ReturnType<typeof conversationTimeline>
  activeTurn?: string
  historyPhase?: 'ready' | 'loading' | 'failed'
  onRetryHistory?: () => void
  onLoadEarlier?: () => void
  loadingEarlier?: boolean
  onToast?: (message: string) => void
}

function downloadSummary(file: SummaryExportFile) {
  const type = file.format === 'md' ? 'text/markdown' : 'text/html'
  const url = URL.createObjectURL(new Blob([file.content], { type: `${type};charset=utf-8` }))
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `Pix-H-summary.${file.format}`
  anchor.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function SummaryExportButton(props: Props) {
  const [open, setOpen] = useState(false)
  const label = tr('导出总结', 'Export summary')
  return <>
    <button type="button" className="dsw-icon-btn" title={label} aria-label={label} aria-haspopup="dialog"
      onClick={() => setOpen(true)}><FileDown size={16} aria-hidden="true" /></button>
    {open && <SummaryExportDialog {...props} title={label} onClose={() => setOpen(false)} />}
  </>
}

function SummaryExportDialog({ timeline, activeTurn, historyPhase, loadingEarlier, onLoadEarlier, onRetryHistory, onToast, title, onClose }:
  Props & { title: string; onClose: () => void }) {
  const turnField = useId()
  const formatField = useId()
  const en = useLanguage() === 'en'
  const turns = useMemo(() => exportableSummaryTurns(timeline, activeTurn), [timeline, activeTurn])
  const [selectedId, setSelectedId] = useState(() => turns[0]?.id || '')
  const [format, setFormat] = useState<SummaryFormat>('md')
  const [saving, setSaving] = useState(false)
  const [failed, setFailed] = useState(false)
  const selected = turns.find(turn => turn.id === selectedId) ?? turns[0]
  const close = () => { if (!saving) onClose() }

  async function save() {
    if (!selected || saving) return
    setFailed(false)
    setSaving(true)
    try {
      const file = formatSummary(selected.reply, format, en ? 'en' : 'zh')
      if (window.pixDesktop?.saveSummary) {
        const result = await window.pixDesktop.saveSummary(file)
        if (!result) return
        onToast?.(`${tr('已导出', 'Exported')} ${result.filename}`)
      } else {
        downloadSummary(file)
        onToast?.(tr('已发起下载', 'Download started'))
      }
      onClose()
    } catch {
      setFailed(true)
    } finally {
      setSaving(false)
    }
  }

  return <PixDialog title={title} onClose={close}>
    <form className="pix-summary-export dsw-plugin-stack" onSubmit={e => { e.preventDefault(); void save() }}>
      <p className="dsw-muted">{tr('导出当前会话中所选回合的最终回复，不包含思考过程或工具日志。',
        'Export the selected turn’s final reply, without reasoning or tool logs.')}</p>
      {selected ? <>
        <label htmlFor={turnField}>{tr('对话回合', 'Conversation turn')}</label>
        <select id={turnField} className="dsw-input" value={selected.id} disabled={saving} onChange={e => setSelectedId(e.target.value)}>
          {turns.map(({ id, prompt, at }) => <option key={id} value={id}>
            {`${at ? `${new Date(at).toLocaleString(en ? 'en' : 'zh-CN')} · ` : ''}${railExcerpt(prompt, 64) || tr('无文字提问', 'No text prompt')}`}
          </option>)}
        </select>
        <p className="pix-summary-preview">{railExcerpt(selected.reply, 220)}</p>
      </> : <p className="dsw-muted" role="status">{historyPhase === 'loading'
        ? tr('正在加载最近对话', 'Loading recent messages')
        : historyPhase === 'failed' ? tr('历史记录加载失败', 'History failed to load')
          : tr('当前没有可导出的最终回复。', 'No final replies to export yet.')}</p>}
      {historyPhase === 'failed' && onRetryHistory && <button type="button" className="dsw-ghost-sm" disabled={saving}
        onClick={onRetryHistory}>{tr('重新加载历史记录', 'Retry loading history')}</button>}
      {onLoadEarlier && <button type="button" className="dsw-ghost-sm" disabled={saving || loadingEarlier} onClick={onLoadEarlier}>
        {loadingEarlier ? tr('正在加载更早对话', 'Loading earlier messages') : tr('加载更早对话', 'Load earlier messages')}
      </button>}
      <label htmlFor={formatField}>{tr('文件格式', 'File format')}</label>
      <select id={formatField} className="dsw-input" value={format} disabled={saving}
        onChange={e => setFormat(e.target.value === 'html' ? 'html' : 'md')}>
        <option value="md">Markdown (.md)</option>
        <option value="html">HTML (.html)</option>
      </select>
      {failed && <p role="alert">{tr('无法保存总结，请检查保存位置或换一个目录后重试。', 'Could not save the summary. Check the save location or try a different folder.')}</p>}
      <footer>
        <button type="button" className="dsw-btn-secondary" disabled={saving} onClick={close}>{tr('取消', 'Cancel')}</button>
        <button type="submit" className="dsw-btn-primary" disabled={saving || !selected}>
          {saving ? tr('正在导出', 'Exporting') : tr('导出', 'Export')}
        </button>
      </footer>
    </form>
  </PixDialog>
}
