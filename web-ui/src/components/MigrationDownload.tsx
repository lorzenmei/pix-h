import { useEffect, useRef, useState } from 'react'
import { CheckCircle2, Download, FolderOpen, X } from 'lucide-react'
import { tr } from '../i18n'
import './MigrationDialog.css'

export interface MigrationProgress { received: number; total: number | null }

type DownloadState = { stage: 'packing' } | ({ stage: 'downloading' } & MigrationProgress)
  | { stage: 'done'; filePath: string } | { stage: 'browser' } | { stage: 'error'; message: string }

export function useMigrationDownload() {
  const [state, setState] = useState<DownloadState | null>(null)
  const running = useRef(false)
  useEffect(() => window.pixDesktop?.onMigrationProgress?.(progress => {
    if (running.current) setState({ ...progress, stage: 'downloading' })
  }), [])

  async function start() {
    if (running.current) return
    const desktop = window.pixDesktop
    if (!desktop?.startMigrationDownload) {
      const link = document.createElement('a')
      link.href = '/api/migration/export'
      link.download = ''
      document.body.append(link)
      link.click()
      link.remove()
      setState({ stage: 'browser' })
      return
    }
    running.current = true
    setState({ stage: 'packing' })
    try {
      const filePath = await desktop.startMigrationDownload()
      if (!filePath) throw new Error(tr('无法启动导出，请重试', 'Could not start export. Try again.'))
      setState({ stage: 'done', filePath })
    } catch (err) {
      // Hide Electron's IPC wrapper but keep the underlying failure (HTTP or filesystem error).
      const message = (err instanceof Error ? err.message : String(err))
        .replace(/^Error invoking remote method '[^']+': (?:Error: )?/, '')
      setState({ stage: 'error', message })
    } finally {
      running.current = false
    }
  }

  return {
    state, start,
    busy: state?.stage === 'packing' || state?.stage === 'downloading',
    dismiss: () => setState(null),
  }
}

export function MigrationDownload({ state, onDismiss, onReveal }: {
  state: DownloadState
  onDismiss: () => void
  onReveal: () => void
}) {
  const busy = state.stage === 'packing' || state.stage === 'downloading'
  const total = state.stage === 'downloading' ? state.total : null
  const received = state.stage === 'downloading' ? state.received : 0
  const percent = total ? Math.min(99, Math.floor(received / total * 100)) : null
  const title = state.stage === 'packing' ? tr('正在生成迁移包…', 'Generating migration package…')
    : state.stage === 'downloading' ? tr('正在下载迁移包…', 'Downloading migration package…')
    : state.stage === 'done' ? tr('迁移包下载完成', 'Migration package downloaded')
    : state.stage === 'error' ? tr('迁移包下载失败', 'Migration package download failed')
    : tr('已请求浏览器下载迁移包', 'Migration download requested in browser')
  const status = state.stage === 'packing' ? tr('正在压缩本地数据，你可以继续使用 Pix。', 'Compressing local data. You can keep using Pix.')
    : state.stage === 'downloading' && percent === null ? tr('正在写入下载目录…', 'Saving to your Downloads folder…')
    : state.stage === 'done' ? `${tr('保存位置', 'Saved to')}: ${state.filePath}`
    : state.stage === 'error' ? state.message
    : state.stage === 'browser' ? tr('请在浏览器的下载列表中查看进度和保存位置。', 'Check your browser’s downloads for progress and the saved location.') : ''
  const progressLabel = tr('迁移包下载进度', 'Migration package download progress')
  return <aside className="migration-download" data-stage={state.stage} aria-label={progressLabel}>
    <header>
      {state.stage === 'done' ? <CheckCircle2 size={16}/> : <Download size={16}/>}
      <strong role={state.stage === 'error' ? 'alert' : 'status'}>{title}</strong>
      {!busy && <button type="button" className="dsw-icon-btn" onClick={onDismiss}
        aria-label={tr('关闭下载提示', 'Dismiss download status')}><X size={15}/></button>}
    </header>
    {busy && <div className="migration-download-meter">
      <progress aria-label={progressLabel} max={100} value={percent ?? undefined}/>
      {percent !== null && <span>{percent}%</span>}
    </div>}
    {status && <p>{status}</p>}
    {state.stage === 'done' && <button type="button" className="dsw-btn-secondary" onClick={onReveal}>
      <FolderOpen size={14}/>{tr('在文件夹中显示', 'Show in folder')}
    </button>}
  </aside>
}
