import { useEffect, useRef, useState } from 'react'
import { ArchiveRestore, Download, Loader2, ShieldAlert, Upload } from 'lucide-react'
import { apiGet } from '../api/client'
import { PixDialog } from './PixDialog'
import { tr } from '../i18n'
import './MigrationDialog.css'

interface MigrationItem { prefix: string; label: string; files: number; bytes: number }
interface MigrationInfo {
  items: MigrationItem[]
  files: number
  bytes: number
  excluded: string[]
  limits?: { files: number; bytes: number }
  version?: string
}
interface ImportResult {
  imported: number
  skipped: number
  backupDir: string
  manifest?: { createdAt?: string; pixVersion?: string }
}

function bytesText(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return '0 B'
  if (value < 1024) return `${value} B`
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`
  if (value < 1024 * 1024 * 1024) return `${(value / (1024 * 1024)).toFixed(1)} MB`
  return `${(value / (1024 * 1024 * 1024)).toFixed(2)} GiB`
}

export function MigrationDialog({ onClose, onToast, onExport, exportBusy }: {
  onClose: () => void
  onToast: (message: string) => void
  onExport: () => void
  exportBusy: boolean
}) {
  const [info, setInfo] = useState<MigrationInfo | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [mode, setMode] = useState<'merge' | 'replace'>('merge')
  const [file, setFile] = useState<File | null>(null)
  const [result, setResult] = useState<ImportResult | null>(null)
  const inputRef = useRef<HTMLInputElement | null>(null)
  const limits = info?.limits
  const tooLarge = info && limits && (info.files > limits.files || info.bytes > limits.bytes)

  useEffect(() => {
    let alive = true
    apiGet<MigrationInfo>('/api/migration/info')
      .then(value => { if (alive) setInfo(value) })
      .catch(err => { if (alive) setError(err instanceof Error ? err.message : String(err)) })
      .finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
  }, [])

  async function importPackage() {
    if (!file || busy) return
    if (mode === 'replace' && !window.confirm(tr(
      '替换会先备份当前数据，再用迁移包覆盖历史对话、草稿、定时任务、记忆和旧知识库备份。继续？',
      'Replace backs up current data, then overwrites history, drafts, scheduled tasks, memory and legacy knowledge backups. Continue?',
    ))) return
    setBusy(true)
    setError('')
    setResult(null)
    try {
      const response = await fetch(`/api/migration/import?mode=${mode}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/zip' },
        body: file,
      })
      const data = await response.json().catch(() => ({}))
      if (!response.ok || !data.ok) throw new Error(data.error || `HTTP ${response.status}`)
      setResult(data)
      onToast(tr('迁移包已导入，请重新载入 Pix', 'Package imported. Reload Pix to continue.'))
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return <PixDialog title={tr('打包 / 迁移本地数据', 'Package / migrate local data')} onClose={onClose}>
    <div className="migration-body">
      <p className="migration-intro">
        {tr('把历史对话、草稿、定时任务、记忆、旧知识库备份与技能打包，在另一台电脑恢复。',
          'Package history, drafts, scheduled tasks, memory, legacy knowledge backups and skills for another computer.')}
      </p>

      <section className="migration-card">
        <div className="migration-card-head">
          <span><ArchiveRestore size={15}/> {tr('迁移包内容', 'Package contents')}</span>
          {info && <b>{info.files} {tr('个文件', 'files')} · {bytesText(info.bytes)}</b>}
        </div>
        {loading ? <div className="migration-muted">{tr('正在统计本地数据…', 'Measuring local data…')}</div> : info && <>
          <div className="migration-items">
            {info.items.map(item => <div className="migration-item" key={item.prefix}>
              <span>{tr(item.label, item.label)}</span>
              <small>{item.files} {tr('文件', 'files')} · {bytesText(item.bytes)}</small>
            </div>)}
          </div>
          {tooLarge && <p className="migration-error" role="alert">{tr(
            `本地数据超过导入上限（${bytesText(limits.bytes)} 或 ${limits.files.toLocaleString()} 个数据文件）。`,
            `Local data exceeds the import limit (${bytesText(limits.bytes)} or ${limits.files.toLocaleString()} data files).`,
          )}</p>}
          <div className="migration-excluded">
            <ShieldAlert size={14}/>
            <span>{tr('不包含：', 'Excluded: ')}{info.excluded.join('；')}</span>
          </div>
        </>}
        <p className="migration-note">{tr('回合检查点留在原电脑。迁移后聊天记录仍可查看，但不会带过去旧回合的「查看变更」和撤销记录。',
          'Turn snapshots stay on this computer. Chat history transfers, but past turn diffs and undo data do not.')}</p>
        <button type="button" className="dsw-btn-primary" disabled={busy || loading || exportBusy || Boolean(tooLarge)} onClick={onExport}>
          <Download size={14}/>{exportBusy ? tr('迁移包正在后台处理…', 'Migration download is in progress…')
            : tr('生成并下载迁移包', 'Generate & download package')}
        </button>
      </section>

      <section className="migration-card">
        <div className="migration-card-head">
          <span><Upload size={15}/> {tr('在另一台电脑导入', 'Restore on another computer')}</span>
        </div>
        <p className="migration-note">
          {tr('导入前会自动备份当前数据。合并会保留已有对话；替换会用迁移包覆盖纳入范围的现有数据。',
            'Current data is backed up first. Merge keeps existing chats; replace overwrites the included data.')}
        </p>
        <div className="migration-import-row">
          <input ref={inputRef} type="file" accept=".zip,application/zip" hidden
            onChange={event => { setFile(event.target.files?.[0] || null); setResult(null); setError('') }}/>
          <button type="button" className="dsw-btn-secondary" disabled={busy} onClick={() => inputRef.current?.click()}>
            {tr('选择迁移包', 'Choose package')}
          </button>
          <span className="migration-file">{file ? file.name : tr('未选择 .zip 文件', 'No .zip selected')}</span>
        </div>
        <label className="migration-mode">
          <span>{tr('导入方式', 'Import mode')}</span>
          <select className="dsw-input" value={mode} disabled={busy} onChange={event => setMode(event.target.value as 'merge' | 'replace')}>
            <option value="merge">{tr('合并（保留已有对话）', 'Merge (keep existing chats)')}</option>
            <option value="replace">{tr('替换（先备份当前数据）', 'Replace (backup first)')}</option>
          </select>
        </label>
        <button type="button" className="dsw-btn-primary" disabled={!file || busy} onClick={() => void importPackage()}>
          {busy ? <Loader2 size={14} className="migration-spin"/> : <Upload size={14}/>}
          {busy ? tr('正在校验并导入…', 'Validating & importing…') : tr('导入迁移包', 'Import package')}
        </button>
        {result && <div className="migration-result">
          <b>{tr('导入完成', 'Import complete')}</b>
          <span>{tr('新增', 'Imported')} {result.imported} · {tr('跳过', 'Skipped')} {result.skipped}</span>
          {result.backupDir && <small>{tr('备份目录', 'Backup')}: {result.backupDir}</small>}
          <button type="button" className="dsw-btn-secondary" onClick={() => window.location.reload()}>
            {tr('重新载入 Pix', 'Reload Pix')}
          </button>
        </div>}
        {error && <p className="migration-error" role="alert">{error}</p>}
      </section>

      <p className="migration-footnote">
        {tr('迁移包不含 API Key、auth.json、models.json、settings.json、SSH 密钥、插件代码或缓存。到电脑 B 后请重新登录 / 配置模型；工程路径可能需要重新添加。',
          'The package excludes API keys, auth.json, models.json, settings.json, SSH secrets, plugin code and caches; token/secret fields in config.json are stripped. Sign in / configure models on computer B; project paths may need to be re-added.')}
      </p>
    </div>
  </PixDialog>
}
