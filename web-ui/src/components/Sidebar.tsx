import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import {
  Archive,
  Brush,
  ListChecks,
  ChevronDown,
  ChevronRight,
  Folder,
  FolderPlus, FolderOpen, ListTree, Clock, Store, KeyRound,
  ListFilter,
  MessageSquare,
  Pin,
  Star,
  Trash2,
  Plus,
  Puzzle,
  Search,
} from 'lucide-react'
import { PixDialog } from './PixDialog'
import { DshSidebarPanels, DshSidebarFooter, type DshPanel } from '../kernel/dshLayout'
import { tr, useLanguage } from '../i18n'
import { formatFullTimestamp, formatRelativeTime, groupSessionsByTime } from './sidebarTime'
import type { ArchivedSessionInfo, ProjectInfo, SessionFlagAction, SessionMeta } from '../api/client'
import type { ManagerRequest } from './ChatManager'

interface SidebarProps {
  version: string
  projects: ProjectInfo[]
  archivedSessions?: ArchivedSessionInfo[]
  runningFiles:string[]
  activeProject: string
  activeSessionFile: string
  page: 'chat' | 'market' | 'memory' | 'settings' | 'workers' | 'blueprint' | 'scheduled' | DshPanel
  theme: 'dark' | 'light'
  codemode: 'off' | 'on' | 'only'
  taskListView?: 'project' | 'time'
  collapsed?: boolean
  focusSearchKey?: number
  pluginCount: number
  onSelectSession: (project: string, sessionFile: string) => void
  onNewChat: (project: string) => void
  onAddProject: (path: string) => Promise<void>
  onToggleTaskListView?: (next: 'project' | 'time') => void
  onOpenArchived?: () => void
  onOpenManager?: (request: ManagerRequest) => void
  onSessionFlag?: (file: string, action: SessionFlagAction) => void
  onRenameSession?: (file: string, curTitle: string) => void
  onForkSession?: (file: string) => void
  onExportSession?: (file: string) => void
  onArchiveSession?: (file: string) => void
  onUnarchiveSession?: (file: string) => void
  onDeleteSession?: (file: string) => void
  onRemoveProject?: (path: string) => void
  onOpenMarket: () => void
  onWorkers?: () => void
  onScheduled: () => void
  onSkills: () => void
  onOpenMemory: () => void
  onOpenCredentials: () => void
  /** 简约模式：隐藏工具图标与动作按钮，只留工程与对话列表。 */
  minimal?: boolean
  onToggleTheme: () => void
  onCycleCodemode: () => void
}

function SessionIcons({ session, running }: { session: SessionMeta; running: boolean }) {
  return <span className="session-icons">
    {running && <i className="run-ring" aria-label={tr('执行中', 'Working')} />}
    {!running && !session.pinned && !session.favorite && <MessageSquare size={12} opacity={0.7} />}
    {session.pinned && <Pin size={12} aria-label={tr('已置顶', 'Pinned')} />}
    {session.favorite && <Star size={12} fill="currentColor" aria-label={tr('已收藏', 'Favorite')} />}
  </span>
}

