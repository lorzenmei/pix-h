import { useEffect, useState } from 'react'
import { apiGet, apiPost } from '../api/client'
import { tr, useLanguage } from '../i18n'
import './NeuralFlowPanel.css'

const base = '/api/neural-flow'
type Entry = { path: string; before: 'file' | 'symlink' | null; after: 'file' | 'symlink' | null; content_changed: boolean }
type Checkpoint = { id: string; saved_at: string; complete: boolean | null; files: Entry[]; file_count: number }
type Recent = { project_available: boolean; rounds?: Checkpoint[]; limited?: boolean }
type Structure = { project_available: boolean; modules?: { path: string; symbols: string[]; imports: string[]; limited: boolean }[]; skipped?: number; limited?: boolean }
type FeedbackItem = { artifact_id: string; version: number; score: number; passed: boolean; result: string; comment: string; node_id: string; task_id: string; timestamp: number }

function kind(value: Entry['before']) {
  return value === 'file' ? tr('文件', 'File') : value === 'symlink' ? tr('链接', 'Link') : tr('不存在', 'Absent')
}

export function NeuralFlowPanel({ project }: { project: string }) {
  return <ProjectNeuralFlow key={project} project={project} />
}

function ProjectNeuralFlow({ project }: { project: string }) {
  useLanguage()
  const [recent, setRecent] = useState<Recent | null>(null)
  const [structure, setStructure] = useState<Structure | null>(null)
  const [refresh, setRefresh] = useState(0)
  const [loading, setLoading] = useState(true)
  const [scanning, setScanning] = useState(false)
  const [loadError, setLoadError] = useState(false)
  const [scanError, setScanError] = useState(false)
  const [feedbacks, setFeedbacks] = useState<FeedbackItem[]>([])
  const [fbScore, setFbScore] = useState(4)
  const [fbComment, setFbComment] = useState('')
  const [fbSaving, setFbSaving] = useState(false)
  const [fbMsg, setFbMsg] = useState('')
  const query = `?project=${encodeURIComponent(project)}`

  useEffect(() => {
    let current = true
    setLoading(true)
    setLoadError(false)
    apiGet<Recent>(`${base}/project${query}`).then(data => {
      if (current) setRecent(data)
    }).catch(() => { if (current) setLoadError(true) })
      .finally(() => { if (current) setLoading(false) })
    apiGet<{ items: FeedbackItem[] }>(`${base}/feedback${query}`).then(data => {
      if (current) setFeedbacks(data.items || [])
    }).catch(() => {})
    return () => { current = false }
  }, [query, refresh])

  async function saveCheckpointFeedback(round: Checkpoint) {
    setFbSaving(true)
    setFbMsg('')
    try {
      const beforeFp = `before_${round.files.filter(f => f.before).length}_${round.id.slice(0, 8)}`
      const afterFp = `after_${round.files.filter(f => f.after).length}_${round.file_count}`
      const res = await apiPost<{ ok: boolean; record?: FeedbackItem; error?: string }>(`${base}/feedback`, {
        project,
        score: fbScore,
        comment: fbComment.trim(),
        evolution: {
          node_id: round.files[0]?.path || `round_${round.id}`,
          task_id: round.id,
          diagram_fingerprints: { before: beforeFp, after: afterFp },
          summary: `${round.file_count} files changed`,
        },
      })
      if (res.ok && res.record) {
        setFbComment('')
        setFbMsg(tr('已保存人工算法评分（仅作本项目参考，不作为全局规则）。', 'Manual feedback saved (project-local reference only).'))
        const list = await apiGet<{ items: FeedbackItem[] }>(`${base}/feedback${query}`)
        setFeedbacks(list.items || [])
      } else {
        setFbMsg(res.error || tr('保存失败', 'Save failed'))
      }
    } catch {
      setFbMsg(tr('保存人工评分失败', 'Could not save feedback'))
    } finally {
      setFbSaving(false)
    }
  }

  async function scan() {
    setScanning(true)
    setScanError(false)
    setStructure(null)
    try { setStructure(await apiGet<Structure>(`${base}/structure${query}`)) }
    catch { setScanError(true) }
    finally { setScanning(false) }
  }

  return <section className="neural-flow-panel dsw-plugin-stack" aria-label={tr('工程检查点与 Python 结构', 'Project checkpoints & Python structure')}>
    <div className="dsw-surface-card">
      <header className="neural-flow-heading"><strong>{tr('近期任务前后文件检查点', 'Recent before/after checkpoints')}</strong>
        <button type="button" className="dsw-btn-secondary" disabled={loading || scanning} onClick={() => setRefresh(n => n + 1)}>{tr('刷新', 'Refresh')}</button>
      </header>
      {loading && <p role="status">{tr('正在读取检查点', 'Reading checkpoints')}</p>}
      {loadError && <p role="alert">{tr('无法读取检查点。', 'Could not read checkpoints.')}</p>}
      {recent && !recent.project_available && <p>{tr('请选择主文件夹可访问的已注册工程。', 'Select a registered project with an accessible main folder.')}</p>}
      {recent?.project_available && <>
        <p className="dsw-muted">{tr('只列出涉及工程主文件夹的已保存变化，不代表完整工程历史；不会恢复或修改文件。', 'Shows saved changes touching the project’s main folder, not a full project history. No files are restored or modified.')}</p>
        {recent.limited && <p className="dsw-muted">{tr('仅检查了有限数量的历史记录。', 'Only a bounded portion of checkpoint history was checked.')}</p>}
        {!recent.rounds?.length && <p>{tr('未找到此工程的已保存文件变化。', 'No saved file changes found for this project.')}</p>}
        {recent.rounds?.map(round => <details key={round.id} className="neural-flow-round">
          <summary><time dateTime={round.saved_at}>{new Date(round.saved_at).toLocaleString()}</time> · {round.file_count} {tr('个文件', 'files')}
            {round.complete !== true && <> · {round.complete === false ? tr('部分覆盖', 'Partial coverage') : tr('覆盖范围未知', 'Coverage unknown')}</>}
          </summary>
          <ul>{round.files.map((file, index) => <li key={`${index}-${file.path}`}><code>{file.path}</code>
            <span>{kind(file.before)} → {kind(file.after)}{file.before && file.after && ` · ${file.content_changed ? tr('内容变化', 'Content changed') : tr('仅元数据变化', 'Metadata only')}`}</span>
          </li>)}</ul>
          {round.file_count > round.files.length && <p className="dsw-muted">{tr('仅列出前 40 个文件。', 'Showing the first 40 files.')}</p>}
        </details>)}
      </>}
    </div>
    {recent?.project_available && <div className="dsw-surface-card">
      <header className="neural-flow-heading"><strong>{tr('有限范围的 Python 结构扫描', 'Bounded Python structure scan')}</strong>
        <button type="button" className="dsw-btn-secondary" disabled={scanning || loading} onClick={() => void scan()}>{tr('扫描结构', 'Scan structure')}</button>
      </header>
      <p className="dsw-muted">{tr('按需读取主文件夹中有限数量的 Python 文件，显示顶层定义和导入。不会执行代码。', 'On demand, reads a bounded number of Python files in the main folder and lists top-level definitions and imports. No code is executed.')}</p>
      {scanning && <p role="status">{tr('正在扫描', 'Scanning')}</p>}
      {scanError && <p role="alert">{tr('无法扫描工程结构，请重试。', 'Could not scan project structure. Try again.')}</p>}
      {structure && !structure.project_available && <p>{tr('工程主文件夹已不可访问。', 'The project’s main folder is no longer accessible.')}</p>}
      {structure?.project_available && <>
        {structure.limited && <p className="dsw-muted">{tr('已达到扫描上限。', 'Scan limit reached.')}</p>}
        {!!structure.skipped && <p className="dsw-muted">{structure.skipped} {tr('项无法读取或解析。', 'entries could not be read or parsed.')}</p>}
        {!structure.modules?.length && <p>{tr('未找到可解析的 Python 文件。', 'No parseable Python files found.')}</p>}
        {structure.modules?.map(module => <details key={module.path} className="neural-flow-round">
          <summary><code>{module.path}</code>{module.limited && ' …'}</summary>
          <ul><li>{tr('定义', 'Definitions')}: <code>{module.symbols.join(', ') || '—'}</code></li>
            <li>{tr('导入', 'Imports')}: <code>{module.imports.join(', ') || '—'}</code></li></ul>
        </details>)}
      </>}
    </div>}
    {recent?.project_available && <div className="dsw-surface-card">
      <header className="neural-flow-heading"><strong>{tr('人工算法反馈记录 (仅本项目参考)', 'Manual Algorithm Feedback (Project Reference)')}</strong></header>
      {!!recent.rounds?.length && (
        <div className="dsw-row-gap" style={{ flexWrap: 'wrap', margin: '6px 0' }}>
          <select className="dsw-select" value={fbScore} onChange={e => setFbScore(Number(e.target.value))}>
            {[5, 4, 3, 2, 1, 0].map(s => <option key={s} value={s}>{s}/5</option>)}
          </select>
          <input
            className="dsw-input"
            style={{ flex: 1, minWidth: 160 }}
            placeholder={tr('对最近一次检查点记录评分备注', 'Optional note on latest checkpoint')}
            value={fbComment}
            onChange={e => setFbComment(e.target.value)}
          />
          <button
            type="button"
            className="dsw-btn-secondary"
            disabled={fbSaving}
            onClick={() => void saveCheckpointFeedback(recent.rounds![0])}
          >
            {fbSaving ? tr('保存中', 'Saving') : tr('提交评分', 'Save Rating')}
          </button>
        </div>
      )}
      {fbMsg && <p className="dsw-muted">{fbMsg}</p>}
      {feedbacks.length === 0 ? (
        <p className="dsw-muted">{tr('暂无本项目算法评分记录。', 'No algorithm feedback recorded for this project yet.')}</p>
      ) : (
        <ul style={{ margin: 0, paddingLeft: 18 }}>
          {feedbacks.slice(0, 8).map(fb => (
            <li key={`${fb.artifact_id}-${fb.version}`} style={{ marginBottom: 4 }}>
              <code>{fb.node_id}</code> · <strong>{fb.score}/5</strong> ({fb.result}){fb.comment ? ` — ${fb.comment}` : ''}
            </li>
          ))}
        </ul>
      )}
    </div>}
  </section>
}
