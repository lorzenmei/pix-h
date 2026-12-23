import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { FileEdit, Redo2, Undo2 } from 'lucide-react'
import { apiPost } from '../api/client'
import { tr, useLanguage } from '../i18n'
import { diffClass } from './markdown'
import { PixDialog } from './PixDialog'
import './TurnChangesCard.css'

export interface TurnChangeFile {
  path: string
  name: string
  status: 'added' | 'deleted' | 'modified'
  additions: number
  deletions: number
  binary: boolean
  diff?: string
  diff_truncated?: boolean
}

export interface TurnChangeSummary {
  ids: string[]
  files: TurnChangeFile[]
  additions: number
  deletions: number
  reverted: boolean
  errors: string[]
}

export interface TurnChangesCardProps {
  changeIds: string[]
  sessionBusy?: boolean
  onToast?: (msg: string) => void
}

type HubListener = (ids: string[], source: symbol) => void
const changeHub = new Set<HubListener>()

function notifyChangeHub(ids: string[], source: symbol): void {
  changeHub.forEach(listener => listener(ids, source))
}

function renderSingleFileTitle(file: TurnChangeFile) {
  const key = file.status === 'added'
    ? tr('已添加 {name}', 'Added {name}')
    : file.status === 'deleted'
      ? tr('已删除 {name}', 'Deleted {name}')
      : tr('已编辑 {name}', 'Edited {name}')
  const marker = '{name}'
  const index = key.indexOf(marker)
  if (index < 0) return <>{key} <strong className="tcc-filename">{file.name}</strong></>
  return <>
    {key.slice(0, index)}
    <strong className="tcc-filename">{file.name}</strong>
    {key.slice(index + marker.length)}
  </>
}

function DiffLines({ text }: { text: string }) {
  const lines = useMemo(() => text.split('\n'), [text])
  return <pre className="pix-diff tcc-diff-pre"><code>
    {lines.map((line, index) => {
      const cls = diffClass(line)
      return <span key={index} className={cls ? `tcc-diff-line ${cls}` : 'tcc-diff-line'}>{line || ' '}</span>
    })}
  </code></pre>
}

export function TurnChangesCard({ changeIds, ...props }: TurnChangesCardProps) {
  const idsKey = changeIds.filter(Boolean).join('\n')
  const ids = useMemo(() => [...new Set(idsKey ? idsKey.split('\n') : [])], [idsKey])
  return ids.length ? <ChangeCard key={idsKey} ids={ids} {...props}/> : null
}