export function Sidebar(props: SidebarProps) {
  const minimal = Boolean(props.minimal)
  const lang = useLanguage()
  const searchRef = useRef<HTMLInputElement | null>(null)
  const [nowMs, setNowMs] = useState(() => Date.now())
  useEffect(() => {
    const id = window.setInterval(() => setNowMs(Date.now()), 30_000)
    return () => window.clearInterval(id)
  }, [])
  useEffect(() => {
    if (!props.focusSearchKey) return
    searchRef.current?.focus()
    searchRef.current?.select()
  }, [props.focusSearchKey])
  const menuRef = useRef<HTMLDivElement>(null)
  const [sessMenu, setSessMenu] = useState<{
    file: string; title: string; x: number; y: number; project?: string; archived?: boolean; pinned?: boolean; favorite?: boolean
  } | null>(null)
  const [projMenu, setProjMenu] = useState<{ path: string; removable: boolean; x: number; y: number } | null>(null)
  useLayoutEffect(() => {
    const menu = menuRef.current
    const pos = sessMenu || projMenu
    if (!menu || !pos) return
    menu.style.left = `${Math.max(8, Math.min(pos.x, window.innerWidth - menu.offsetWidth - 8))}px`
    menu.style.top = `${Math.max(8, Math.min(pos.y, window.innerHeight - menu.offsetHeight - 8))}px`
  }, [sessMenu, projMenu])
  useEffect(() => {
    if (!sessMenu && !projMenu) return
    const close = () => { setSessMenu(null); setProjMenu(null) }
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close() }
    window.addEventListener('pointerdown', close)
    window.addEventListener('keydown', onKey)
    return () => { window.removeEventListener('pointerdown', close); window.removeEventListener('keydown', onKey) }
  }, [sessMenu, projMenu])
  const [query, setQuery] = useState('')
  const [expanded, setExpanded] = useState<Record<string, boolean>>({})
  const [timeExpanded, setTimeExpanded] = useState<Record<string, boolean>>({})
  const [addingFolder, setAddingFolder] = useState(false)
  const [folderPath, setFolderPath] = useState('')

  const [localTimeView, setLocalTimeView] = useState(false)
  const timeView = props.taskListView ? props.taskListView === 'time' : localTimeView
  const [folderError, setFolderError] = useState('')
  const q = query.trim().toLowerCase()

  const [archivedOpen, setArchivedOpen] = useState(false)
  const [archGroupsOpen, setArchGroupsOpen] = useState<Record<string, boolean>>({})
  const archivedGroups = useMemo(() => {
    const all = props.archivedSessions || []
    const filtered = q
      ? all.filter(s => s.title.toLowerCase().includes(q) || (s.cwd || '').toLowerCase().includes(q))
      : all
    const groups = new Map<string, ArchivedSessionInfo[]>()
    for (const item of filtered) {
      const key = item.project || '__projectless__'
      groups.set(key, [...(groups.get(key) || []), item])
    }
    const nameFor = (key: string) => key === '__projectless__'
      ? tr('未分组', 'Ungrouped')
      : props.projects.find(p => p.path === key)?.name
        || key.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || key
    return [...groups.entries()]
      .map(([key, items]) => ({ key, name: nameFor(key), items }))
      .sort((a, b) => {
        if (a.key === '__projectless__') return 1
        if (b.key === '__projectless__') return -1
        return a.name.localeCompare(b.name)
      })
  }, [props.archivedSessions, props.projects, q])
  const archivedTotal = (props.archivedSessions || []).length
  useEffect(() => {
    if (props.activeSessionFile
      && (props.archivedSessions || []).some(s => s.file === props.activeSessionFile)) {
      setArchivedOpen(true)
    }
  }, [props.activeSessionFile, props.archivedSessions])

  const timeGroups = useMemo(
    () => (timeView ? groupSessionsByTime(props.projects, props.runningFiles, query, lang, nowMs) : []),
    [timeView, props.projects, props.runningFiles, query, lang, nowMs],
  )

  function openSessionMenu(e: React.MouseEvent, session: SessionMeta) {
    e.preventDefault()
    setProjMenu(null)
    setSessMenu({ ...session, x: e.clientX, y: e.clientY })
  }

  function updateFlag(action: SessionFlagAction) {
    if (!sessMenu) return
    setSessMenu(null)
    props.onSessionFlag?.(sessMenu.file, action)
  }

  function manageProject(mode: ManagerRequest['mode']) {
    if (!projMenu || (mode === 'purgeProject' && !projMenu.removable)) return
    setProjMenu(null)
    props.onOpenManager?.({ mode, project: projMenu.path })
  }

  function toggleTaskView() {
    const next = !timeView
    if (props.onToggleTaskListView) props.onToggleTaskListView(next ? 'time' : 'project')
    else setLocalTimeView(next)
  }

  function toggleProj(path: string) {
    setExpanded((prev) => ({ ...prev, [path]: prev[path] === false ? true : false }))
  }

  function toggleTimeGroup(key: string) {
    setTimeExpanded((prev) => ({ ...prev, [key]: prev[key] === false ? true : false }))
  }

  async function submitFolder(e: React.FormEvent) {
    e.preventDefault()
    if (!folderPath.trim()) return
    try { await props.onAddProject(folderPath.trim()) } catch { setFolderError('无法打开此目录，请检查路径是否存在。'); return }
    setFolderError('')
    setFolderPath('')
    setAddingFolder(false)
  }

  return (
    <aside className="left-sidebar" style={props.collapsed ? { display: 'none' } : undefined}>
      <div className="sidebar-head">
        <div className="brand-row"><img width="32" height="32" alt="Pix" src={new URL('../../../assets/pix.png', import.meta.url).href}/>{props.version && <small>V{props.version}</small>}</div>
        {/* 简约模式：视图切换保留（它改变列表本身），其余工具图标省略。 */}
        <div className="side-tools">
          <button
            title={timeView ? tr('切换到工程视图', 'Switch to Project view') : tr('切换到时间视图', 'Switch to Time view')}
            aria-label={timeView ? tr('时间视图', 'Time view') : tr('工程视图', 'Project view')}
            aria-pressed={timeView}
            onClick={toggleTaskView}
          >
            <ListTree/>
          </button>
          {!minimal && <>
            <button title={tr("新建工程（选择已有工程目录）","Add project directory")} onClick={() => setAddingFolder(true)}><FolderPlus/></button>
            <button title={tr("打开文件夹","Open folder")} onClick={() => setAddingFolder(true)}><FolderOpen/></button>
            {props.onOpenArchived && <button title={tr("已归档对话","Archived chats")} onClick={props.onOpenArchived}><Archive/></button>}
            <button title={tr("拓展中心","Extensions")} onClick={props.onSkills}><Puzzle/></button>
            <button title={tr("插件市场","Plugin market")} onClick={props.onOpenMarket}><Store/></button>
          </>}
        </div>
      </div>
      <div className="sidebar-actions">
        {/* 简约模式只省略 Pix 自带的入口；插件注册的面板保留（它们是功能，不是装饰）。 */}
        {!minimal && <>
          <button className="side-action" onClick={props.onOpenCredentials}><KeyRound/>{tr('登录密钥','Credentials')}</button>
          <button className="side-action" onClick={() => props.onNewChat('__projectless__')}><Plus/>{tr('新建对话','New chat')}</button>
          <button className="side-action" onClick={props.onScheduled}><Clock/>{tr('定时任务','Scheduled tasks')}</button>
          <button className="side-action" onClick={props.onOpenMarket}><Store/>{tr('插件市场','Plugin market')}</button>
        </>}
        <DshSidebarPanels active={typeof props.page === 'string' ? undefined : props.page}/>
        {!minimal && props.onWorkers && <button type="button" className="side-action" onClick={props.onWorkers}
          aria-current={props.page === 'workers' || props.page === 'blueprint' ? 'page' : undefined}>
          <ListChecks/>{tr('任务中心', 'Task center')}</button>}
        {addingFolder && <PixDialog title={tr("打开工程文件夹","Open project folder")} onClose={() => setAddingFolder(false)}>
          <form onSubmit={submitFolder} className="dsw-plugin-stack"><label htmlFor="folder">{tr("工程目录","Project directory")}</label>
          <input id="folder" className="dsw-input" placeholder={tr("输入已有工程的完整路径","Enter the path of an existing project")} value={folderPath} onChange={e => setFolderPath(e.target.value)} autoFocus/>
          {folderError && <small role="alert">{folderError}</small>}<button className="dsw-btn-primary" type="submit">{tr("打开","Open")}</button></form>
        </PixDialog>}

        <div style={{ position: 'relative' }}>
          <Search
            size={13}
            style={{
              position: 'absolute',
              left: 10,
              top: '50%',
              transform: 'translateY(-50%)',
              color: 'var(--dsw-alias-text-muted)',
            }}
          />
          <input
            ref={searchRef}
            className="dsw-input"
            style={{ paddingLeft: 30 }}
            placeholder={tr('搜索对话或工程','Search chats or projects')}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
        <div className="side-caption">
          {timeView ? tr('最近对话', 'Recents') : tr('工程', 'Projects')}
          {props.onOpenManager && <div className="side-chat-tools" role="group" aria-label={tr('对话管理', 'Chat management')}>
            <button type="button" title={tr('批量管理对话', 'Manage chats')} onClick={() => props.onOpenManager?.({ mode: 'manage' })}>
              {!minimal && <ListFilter size={14} />}{tr('对话管理', 'Manage')}
            </button>
            {!minimal && <>
              <button type="button" title={tr('智能清理', 'Clean up chats')} aria-label={tr('智能清理', 'Clean up chats')}
                onClick={() => props.onOpenManager?.({ mode: 'clean' })}><Brush size={14} /></button>
              <button type="button" title={tr('收藏的对话', 'Favorites')} aria-label={tr('收藏的对话', 'Favorites')}
                onClick={() => props.onOpenManager?.({ mode: 'favorites' })}><Star size={14} /></button>
              <button type="button" title={tr('回收站', 'Trash')} aria-label={tr('回收站', 'Trash')}
                onClick={() => props.onOpenManager?.({ mode: 'trash' })}><Trash2 size={14} /></button>
            </>}
          </div>}
        </div>
      </div>

      <div className="sidebar-scroll">
        {timeView && timeGroups.map((group) => {
          const isOpen = timeExpanded[group.key] !== false
          return (
            <div className="proj-group time-group" key={group.key} data-time-group={group.key}>
              <div
                className="proj-header time-group-header"
                aria-expanded={isOpen}
                onClick={() => toggleTimeGroup(group.key)}
              >
                {isOpen
                  ? <ChevronDown size={13} className="proj-folder-icon" />
                  : <ChevronRight size={13} className="proj-folder-icon" />}
                <span className="proj-name time-group-title">{group.title}</span>
                {!isOpen && group.items.some(it => it.session.unread) && (
                  <i className="unread-dot" aria-label={tr('未读', 'Unread')} />
                )}
              </div>
              {isOpen && group.items.map(({ projectPath, projectName, session: s }) => {
                const active = props.page === 'chat' && props.activeSessionFile === s.file
                const rel = formatRelativeTime(s.updated_at, lang, nowMs)
                const full = formatFullTimestamp(s.updated_at)
                const tip = [s.title, projectName, full].filter(Boolean).join('\n')
                return (
                  <div
                    key={s.file}
                    className={active ? 'session-row session-time-row active' : 'session-row session-time-row'}
                    title={tip}
                    onClick={() => props.onSelectSession(projectPath, s.file)}
                    onContextMenu={e => openSessionMenu(e, s)}
                  >
                    <div className="session-time-main">
                      <SessionIcons session={s} running={props.runningFiles.includes(s.file)} />
                      <span className="session-name">{s.title}</span>
                      {rel && <time className="session-time">{rel}</time>}
                      {s.unread && <i className="unread-dot" aria-label={tr('未读', 'Unread')} />}
                    </div>
                    {projectName && <span className="session-proj-sub">{projectName}</span>}
                  </div>
                )
              })}
            </div>
          )
        })}
        {!timeView && props.projects.map((proj) => {
          const isOpen = expanded[proj.path] !== false
          const sessions = q
            ? proj.sessions.filter(
                (s) =>
                  s.title.toLowerCase().includes(q) || proj.name.toLowerCase().includes(q)
              )
            : proj.sessions
          if (q && sessions.length === 0 && !proj.name.toLowerCase().includes(q)) {
            return null
          }
          const isActiveProj = props.page === 'chat' && props.activeProject === proj.path
          return (
            <div className="proj-group" key={proj.path}>
              <div
                className={isActiveProj ? 'proj-header active' : 'proj-header'}
                data-folder-state={isOpen ? 'open' : 'closed'}
                aria-expanded={isOpen}
                onClick={() => toggleProj(proj.path)}
                onContextMenu={e => {
                  e.preventDefault()
                  setSessMenu(null)
                  const removable = proj.kind === 'project' && !proj.path.startsWith('__')
                  setProjMenu({ path: proj.path, removable, x: e.clientX, y: e.clientY })
                }}
              >
                {isOpen ? <FolderOpen size={14} className="proj-folder-icon" /> : <Folder size={14} className="proj-folder-icon" />}
                <span className="proj-name">
                  {proj.name}
                </span>{!isOpen&&sessions.some(s=>s.unread)&&<i className="unread-dot" aria-label={tr('未读','Unread')}/>}
                <span
                  className="proj-plus"
                  title={tr("在此工程新建对话","New chat in this project")}
                  onClick={(e) => {
                    e.stopPropagation()
                    props.onNewChat(proj.path)
                  }}
                >
                  <Plus size={13} />
                </span>
              </div>
              {isOpen &&
                sessions.map((s) => {
                  const active = props.page === 'chat' && props.activeSessionFile === s.file
                  const rel = formatRelativeTime(s.updated_at, lang, nowMs)
                  const full = formatFullTimestamp(s.updated_at)
                  return (
                    <div
                      key={s.file}
                      className={active ? 'session-row active' : 'session-row'}
                      title={full ? s.title + '\n' + full : s.title}
                      onClick={() => props.onSelectSession(proj.path, s.file)}
                      onContextMenu={e => openSessionMenu(e, s)}
                    >
                      <SessionIcons session={s} running={props.runningFiles.includes(s.file)} />
                      <span className="session-name">{s.title}</span>
                      {rel&&<time className="session-time">{rel}</time>}
                      {s.unread&&<i className="unread-dot" aria-label={tr('未读','Unread')}/>}
                    </div>
                  )
                })}
            </div>
          )
        })}
        {!timeView && archivedTotal > 0 && (
          <div className="proj-group archived-group">
            <div
              className="proj-header archived-header"
              aria-expanded={archivedOpen}
              onClick={() => setArchivedOpen(v => !v)}
            >
              {archivedOpen ? <ChevronDown size={13} className="proj-folder-icon" /> : <ChevronRight size={13} className="proj-folder-icon" />}
              <span className="proj-name archived-title">{tr(`已归档 (${archivedTotal})`, `Archived (${archivedTotal})`)}</span>
            </div>
            {archivedOpen && archivedGroups.map(group => {
              const groupOpen = archGroupsOpen[group.key] !== false
              return (
                <div className="archived-subgroup" key={group.key}>
                  <div
                    className="archived-group-head"
                    title={group.key}
                    onClick={() => setArchGroupsOpen(prev => ({ ...prev, [group.key]: !groupOpen }))}
                  >
                    {groupOpen ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
                    <Folder size={12} className="proj-folder-icon" />
                    <span className="proj-name">{group.name}</span>
                    <span className="archived-group-count">{group.items.length}</span>
                  </div>
                  {groupOpen && group.items.map(s => {
                    const active = props.page === 'chat' && props.activeSessionFile === s.file
                    const rel = formatRelativeTime(s.mtime * 1000, lang, nowMs)
                    return (
                      <div
                        key={s.file}
                        className={`session-row archived-session-row${active ? ' active' : ''}`}
                        title={`${s.title}\n${s.cwd || ''}`}
                        onClick={() => props.onSelectSession(s.project || '__projectless__', s.file)}
                        onContextMenu={e => {
                          e.preventDefault()
                          setProjMenu(null)
                          setSessMenu({ file: s.file, title: s.title, x: e.clientX, y: e.clientY, project: s.project, archived: true })
                        }}
                      >
                        <Archive size={12} style={{ flexShrink: 0, opacity: 0.7 }} />
                        <span className="session-name">{s.title}</span>
                        {rel && <time className="session-time">{rel}</time>}
                      </div>
                    )
                  })}
                </div>
              )
            })}
            {archivedOpen && archivedGroups.length === 0 && (
              <p className="dsw-muted" style={{ fontSize: 11.5, padding: '2px 10px' }}>{tr('没有匹配的已归档对话', 'No matching archived chats')}</p>
            )}
          </div>
        )}
      </div>
      <DshSidebarFooter/>
      {sessMenu && (
        <div
          className="pix-ctx-menu"
          role="menu"
          ref={menuRef}
          onPointerDown={e => e.stopPropagation()}
        >
          {sessMenu.archived ? <>
            <button type="button" className="pix-ctx-item" onClick={() => { const m = sessMenu; setSessMenu(null); if (m.project) props.onSelectSession(m.project, m.file) }}><span>{tr('打开对话', 'Open chat')}</span></button>
            {props.onUnarchiveSession && <button type="button" className="pix-ctx-item" onClick={() => { const m = sessMenu; setSessMenu(null); props.onUnarchiveSession?.(m.file) }}><span>{tr('恢复（取消归档）', 'Restore (unarchive)')}</span></button>}
          </> : <>
            {props.onSessionFlag && <>
              <button type="button" className="pix-ctx-item" onClick={() => updateFlag(sessMenu.pinned ? 'unpin' : 'pin')}>
                <span>{sessMenu.pinned ? tr('取消置顶', 'Unpin chat') : tr('置顶对话', 'Pin chat')}</span><Pin size={13} />
              </button>
              <button type="button" className="pix-ctx-item" onClick={() => updateFlag(sessMenu.favorite ? 'unfavorite' : 'favorite')}>
                <span>{sessMenu.favorite ? tr('取消收藏', 'Remove from favorites') : tr('收藏对话', 'Add to favorites')}</span><Star size={13} />
              </button>
              <div className="pix-ctx-sep" />
            </>}
            {props.onRenameSession && <button type="button" className="pix-ctx-item" onClick={() => { const m = sessMenu; setSessMenu(null); props.onRenameSession?.(m.file, m.title) }}><span>{tr('重命名对话', 'Rename chat')}</span></button>}
            {props.onForkSession && <button type="button" className="pix-ctx-item" onClick={() => { const m = sessMenu; setSessMenu(null); props.onForkSession?.(m.file) }}><span>{tr('复制整个对话', 'Clone entire chat')}</span></button>}
            {props.onExportSession && <button type="button" className="pix-ctx-item" onClick={() => { const m = sessMenu; setSessMenu(null); props.onExportSession?.(m.file) }}><span>{tr('导出 Markdown', 'Export Markdown')}</span></button>}
            {props.onArchiveSession && <button type="button" className="pix-ctx-item" onClick={() => { const m = sessMenu; setSessMenu(null); props.onArchiveSession?.(m.file) }}><span>{tr('归档对话', 'Archive chat')}</span></button>}
          </>}
          {props.onDeleteSession && <>
            <div className="pix-ctx-sep" />
            <button type="button" className="pix-ctx-item" onClick={() => { setSessMenu(null); props.onDeleteSession?.(sessMenu.file) }}>
              <span>{tr('删除对话（移入回收站）', 'Delete chat (move to trash)')}</span>
            </button>
          </>}
        </div>
      )}
      {projMenu && (
        <div className="pix-ctx-menu" role="menu" ref={menuRef} onPointerDown={e => e.stopPropagation()}>
          <button type="button" className="pix-ctx-item" onClick={() => { setProjMenu(null); props.onNewChat(projMenu.path) }}>
            <span>{tr('新建对话', 'New chat')}</span>
          </button>
          {props.onOpenManager && <>
            <div className="pix-ctx-sep" />
            <button type="button" className="pix-ctx-item" onClick={() => manageProject('manage')}>{tr('批量管理对话', 'Manage chats')}</button>
            <button type="button" className="pix-ctx-item" onClick={() => manageProject('clean')}>{tr('清理对话', 'Clean up chats')}</button>
            <button type="button" className="pix-ctx-item" onClick={() => manageProject('archive')}>{tr('归档全部对话', 'Archive all chats')}</button>
            <button type="button" className="pix-ctx-item" onClick={() => manageProject('clear')}>{tr('清空对话（移入回收站）', 'Move all chats to trash')}</button>
          </>}
          {projMenu.removable && <>
            <div className="pix-ctx-sep" />
            {props.onRemoveProject && <button type="button" className="pix-ctx-item" onClick={() => { setProjMenu(null); props.onRemoveProject?.(projMenu.path) }}>
              <span>{tr('从列表移除（保留对话）', 'Remove from list (keep chats)')}</span>
            </button>}
            {props.onOpenManager && <button type="button" className="pix-ctx-item project-purge" onClick={() => manageProject('purgeProject')}>
              <span>{tr('移除工程并彻底删除对话', 'Remove project and permanently delete chats')}</span>
              <small>{tr('保留工程目录和源代码', 'Keeps project files and source code')}</small>
            </button>}
          </>}
        </div>
      )}
    </aside>
  )
}
