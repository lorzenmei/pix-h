import { useEffect, useState } from 'react'
import { ArchiveRestore, ChevronLeft, CircleAlert, CircleCheck, FolderPlus, HardDrive, Loader2, Minus, ShieldCheck } from 'lucide-react'
import { tr } from '../i18n'
import { PixDialog } from './PixDialog'
import './MigrationDialog.css'

type Action = 'choose' | 'pack' | 'verify' | 'restore'
type Progress = { stage: 'pack' | 'pix' | 'verify' | 'seal' | 'restore'; size: number; files: number; skipped: number; total?: number | null }
type Result = {
  path: string; sha256: string; files: number; size: number; skipped: number; environments: number; pix: boolean
  rejected?: string[]; unavailable?: number; unavailableExamples?: string[]
}
export interface WorkstationBridge {
  workstation?(action: Action | 'append' | 'cancel', options?: { roots: string[]; fast: boolean; pix: boolean }): Promise<Result | { paths: string[]; ignored?: string[] } | null>
  onWorkstationProgress?(fn: (p: Progress) => void): () => void
}

function bytes(n: number) {
  if (n < 1024) return n + ' B'
  if (n < 1024 ** 2) return (n / 1024).toFixed(1) + ' KiB'
  if (n < 1024 ** 3) return (n / 1024 ** 2).toFixed(1) + ' MiB'
  return (n / 1024 ** 3).toFixed(2) + ' GiB'
}

