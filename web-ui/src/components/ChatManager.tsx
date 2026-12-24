import { useEffect, useMemo, useRef, useState } from 'react'
import {
  Archive, ArchiveRestore, Brush, ChevronLeft, ChevronRight, Download, ExternalLink, ListChecks, LockKeyhole,
  Pin, RefreshCw, RotateCcw, Search, ShieldCheck, Star, Trash2, TriangleAlert, X,
} from 'lucide-react'
import { apiGet, apiPost } from '../api/client'
import { tr, useLanguage } from '../i18n'
import { formatFullTimestamp, formatRelativeTime } from './sidebarTime'
import {
  bytes, defaults, formatSize, plan, preview, storageStats, toggleRange,
  type Action, type Catalog, type Filters, type ManagerRequest, type Row,
} from './chatManagerData'
import './ChatManager.css'

export type { ManagerRequest } from './chatManagerData'
type Props = {
  request: ManagerRequest
  onClose: () => void
  onChanged: (action: string, files: string[], removedProject?: string) => Promise<void>
  onOpen: (project: string, file: string) => void
}
type Result = { ok: boolean; files: string[]; skipped: number; removedProject?: string }
type Notice = { text: string; error?: boolean }
const endpoint = '/api/sessions/manage'
const empty: Catalog = { sessions: [], projects: [] }
const tabs = { manage: ListChecks, clean: Brush, favorites: Star, trash: Trash2 }
const pageSize = 60
const ids = (rows: Row[]) => new Set(rows.map(r => r.file))
const sizeOf = (rows: Row[]) => `${rows.length} · ${formatSize(bytes(rows))}`
const projectLabel = (path: string, name?: string) => path === '__projectless__' ? tr('通用对话', 'General chats') : name || path
const rowTitle = (r: Row) => !r.title || r.title === '未命名对话' ? tr('未命名对话', 'Untitled chat') : r.title

export function ChatManager(props: Props) {
  return <ManagerDialog key={JSON.stringify(props.request)} {...props} />
}