function ChangeCard({ ids, sessionBusy = false, onToast }: Omit<TurnChangesCardProps, 'changeIds'> & { ids: string[] }) {
  useLanguage()
  const cardRef = useRef<HTMLElement>(null)
  const dirty = useRef(true)
  const [visible, setVisible] = useState(typeof IntersectionObserver === 'undefined')
  const tokenRef = useRef<symbol>(Symbol('turn-changes-card'))
  const reqSeq = useRef(0)
  const detailSeq = useRef(0)

  const [summary, setSummary] = useState<TurnChangeSummary | null>(null)
  const [loadError, setLoadError] = useState('')
  const [actionError, setActionError] = useState('')
  const [toggling, setToggling] = useState(false)

  const [dialogOpen, setDialogOpen] = useState(false)
  const [detail, setDetail] = useState<TurnChangeSummary | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState('')
  const [selectedIndex, setSelectedIndex] = useState(0)

  const fetchSummary = useCallback(async () => {
    const seq = ++reqSeq.current
    try {
      const data = await apiPost<TurnChangeSummary>('/api/turn-changes/inspect', {
        ids,
        include_diffs: false,
      })
      if (seq !== reqSeq.current) return
      setSummary(data)
      setLoadError('')
    } catch (err: any) {
      if (seq !== reqSeq.current) return
      setSummary(null)
      setLoadError(err?.message || tr('无法读取本轮变更', 'Changes unavailable'))
    }
  }, [ids])

  const fetchDetail = useCallback(async () => {
    if (!ids.length) return
    const seq = ++detailSeq.current
    setDetailLoading(true)
    setDetailError('')
    try {
      const data = await apiPost<TurnChangeSummary>('/api/turn-changes/inspect', {
        ids,
        include_diffs: true,
      })
      if (seq !== detailSeq.current) return
      setDetail(data)
      setSummary(prev => prev ? { ...prev, reverted: data.reverted, errors: data.errors } : data)
      setSelectedIndex(prev => (data.files.length ? Math.min(prev, data.files.length - 1) : 0))
    } catch (err: any) {
      if (seq !== detailSeq.current) return
      setDetailError(err?.message || tr('无法读取本轮变更', 'Changes unavailable'))
    } finally {
      if (seq === detailSeq.current) setDetailLoading(false)
    }
  }, [ids])

  useEffect(() => {
    const card = cardRef.current
    if (!card || typeof IntersectionObserver === 'undefined') return
    const observer = new IntersectionObserver(entries => {
      setVisible(entries[entries.length - 1].isIntersecting)
    }, { rootMargin: '200px 0px' })
    observer.observe(card)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    if (visible && dirty.current) {
      dirty.current = false
      void fetchSummary()
    }
  }, [visible, fetchSummary])

  useEffect(() => {
    if (!dialogOpen) return
    void fetchDetail()
  }, [dialogOpen, fetchDetail])

  useEffect(() => {
    if (!ids.length) return
    const idSet = new Set(ids)
    const listener: HubListener = (changedIds, source) => {
      if (source === tokenRef.current) return
      if (changedIds.some(id => idSet.has(id))) {
        if (dialogOpen) void fetchDetail()
        else if (visible) void fetchSummary()
        else dirty.current = true
      }
    }
    changeHub.add(listener)
    return () => { changeHub.delete(listener) }
  }, [ids, visible, dialogOpen, fetchSummary, fetchDetail])

  const handleToggle = useCallback(async () => {
    const active = summary ?? detail
    if (!active || toggling || sessionBusy || !active.files.length || active.errors.length > 0) return
    setToggling(true)
    setActionError('')
    try {
      const updated = await apiPost<TurnChangeSummary>('/api/turn-changes/toggle', {
        ids,
        expected_reverted: active.reverted,
      })
      setSummary(updated)
      setDetail(prev => (prev ? { ...prev, reverted: updated.reverted, errors: updated.errors } : prev))
      notifyChangeHub(ids, tokenRef.current)
    } catch (err: any) {
      const detailMsg = err?.message || tr('无法撤销或恢复更改', 'Could not revert or restore changes')
      setActionError(detailMsg)
      onToast?.(`${tr('无法撤销或恢复更改', 'Could not revert or restore changes')}：${detailMsg}`)
    } finally {
      setToggling(false)
    }
  }, [summary, detail, toggling, sessionBusy, ids, onToast])

  if (!summary && !loadError) {
    return <section ref={cardRef} className="tcc-placeholder" aria-hidden="true"/>
  }
  if (summary && !summary.files.length && !summary.errors.length) return null

  const files = summary?.files ?? []
  const errors = summary?.errors ?? []
  const reverted = summary?.reverted ?? false
  const canToggle = !toggling && !sessionBusy && files.length > 0 && errors.length === 0
  const canInspect = files.length > 0 || errors.length > 0
  const toggleLabel = reverted ? tr('恢复更改', 'Restore') : tr('撤销更改', 'Revert')
  const toggleTitle = sessionBusy
    ? tr('该文件夹中有任务正在运行，请在任务结束后撤销或恢复更改。', 'A task is running in this folder. Wait for it to finish before reverting or restoring changes.')
    : toggleLabel

  const titleNode = loadError
    ? tr('无法读取本轮变更', 'Changes unavailable')
    : errors.length > 0
      ? tr('文件变更记录不完整', 'Changes partially captured')
      : files.length === 1
        ? renderSingleFileTitle(files[0])
        : tr('已更改 {n} 个文件', '{n} files changed').replace('{n}', String(files.length))

  const dialogData = detail ?? summary
  const dialogFiles = dialogData?.files ?? []
  const dialogErrors = dialogData?.errors ?? []
  const dialogReverted = dialogData?.reverted ?? reverted
  const selectedFile = dialogFiles[selectedIndex] ?? dialogFiles[0]

  return <>
    <section ref={cardRef} className="tcc-card" title={errors.length ? errors.join('\n') : loadError || undefined}>
      <div className="tcc-row">
        <div className="tcc-icon-box" aria-hidden="true">
          <FileEdit size={20}/>
        </div>
        <div className="tcc-info">
          <div className="tcc-title">
            {titleNode}
            {reverted && <> · {tr('已撤销', 'Reverted')}</>}
          </div>
          {summary && <div className="tcc-counts">
            <span className="tcc-add">+{summary.additions}</span>
            <span className="tcc-del">-{summary.deletions}</span>
          </div>}
        </div>
        <div className="tcc-actions">
          <button
            type="button"
            className="tcc-toggle-btn"
            disabled={!canToggle}
            title={toggleTitle}
            onClick={() => { void handleToggle() }}
          >
            {reverted ? <Redo2 size={15}/> : <Undo2 size={15}/>}
            <span>{toggleLabel}</span>
          </button>
          <button
            type="button"
            className="tcc-details-btn"
            disabled={!canInspect}
            onClick={() => { setActionError(''); setDialogOpen(true) }}
          >
            {tr('查看变更', 'View changes')}
          </button>
        </div>
      </div>
      {actionError && !dialogOpen && !onToast && <div className="tcc-inline-error" role="status">{actionError}</div>}
    </section>

    {dialogOpen && <PixDialog title={tr('本轮文件变更', 'Changes this round')} onClose={() => setDialogOpen(false)}>
      <div className="tcc-dialog">
        <div className="tcc-dialog-toolbar">
          <div className="tcc-dialog-summary">
            <span>
              {detailLoading && !detail
                ? tr('正在汇总文件变更', 'Summarizing file changes')
                : dialogFiles.length
                  ? tr('已更改 {n} 个文件', '{n} files changed').replace('{n}', String(dialogFiles.length))
                  : tr('本轮文件变更', 'Changes this round')}
            </span>
            {dialogData && <span className="tcc-counts">
              <span className="tcc-add">+{dialogData.additions}</span>
              <span className="tcc-del">-{dialogData.deletions}</span>
            </span>}
            {dialogReverted && <span className="tcc-badge">{tr('已撤销', 'Reverted')}</span>}
          </div>
          <button
            type="button"
            className="tcc-toggle-btn"
            disabled={!canToggle}
            title={toggleTitle}
            onClick={() => { void handleToggle() }}
          >
            {dialogReverted ? <Redo2 size={15}/> : <Undo2 size={15}/>}
            <span>{dialogReverted ? tr('恢复更改', 'Restore') : tr('撤销更改', 'Revert')}</span>
          </button>
        </div>

        {dialogReverted && <div className="tcc-note">
          {tr('本轮更改已撤销；此处显示原始变更。', 'This round was reverted; the original changes are shown here.')}
        </div>}

        {dialogErrors.length > 0 && <div className="tcc-note" title={dialogErrors.join('\n')}>
          {tr('部分文件未能记录：{error}', 'Some files could not be captured: {error}')
            .replace('{error}', dialogErrors.slice(0, 4).join('\n'))}
        </div>}

        {detailError && <div className="tcc-note tcc-note-error" role="status">{detailError}</div>}
        {actionError && <div className="tcc-note tcc-note-error" role="status">{actionError}</div>}

        <div className="tcc-split">
          <div className="tcc-file-list" role="listbox" aria-label={tr('本轮文件变更', 'Changes this round')}>
            {dialogFiles.map((file, index) => (
              <button
                key={file.path}
                type="button"
                role="option"
                aria-selected={index === selectedIndex}
                className={index === selectedIndex ? 'tcc-file-item active' : 'tcc-file-item'}
                title={file.path}
                onClick={() => setSelectedIndex(index)}
              >
                <span className="tcc-file-name">{file.name}</span>
                <span className="tcc-file-counts">
                  <span className="tcc-add">+{file.additions}</span>
                  <span className="tcc-del">-{file.deletions}</span>
                </span>
              </button>
            ))}
            {!dialogFiles.length && !detailLoading && (
              <div className="tcc-empty-state">
                {dialogErrors.length
                  ? tr('无法读取本轮变更', 'Changes unavailable')
                  : tr('未更改文件', 'No file changes')}
              </div>
            )}
          </div>

          <div className="tcc-diff-pane">
            {selectedFile ? <>
              <div className="tcc-diff-header">
                <span className="tcc-diff-path">{selectedFile.path}</span>
                {selectedFile.diff_truncated && (
                  <span className="tcc-badge">{tr('差异内容已截断显示', 'Diff truncated')}</span>
                )}
              </div>
              {detailLoading && selectedFile.diff === undefined ? (
                <div className="tcc-empty-state">{tr('正在汇总文件变更', 'Summarizing file changes')}</div>
              ) : (
                <DiffLines text={selectedFile.diff ?? ''}/>
              )}
            </> : (
              <div className="tcc-empty-state">
                {detailLoading
                  ? tr('正在汇总文件变更', 'Summarizing file changes')
                  : dialogErrors.length
                    ? tr('无法读取本轮变更', 'Changes unavailable')
                    : tr('未更改文件', 'No file changes')}
              </div>
            )}
          </div>
        </div>

        <div className="tcc-dialog-footer">
          <button type="button" className="dsw-btn-secondary" onClick={() => setDialogOpen(false)}>
            {tr('关闭', 'Close')}
          </button>
        </div>
      </div>
    </PixDialog>}
  </>
}