export function WorkstationDialog({ minimized, onMinimize, onRestore, onClose }: {
  minimized: boolean; onMinimize: () => void; onRestore: () => void; onClose: () => void
}) {
  const [roots, setRoots] = useState<string[]>([])
  const [fast, setFast] = useState(false)
  const [pix, setPix] = useState(false)
  const [busy, setBusy] = useState<Action>()
  const [progress, update] = useState<Progress>()
  const [result, setResult] = useState<Result & { action: Action }>()
  const [error, setError] = useState('')
  const [choosing, setChoosing] = useState(false)
  const [added, setAdded] = useState(0)
  const [notice, setNotice] = useState('')
  const bridge = window.pixDesktop
  const stages = { pack: tr('写入项目', 'Packing files'), pix: tr('导出 Pix 数据', 'Exporting Pix'),
    verify: tr('回读校验', 'Verifying'), seal: tr('正在封包', 'Finalizing'), restore: tr('还原到新目录', 'Restoring') }
  useEffect(() => bridge?.onWorkstationProgress?.(update), [bridge])

  const packing = busy === 'pack'
  const canAppend = packing && progress?.stage !== 'seal'
  async function append() {
    if (!canAppend || choosing || !bridge?.workstation) return
    setChoosing(true); setNotice('')
    try {
      const value = await bridge.workstation('append')
      if (!value || !('paths' in value)) return
      setRoots(old => [...old, ...value.paths])
      setAdded(n => n + value.paths.length)
      if (value.ignored?.length) {
        setNotice(tr('未追加（重复、父子目录重叠或包含输出位置）：', 'Skipped overlapping or output folders: ') + value.ignored.join(' · '))
      }
    } catch (e) { setNotice(e instanceof Error ? e.message : String(e)) }
    finally { setChoosing(false) }
  }

  async function run(action: Action) {
    if (busy || !bridge?.workstation) return
    setBusy(action); setError(''); setNotice(''); setAdded(0); update(undefined); setResult(undefined)
    try {
      const value = await bridge.workstation(action, { roots, fast, pix })
      if (value && 'paths' in value) setRoots(old => [...new Set([...old, ...value.paths])])
      else if (value) setResult({ ...value, action })
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(undefined) }
  }

  const title = tr('工作站迁移与重建', 'Migrate & rebuild workstation')
  const label = busy ? (progress ? stages[progress.stage] : tr('等待启动…', 'Waiting…'))
    : error ? tr('迁移未完成', 'Not completed')
    : result?.unavailable ? tr('有未读取项', 'Unreadable items')
    : result?.rejected?.length ? tr('部分目录未加入', 'Folders omitted')
    : result ? (result.action === 'restore' ? tr('已恢复', 'Restored') : tr('校验通过', 'Verified'))
    : tr('工作站迁移', 'Workstation')
  const current = busy ? progress : result
  const percent = busy && progress?.total ? Math.floor(100 * progress.size / progress.total) + '%' : ''
  const detail = current && [bytes(current.size), busy && (progress?.stage === 'verify' || progress?.stage === 'seal') ? ''
    : current.files.toLocaleString() + ' ' + tr('文件', 'files')].filter(Boolean).join(' · ')

  // Keep the IPC subscription and the original promise alive; only remove the modal layer.
  if (minimized) {
    const warning = error || result?.unavailable || result?.rejected?.length
    const Icon = busy ? Loader2 : warning ? CircleAlert : result ? CircleCheck : HardDrive
    const restore = tr('还原工作站迁移窗口', 'Restore workstation window')
    return <button type="button" className="workstation-dock" onClick={onRestore}
      data-state={busy ? 'busy' : warning ? 'error' : result ? 'done' : 'idle'}
      title={restore} aria-label={[restore, label, percent, detail].filter(Boolean).join(' · ')}>
      <Icon size={17} className={busy ? 'migration-spin' : undefined} aria-hidden="true"/>
      <span><strong>{label} {percent}</strong>
        {detail && <small>{detail}</small>}</span>
      <ChevronLeft size={13} aria-hidden="true"/>
    </button>
  }

  const minimize = tr('最小化到右侧', 'Minimize to right edge')
  return <PixDialog title={title} onClose={busy ? onMinimize : onClose}
    headerAction={<button type="button" className="dsw-icon-btn workstation-minimize" title={minimize}
      aria-label={minimize} onClick={onMinimize}><Minus size={16}/></button>}>
    <div className="migration-body" style={{ overflowWrap: 'anywhere' }}>
      {busy && <div role="status" className="migration-result">
        <strong>{label} {percent}</strong> {detail}
        {busy !== 'choose' && <button className="dsw-btn-secondary" onClick={() => void bridge?.workstation?.('cancel').catch(() => {})}>{tr('取消任务', 'Cancel')}</button>}
        <small>{tr('请勿关闭 Pix。取消后可能需要等待当前步骤结束。', 'Keep Pix open. Cancellation may wait for this step.')}</small>
      </div>}
      {error && <p className="migration-error" role="alert">{error}</p>}
      {result && <div className="migration-result" role="status">
        {!!result.unavailable && <div role="alert" className="migration-error">
          {result.action === 'restore' ? tr('已恢复包内数据', 'Restored available data') : tr('已校验包内数据', 'Verified available data')}
          {' · '}{tr('打包时未能读取', 'Unreadable during export: ')} {result.unavailable} {tr('项', 'items')}
          {result.unavailableExamples?.map((name, i) => <div key={i}>{name}</div>)}
          {tr('请查看 excluded.jsonl 中的 unavailable 记录。交机前确认是否需要关闭占用程序后补打。',
            'Review unavailable entries in excluded.jsonl. Close locking apps and back up missing work before handoff.')}
        </div>}
        {!!result.rejected?.length && <p role="alert" className="migration-error">
          {tr('已校验的包不含以下追加项：', 'Verified kit excludes: ')}{result.rejected.join(' · ')}
        </p>}
        {!result.unavailable && !result.rejected?.length && <b>{label}</b>}
        {bytes(result.size)} · {result.files} {tr('文件', 'files')} · {result.environments} {tr('虚拟环境', 'venvs')}
        <button className="dsw-btn-secondary" onClick={() => void bridge?.openPath?.(result.path)}>{tr('打开目录', 'Open folder')}</button>
        <small>{result.path}<br/>SHA-256: {result.sha256}</small>
        <small>{tr('排除项', 'Skipped')}: {result.skipped} · {tr('请检查 excluded.jsonl 与 recipe.json。', 'Review excluded.jsonl and recipe.json.')}</small>
        {result.action === 'restore' && <small>{tr('项目在 data 下。检查清单后用 PowerShell 运行 .\\Rebuild.ps1 预览，再分步选择 -Tools、-Python、-Npm、-Extensions。',
          'Projects: data/. Review the recipe, preview .\\Rebuild.ps1 in PowerShell, then opt in to -Tools, -Python, -Npm or -Extensions.')}
          {result.pix && tr(' 在「帮助 → 打包 / 迁移本地数据」导入 pix-data.zip。', ' Import pix-data.zip via Help → Package / migrate local data.')}</small>}
      </div>}
      <p className="migration-intro">{tr('仅处理你选择的本地目录。建议先做明日工作包，再为其余资料单独打包。关闭写入中的应用，使用获准的加密硬盘。',
        'Choose local folders. Pack urgent work first, then your other files. Close writers and use authorized encrypted storage.')}</p>
      <section className="migration-card">
        <div className="migration-card-head"><span><HardDrive size={15}/>{tr('旧机 · 制作迁移包', 'Old PC · Export')}</span>
          <button className="dsw-btn-secondary" disabled={choosing || (!!busy && !canAppend)}
            onClick={() => void (packing ? append() : run('choose'))}><FolderPlus size={14}/>
            {packing ? tr('追加目录', 'Add to this kit') : tr('添加目录', 'Add folders')}</button>
        </div>
        {packing && <p className="migration-note" role="status">
          {canAppend ? tr('打包和回读时可继续追加，新目录将写入同一个包。', 'Add folders while packing or verifying. They go in this kit.')
            : tr('已停止接收目录，正在校验最终清单。', 'No more folders. Verifying final index.')}
          {added > 0 && ' ' + tr('本次追加：', 'Added: ') + added}
        </p>}
        {notice && <p role="alert" className="migration-error">{notice}</p>}
        <div className="migration-items">
          {!roots.length && <p className="migration-note">{tr('可多选项目、文档、技能等目录。不要选择整盘或用户根目录。', 'Select projects, documents or skills. Avoid drive and home roots.')}</p>}
          {roots.map((root, i) => <div key={root} className="migration-item"><span>{root}
            {packing && i >= roots.length - added && <small> · {tr('本次追加', 'Added')}</small>}</span>
            <button className="dsw-btn-secondary" disabled={!!busy} onClick={() => setRoots(roots.filter(r => r !== root))}>{tr('移除', 'Remove')}</button>
          </div>)}
        </div>
        <label className="migration-intro"><input disabled={!!busy} type="checkbox" checked={fast} onChange={e => setFast(e.target.checked)}/>
          {tr('精简：跳过虚拟环境、node_modules 和常见 Python 缓存', 'Lean: omit venvs, node_modules and common Python caches')}</label>
        <label className="migration-intro"><input disabled={!!busy} type="checkbox" checked={pix} onChange={e => setPix(e.target.checked)}/>
          {tr('附带 Pix 本地数据包（含对话、记忆和技能）', 'Include Pix data (chats, memory and skills)')}</label>
        <p className="migration-note">{tr('包含 .git、未提交文件、软件与开发依赖清单。始终跳过链接和部分敏感文件名。包未加密，历史提交、配置和会话仍可能含密钥。',
          'Includes .git, local edits and software/dependency lists. Links and some sensitive names are skipped. Unencrypted: history, settings or chats can still contain secrets.')}</p>
        <button className="dsw-btn-primary" disabled={!!busy || !roots.length} onClick={() => void run('pack')}>{tr('选择保存位置并打包校验', 'Choose destination, pack & verify')}</button>
      </section>
      <section className="migration-card">
        <div className="migration-card-head"><span><ArchiveRestore size={15}/>{tr('交机前 / 新机 · 选择 Pix-Workstation 目录', 'Before handoff / new PC · Choose kit folder')}</span></div>
        <p className="migration-note">{tr('仅恢复可信来源。先校验，再写入全新子目录，不覆盖现有项目或自动运行脚本。',
          'Use trusted kits only. Restore verifies first, creates a new folder and never overwrites projects or runs scripts.')}</p>
        <div className="migration-import-row">
          <button className="dsw-btn-secondary" disabled={!!busy} onClick={() => void run('verify')}><ShieldCheck size={14}/>{tr('仅校验', 'Verify only')}</button>
          <button className="dsw-btn-secondary" disabled={!!busy} onClick={() => void run('restore')}>{tr('校验并恢复', 'Verify & restore')}</button>
        </div>
      </section>
      <p className="migration-footnote">{tr('交机前请做第二份独立备份，试恢复并打开文档、运行关键项目。哈希一致不代表没有遗漏，也不能证明来源可信。',
        'Before handoff make a second independent copy and test documents and projects. A matching hash does not guarantee coverage or authenticity.')}</p>
    </div>
  </PixDialog>
}