function ManagerDialog({ request: initial, onClose, onChanged, onOpen }: Props) {
  const lang = useLanguage()
  const dialog = useRef<HTMLDialogElement>(null)
  const anchor = useRef(-1)
  const exporting = useRef(false)
  const [request, setRequest] = useState(initial)
  const [filters, setFilters] = useState(() => defaults(initial))
  const [checked, setChecked] = useState<Set<string> | null>(null)
  const [page, setPage] = useState(0)
  const [pending, setPending] = useState<ReturnType<typeof plan>>(null)
  const [data, setData] = useState<{ catalog: Catalog; now: number }>()
  const [refresh, setRefresh] = useState(0)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState<Notice>()
  const { mode } = request
  const fixed = !(mode in tabs)
  const purge = mode === 'purgeProject'
  const trash = mode === 'trash'
  const auto = fixed || mode === 'clean'
  const titles = {
    manage: tr('批量管理', 'Manage'), clean: tr('智能清理', 'Cleanup'),
    favorites: tr('收藏', 'Favorites'), trash: tr('回收站', 'Trash'),
    clear: tr('清空工程对话', 'Clear project chats'), archive: tr('归档全部对话', 'Archive project chats'),
    purgeProject: tr('彻底删除工程及对话', 'Remove project and permanently delete chats'),
  }
  const actions = {
    trash: tr('移入回收站', 'Move to trash'), restore: tr('恢复', 'Restore'),
    purge: tr('彻底删除', 'Delete permanently'), purgeProject: tr('彻底删除', 'Delete permanently'),
    archive: tr('归档', 'Archive'), unarchive: tr('取消归档', 'Unarchive'),
  }
  const title = fixed ? titles[mode] : tr('对话管理', 'Chat manager')
  const view = useMemo(() => preview(data?.catalog ?? empty, request, filters, data?.now ?? 0), [data, request, filters])
  const { rows, locks, eligible, names, scoped, archived } = view
  const selection = useMemo(() => checked ?? ids(auto ? eligible : []), [auto, checked, eligible])
  const selected = useMemo(() => eligible.filter(r => selection.has(r.file)), [eligible, selection])
  const marked = filters.protectMarked && selected.some(r => r.favorite || r.pinned)
  const project = filters.project
  const projectName = project && projectLabel(project)
  const pageCount = Math.ceil(rows.length / pageSize)

  useEffect(() => {
    const el = dialog.current!
    el.showModal()
    return () => { exporting.current = false; el.close() }
  }, [])

  useEffect(() => {
    let active = true
    apiGet<Catalog>(endpoint).then(catalog => {
      if (!Array.isArray(catalog.sessions) || !Array.isArray(catalog.projects)) throw new Error()
      if (active) setData({ catalog, now: Date.now() / 1000 })
    }).catch(() => {
      if (active) setNotice({ error: true, text: tr('无法读取对话，请刷新重试。', 'Could not load chats. Refresh to retry.') })
    }).finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [refresh])

  function reset(next?: Notice) {
    anchor.current = -1
    setPage(0)
    setNotice(next)
    setChecked(null)
  }
  function update(change: Partial<Filters>) {
    reset()
    if (change.sort) setChecked(selection)
    setFilters({ ...filters, ...change })
  }
  function reload(next?: Notice) {
    reset(next)
    setLoading(true)
    setData(undefined)
    setRefresh(n => n + 1)
  }
  function close() {
    if (!busy) pending ? setPending(null) : onClose()
  }
  function review(action: Action, targets = selection) {
    const change = plan(action, request, filters, view, targets)
    if (change) {
      setNotice(undefined)
      setPending(change)
    }
  }

  async function submit() {
    if (busy || !pending) return
    const { body } = pending
    setBusy(tr('正在处理', 'Working'))
    try {
      const res = await apiPost<Result>(endpoint, body)
      if (!Array.isArray(res.files)) throw new Error()
      if (res.files.length || res.removedProject) {
        try { await onChanged(body.action, res.files, res.removedProject) }
        catch {
          reload({ error: true, text: tr('已处理，但侧栏更新失败，请刷新页面。', 'Changes saved, but the sidebar failed to refresh. Reload the page.') })
          return
        }
      }
      const partial = !res.ok || res.skipped > 0 || res.files.length !== body.items.length
      if (purge && !partial) { onClose(); return }
      const done = `${actions[body.action]} · ${res.files.length}`
      reload(partial ? {
        error: true, text: done + tr(`；跳过 ${res.skipped} 条。对话可能已更改或受到保护，请重新核对。`,
          `; skipped ${res.skipped}. Chats may have changed or become protected. Review the refreshed list.`),
      } : { text: done })
    } catch (err) {
      const info = err instanceof Error ? err.message : ''
      const message = info === '工程仍有任务运行，请稍后重试'
        ? tr(info, 'This project still has running tasks. Try again later.')
        : tr('未能完成操作，请重新核对列表。' + info, 'Could not complete the operation. Chats may have changed or become unavailable. Review the refreshed list.')
      reload({ error: true, text: message })
    } finally {
      setPending(null)
      setBusy('')
    }
  }

  async function exportChats() {
    setNotice(undefined)
    exporting.current = true
    try {
      const parts: string[] = []
      for (const [i, row] of selected.entries()) {
        setBusy(`${tr('导出中', 'Exporting')} ${i + 1} / ${selected.length}`)
        const res = await apiPost<{ ok: boolean; markdown: string }>('/api/session/export', { file: row.file })
        if (!exporting.current) return
        if (!res.ok || typeof res.markdown !== 'string') throw new Error()
        if (i) parts.push('\n\n---\n\n')
        parts.push(res.markdown)
      }
      const url = URL.createObjectURL(new Blob(parts, { type: 'text/markdown;charset=utf-8' }))
      const link = document.createElement('a')
      link.href = url
      link.download = `pix-chats-${new Date().toISOString().slice(0, 10)}.md`
      link.click()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
      setNotice({ text: tr(`已合并导出 ${selected.length} 条对话。`, `Exported ${selected.length} chats as one Markdown file.`) })
    } catch {
      setNotice({ error: true, text: tr('导出失败，未生成文件。请刷新后重试。', 'Export failed. No file created. Refresh and try again.') })
    } finally {
      exporting.current = false
      setBusy('')
    }
  }

  const closeLabel = pending ? tr('取消', 'Cancel') : tr('关闭', 'Close')
  return <dialog className="chat-manager" ref={dialog} aria-label={pending ? actions[pending.body.action] : title}
    onCancel={e => { e.preventDefault(); close() }}>
    <header className="cm-line cm-head">
      <strong>{pending ? tr('确认操作', 'Confirm changes') : title}</strong>
      <div className="cm-space" />
      {!pending && !fixed && data && <StorageStats sessions={data.catalog.sessions} />}
      {!pending && <button aria-label={tr('刷新', 'Refresh')} title={tr('刷新', 'Refresh')}
        disabled={loading || !!busy} onClick={() => reload()}><RefreshCw size={15} className={loading ? 'spin' : ''} /></button>}
      <button aria-label={closeLabel} title={closeLabel} disabled={!!busy} onClick={close}><X size={17} /></button>
    </header>
    {pending ? <Confirmation change={pending} label={actions[pending.body.action]} project={projectName}
      omitted={archived} busy={busy} onCancel={close} onSubmit={submit} /> : <>
    {notice && <div className="cm-notice" role={notice.error ? 'alert' : 'status'}>{notice.text}</div>}
    {busy && <div className="cm-line cm-notice" role="status">{busy}
      <button onClick={() => { exporting.current = false }}>{tr('停止', 'Stop')}</button>
    </div>}
    {loading || !data ? <div className="cm-empty">{loading ? tr('正在读取对话', 'Loading chats') :
      <button onClick={() => reload()}>{tr('重试', 'Retry')}</button>}</div> :
    <fieldset className="cm-frame" disabled={!!busy}>
      {!fixed && <nav className="cm-line cm-tabs">
        {(Object.keys(tabs) as (keyof typeof tabs)[]).map(key => {
          const Icon = tabs[key]
          return <button key={key} aria-pressed={mode === key} onClick={() => {
            if (key === mode) return
            const next = { mode: key, project }
            reset()
            setRequest(next)
            setFilters(defaults(next))
          }}><Icon size={15} />{titles[key]}</button>
        })}
      </nav>}
      <div className="cm-tools">
        {fixed ? <div className="cm-project"><strong>{projectName}</strong>
          <span>{tr('普通对话', 'Active')} {scoped.length - archived} · {tr('已归档', 'Archived')} {archived} · {formatSize(bytes(scoped))}</span>
        </div> : <FilterBar filters={filters} names={names} trash={trash} update={update} />}
        <div className="cm-line cm-protect">
          <ShieldCheck size={15} />
          <label><input type="checkbox" checked={filters.protectMarked} onChange={e => update({ protectMarked: e.target.checked })} />
            {tr('保护置顶和收藏', 'Protect pinned & favorite chats')}</label>
          {trash && !project && !filters.query && filters.status === 'all' && !filters.days && filters.kind === 'all' && <>
            <div className="cm-space" />
            <button disabled={!rows.length || !!locks.size || (filters.protectMarked && rows.some(r => r.favorite || r.pinned))}
              title={tr('清空前需确认范围，有保护项时请先处理保护项。', 'Review all items first. Protected chats block emptying trash.')}
              onClick={() => review('purge', ids(rows))}><Trash2 size={14} />{tr('清空回收站', 'Empty trash')}</button>
          </>}
          {mode === 'clean' && <label><input type="checkbox" checked={filters.keepRecent} onChange={e => update({ keepRecent: e.target.checked })} />
            {tr('每个工程保留最近 10 条', 'Keep newest 10 per project')}</label>}
          {(purge || mode === 'clear') && <label><input type="checkbox" checked={filters.status === 'all'}
            onChange={e => update({ status: e.target.checked ? 'all' : 'active' })} />{tr('包含已归档对话', 'Include archived chats')}</label>}
        </div>
      </div>
      {purge && !view.canPurge && <div className="cm-notice" role="alert">{locks.size
        ? tr('范围内有受保护的对话，不能部分删除。请检查锁定原因。', 'Protected chats block project removal. Check the lock labels below.')
        : tr('工程不在列表中，无法删除。', 'Cannot remove an unlisted project.')}</div>}
      <div className="cm-line cm-summary">
        {!purge && <>
          <label><input type="checkbox" disabled={!eligible.length}
            checked={!!eligible.length && selected.length === eligible.length}
            ref={el => { if (el) el.indeterminate = !!selected.length && selected.length < eligible.length }}
            onChange={e => { anchor.current = -1; setChecked(ids(e.target.checked ? eligible : [])) }} />
            {tr('全选', 'Select all')}</label>
          <button disabled={!eligible.length} onClick={() => {
            anchor.current = -1
            setChecked(ids(eligible.filter(r => !selection.has(r.file))))
          }}>{tr('反选', 'Invert')}</button>
        </>}
        <span>{tr('匹配', 'Matches')} {sizeOf(rows)}</span>
        {!!locks.size && <span><LockKeyhole size={12} /> {locks.size}</span>}
        <div className="cm-space" />
        {pageCount > 1 && <span className="cm-line cm-pager">
          <button disabled={!page} aria-label={tr('上一页', 'Previous page')} onClick={() => setPage(page - 1)}><ChevronLeft size={14} /></button>
          {page + 1}/{pageCount}
          <button disabled={page + 1 === pageCount} aria-label={tr('下一页', 'Next page')} onClick={() => setPage(page + 1)}><ChevronRight size={14} /></button>
        </span>}
        {!purge && <span className="cm-hint">{tr('按住 Shift 连选', 'Shift-click for range')}</span>}
      </div>
      <div className="cm-list" key={`${page}-${mode}`}>
        {!rows.length && <div className="cm-empty"><Search size={26} />{tr('没有符合条件的对话', 'No matching chats')}</div>}
        {rows.slice(page * pageSize, (page + 1) * pageSize).map((r, i) => {
          const lock = locks.get(r.file)
          const stamp = trash ? r.trashed_at : r.updated_at
          const name = rowTitle(r)
          const open = tr('打开', 'Open') + ' · ' + name
          const index = page * pageSize + i
          return <div key={r.file} className="cm-line cm-row" data-selected={!purge && selection.has(r.file)}>
            <label>
              {!purge && <input type="checkbox" disabled={!!lock} checked={selection.has(r.file)} aria-label={name}
                onChange={e => {
                  setChecked(toggleRange(rows, locks, selection, index, (e.nativeEvent as MouseEvent).shiftKey ? anchor.current : -1))
                  anchor.current = index
                }} />}
              <span className="cm-name">
                <span className="cm-line">
                  {r.pinned && <Pin size={13} aria-label={tr('置顶', 'Pinned')} />}
                  {r.favorite && <Star size={13} fill="currentColor" aria-label={tr('收藏', 'Favorite')} />}
                  <span className="cm-cut" title={name}>{name}</span>
                </span>
                <span className="cm-cut cm-meta" title={r.project}>
                  {r.archived && tr('已归档 · ', 'Archived · ')}{r.missing && tr('工程不存在 · ', 'Missing project · ')}
                  {projectLabel(r.project, names.get(r.project))} ·{' '}
                  {r.turns < 0 ? tr('轮次未知', 'Unknown turns') : tr(`${r.turns} 轮`, r.turns === 1 ? '1 turn' : `${r.turns} turns`)}
                </span>
              </span>
              {lock && <span className="cm-line cm-lock"><LockKeyhole size={12} />{lock === 'recent' ? tr('最近 10 条', 'Newest 10') :
                lock === 'marked' ? tr('已保护', 'Protected') : lock === 'running' ? tr('运行中', 'Running') : tr('已关联', 'Linked')}</span>}
              <span className="cm-meta cm-numbers" title={formatFullTimestamp(stamp)}>
                {formatSize(r.size)}<br />{trash && tr('移入 ', 'Trashed ')}{formatRelativeTime(stamp, lang) || '—'}
              </span>
            </label>
            {!trash && <button title={open} aria-label={open} onClick={() => onOpen(r.project, r.file)}><ExternalLink size={14} /></button>}
          </div>
        })}
      </div>
      {marked && <div className="cm-notice">{tr('已选置顶或收藏对话。保护开启时只能恢复或导出。', 'Marked chats selected. Protection only allows restore or export.')}</div>}
      <footer className="cm-line cm-footer">
        <strong aria-live="polite">{purge ? tr('待删除', 'To delete') : tr('已选', 'Selected')} {sizeOf(purge ? rows : selected)}</strong>
        <div className="cm-space" />
        {!trash && <button disabled={!selected.length || (purge && !view.canPurge)} onClick={exportChats}>
          <Download size={14} />{tr('导出 .md', 'Export .md')}</button>}
        {trash && <button disabled={!selected.length} onClick={() => review('restore')}><RotateCcw size={14} />{actions.restore}</button>}
        {!purge && !trash && mode !== 'clear' && <>
          {filters.status !== 'archived' && <button disabled={marked || !selected.some(r => !r.archived)}
            onClick={() => review('archive')}><Archive size={14} />{actions.archive}</button>}
          {filters.status !== 'active' && <button disabled={marked || !selected.some(r => r.archived)}
            onClick={() => review('unarchive')}><ArchiveRestore size={14} />{actions.unarchive}</button>}
        </>}
        {mode !== 'archive' && <button className="cm-danger" disabled={purge ? !view.canPurge : !selected.length || marked}
          onClick={() => review(purge ? 'purgeProject' : trash ? 'purge' : 'trash')}>
          <Trash2 size={14} />{trash || purge ? actions.purge : actions.trash}</button>}
      </footer>
    </fieldset>}
    </>}
  </dialog>
}

function StorageStats({ sessions }: { sessions: Row[] }) {
  const stats = useMemo(() => storageStats(sessions), [sessions])
  const label = tr('全部工程', 'All projects')
  const groups = { active: tr('普通对话', 'Active'), archived: tr('已归档', 'Archived'), trash: tr('回收站', 'Trash') }
  return <div className="cm-stats" role="group" aria-label={label} title={label}>
    <span>{label}</span>
    {(Object.keys(groups) as (keyof typeof groups)[]).map(key => <span key={key}>
      <b>{groups[key]} </b>{stats[key].count} · {formatSize(stats[key].size)}
    </span>)}
  </div>
}

function FilterBar({ filters: f, names, trash, update }: {
  filters: Filters; names: Map<string, string>; trash: boolean; update: (change: Partial<Filters>) => void
}) {
  const hint = tr('搜索标题或工程', 'Search chats or projects')
  const all = tr('全部工程', 'All projects')
  return <div className="cm-filters">
    <label className="cm-search"><Search size={15} /><input type="search" placeholder={hint} aria-label={hint}
      value={f.query} onChange={e => update({ query: e.target.value })} /></label>
    <select aria-label={tr('工程', 'Project')} value={f.project ?? ''} title={f.project ?? all}
      onChange={e => update({ project: e.target.value || undefined })}>
      <option value="">{all}</option>
      {f.project && !names.has(f.project) && <option value={f.project}>{f.project}</option>}
      {[...names].map(([path, name]) => <option key={path} value={path} title={path}>
        {projectLabel(path, name)}</option>)}
    </select>
    <select aria-label={tr('归档状态', 'Archive status')} value={f.status} onChange={e => update({ status: e.target.value as Filters['status'] })}>
      <option value="active">{tr('未归档', 'Active')}</option>
      <option value="archived">{tr('已归档', 'Archived')}</option>
      <option value="all">{tr('全部状态', 'Any status')}</option>
    </select>
    <select aria-label={tr('筛选条件', 'Filter')} value={f.kind} onChange={e => update({ kind: e.target.value as Filters['kind'] })}>
      <option value="all">{tr('全部类型', 'All types')}</option>
      <option value="blank">{tr('空白对话', 'Empty chats')}</option>
      <option value="single">{tr('单轮对话', 'Single turn')}</option>
      <option value="missing">{tr('工程不存在', 'Missing project')}</option>
      <option value="large">{tr('大小 ≥ 1 MB', 'Size ≥ 1 MB')}</option>
      <option value="pinned">{tr('已置顶', 'Pinned')}</option>
    </select>
    <select aria-label={trash ? tr('移入时间', 'Time in trash') : tr('更新时间', 'Last update')} value={f.days}
      onChange={e => update({ days: Number(e.target.value) })}>
      <option value={0}>{tr('不限时间', 'Any time')}</option>
      {[7, 30, 90].map(d => <option key={d} value={d}>{tr(`${d} 天以前`, `Over ${d} days`)}</option>)}
    </select>
    <select aria-label={tr('排序', 'Sort')} value={f.sort} onChange={e => update({ sort: e.target.value as Filters['sort'] })}>
      <option value="new">{tr('最新优先', 'Newest')}</option>
      <option value="old">{tr('最早优先', 'Oldest')}</option>
      <option value="size">{tr('最大优先', 'Largest')}</option>
      <option value="turns">{tr('轮次最多', 'Most turns')}</option>
    </select>
  </div>
}

function Confirmation({ change, label, project, omitted, busy, onCancel, onSubmit }: {
  change: NonNullable<ReturnType<typeof plan>>; label: string; project?: string; omitted: number
  busy: string; onCancel: () => void; onSubmit: () => void
}) {
  const { rows, body } = change
  const { action } = body
  const purge = action === 'purgeProject'
  const permanent = purge || action === 'purge'
  const archived = rows.filter(r => r.archived).length
  const marked = rows.filter(r => r.pinned || r.favorite).length
  const cancel = useRef<HTMLButtonElement>(null)
  useEffect(() => { cancel.current?.focus() }, [])

  return <>
    <div className="cm-confirm">
      <h2>{label} · {tr(`${rows.length} 条对话`, `${rows.length} ${rows.length === 1 ? 'chat' : 'chats'}`)}</h2>
      <p>{project || tr('全部工程', 'All projects')}</p>
      <p>{tr('普通对话', 'Active')} {rows.length - archived} · {tr('已归档', 'Archived')} {archived} · {tr('置顶或收藏', 'Pinned or favorite')} {marked}</p>
      <p>{permanent ? tr('预计释放', 'Estimated space freed') : tr('总大小', 'Total size')} · {formatSize(bytes(rows))}</p>
      {action === 'archive' && rows.some(r => r.pinned) && <p>{tr('归档将取消对话置顶。', 'Archiving will unpin these chats.')}</p>}
      {purge && <p>{tr('该工程将从列表中移除。回收站中的对话不受影响。', 'The project will be removed from the list. Chats already in trash are unaffected.')}
        {!body.includeArchived && !!omitted && tr(` 保留 ${omitted} 条已归档对话。`, ` Keeping ${omitted} archived chats.`)}</p>}
      {permanent && <div className="cm-line cm-notice" role="alert"><TriangleAlert size={19} />
        {tr('对话记录及其输入草稿将被永久删除，无法撤销。不会删除工程目录、源代码或 Git 仓库。',
          'Chats and their drafts will be permanently deleted. This cannot be undone. Project folders, source code and Git repositories are untouched.')}</div>}
      {action === 'trash' && <p>{tr('可在回收站恢复对话。工程和源代码不会被删除。', 'You can restore chats from Trash. Projects and source files will not be deleted.')}</p>}
      {!!rows.length && <ol>{rows.slice(0, 100).map(r => <li key={r.file}>
        {rowTitle(r)} <span>· {projectLabel(r.project)} · {formatSize(r.size)}</span>
      </li>)}</ol>}
      {rows.length > 100 && <p>{tr(`另有 ${rows.length - 100} 条对话`, `Plus ${rows.length - 100} more chats`)}</p>}
    </div>
    <footer className="cm-line cm-footer">
      <div className="cm-space" />
      <button ref={cancel} disabled={!!busy} onClick={onCancel}>{tr('取消', 'Cancel')}</button>
      <button className={permanent ? 'cm-danger' : 'cm-primary'} disabled={!!busy} onClick={onSubmit}>{busy || label}</button>
    </footer>
  </>
}
