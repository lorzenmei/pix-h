import { useEffect, useState } from 'react'
import { ArchiveRestore, FolderPlus, HardDrive, ShieldCheck } from 'lucide-react'
import { tr } from '../i18n'
import { PixDialog } from './PixDialog'
import './MigrationDialog.css'

type Action = 'choose' | 'pack' | 'verify' | 'restore'
type Progress = { stage: 'pack' | 'pix' | 'verify' | 'restore'; size: number; files: number; skipped: number }
type Result = { path: string; sha256: string; files: number; size: number; skipped: number; environments: number; pix: boolean }
export interface WorkstationBridge {
  workstation?(action: Action | 'cancel', options?: { roots: string[]; fast: boolean; pix: boolean }): Promise<Result | { paths: string[] } | null>
  onWorkstationProgress?(fn: (p: Progress) => void): () => void
}

const bytes = (n: number) => n < 1048576 ? n.toLocaleString() + ' B' : (n / 1073741824).toFixed(3) + ' GiB'

export function WorkstationDialog({ onClose }: { onClose: () => void }) {
  const [roots, setRoots] = useState<string[]>([])
  const [fast, setFast] = useState(false)
  const [pix, setPix] = useState(false)
  const [busy, setBusy] = useState<Action>()
  const [progress, update] = useState<Progress>()
  const [result, setResult] = useState<Result & { action: Action }>()
  const [error, setError] = useState('')
  const bridge = window.pixDesktop
  const stages = { pack: tr('写入项目', 'Packing files'), pix: tr('导出 Pix 数据', 'Exporting Pix'),
    verify: tr('回读校验', 'Verifying'), restore: tr('还原到新目录', 'Restoring') }
  useEffect(() => bridge?.onWorkstationProgress?.(update), [bridge])

  async function run(action: Action) {
    if (busy || !bridge?.workstation) return
    setBusy(action); setError(''); update(undefined); setResult(undefined)
    try {
      const value = await bridge.workstation(action, { roots, fast, pix })
      if (value && 'paths' in value) setRoots(old => [...new Set([...old, ...value.paths])])
      else if (value) setResult({ ...value, action })
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(undefined) }
  }

  return <PixDialog title={tr('工作站迁移与重建', 'Migrate & rebuild workstation')} onClose={() => { if (!busy) onClose() }}>
    <div className="migration-body" style={{ overflowWrap: 'anywhere' }}>
      <p className="migration-intro">{tr('仅处理你选择的本地目录。建议先做明日工作包，再为其余资料单独打包。关闭写入中的应用，使用获准的加密硬盘。',
        'Choose local folders. Pack urgent work first, then your other files. Close writers and use authorized encrypted storage.')}</p>
      <section className="migration-card">
        <div className="migration-card-head"><span><HardDrive size={15}/>{tr('旧机 · 制作迁移包', 'Old PC · Export')}</span>
          <button className="dsw-btn-secondary" disabled={!!busy} onClick={() => void run('choose')}><FolderPlus size={14}/>{tr('添加目录', 'Add folders')}</button>
        </div>
        <div className="migration-items">
          {!roots.length && <p className="migration-note">{tr('可多选项目、文档、技能等目录。不要选择整盘或用户根目录。', 'Select projects, documents or skills. Avoid drive and home roots.')}</p>}
          {roots.map(root => <div key={root} className="migration-item"><span>{root}</span>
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
      {busy && <div role="status" className="migration-result">
        {progress ? <>{stages[progress.stage]} · {bytes(progress.size)} · {progress.files} {tr('文件', 'files')}</> : tr('等待选择或启动…', 'Waiting…')}
        {busy !== 'choose' && <button className="dsw-btn-secondary" onClick={() => void bridge?.workstation?.('cancel').catch(() => {})}>{tr('取消任务', 'Cancel')}</button>}
        <small>{tr('请勿关闭 Pix。取消后可能需要等待当前步骤结束。', 'Keep Pix open. Cancellation may wait for this step.')}</small>
      </div>}
      {error && <p className="migration-error" role="alert">{error}</p>}
      {result && <div className="migration-result" role="status">
        <b>{result.action === 'restore' ? tr('已恢复', 'Restored') : tr('校验通过', 'Verified')}</b>
        {bytes(result.size)} · {result.files} {tr('文件', 'files')} · {result.environments} {tr('虚拟环境', 'venvs')}
        <button className="dsw-btn-secondary" onClick={() => void bridge?.openPath?.(result.path)}>{tr('打开目录', 'Open folder')}</button>
        <small>{result.path}<br/>SHA-256: {result.sha256}</small>
        <small>{tr('排除项', 'Skipped')}: {result.skipped} · {tr('请检查 excluded.jsonl 与 recipe.json。', 'Review excluded.jsonl and recipe.json.')}</small>
        {result.action === 'restore' && <small>{tr('项目在 data 下。检查清单后用 PowerShell 运行 .\Rebuild.ps1 预览，再分步选择 -Tools、-Python、-Npm、-Extensions。',
          'Projects: data/. Review the recipe, preview .\Rebuild.ps1 in PowerShell, then opt in to -Tools, -Python, -Npm or -Extensions.')}
          {result.pix && tr(' 在「帮助 → 打包 / 迁移本地数据」导入 pix-data.zip。', ' Import pix-data.zip via Help → Package / migrate local data.')}</small>}
      </div>}
      <p className="migration-footnote">{tr('交机前请做第二份独立备份，试恢复并打开文档、运行关键项目。哈希一致不代表没有遗漏，也不能证明来源可信。',
        'Before handoff make a second independent copy and test documents and projects. A matching hash does not guarantee coverage or authenticity.')}</p>
    </div>
  </PixDialog>
}
