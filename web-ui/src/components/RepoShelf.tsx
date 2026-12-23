import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  Check,
  Copy,
  ExternalLink,
  Folder,
  FolderOpen,
  GitBranch,
  GitCommitHorizontal,
  GitFork,
  Laptop,
  Plus,
  RefreshCw,
  Search,
  Trash2,
} from 'lucide-react'
import { tr, useLanguage } from '../i18n'
import './RepoShelf.css'

export interface WorktreeInfo {
  path: string
  branch: string
  head: string
  bare: boolean
  prunable: boolean
}

export interface RepoInfo {
  root: string
  branch: string
  head: string
  github: string
  github_url: string
  branches: string[]
  worktrees: WorktreeInfo[]
}

export interface WorkspaceShelfData {
  project: string
  name: string
  is_projectless: boolean
  main_folder: string
  folders: string[]
  is_git: boolean
  repo: RepoInfo | null
}

export interface RepoShelfProps {
  project: string
  projectName: string
  fallbackBranch?: string
  busy?: boolean
  onShelfChanged?: () => void
  onToast?: (msg: string) => void
}

type ShelfMenu = 'folders' | 'local' | 'git' | null

interface ApiResult<T> {
  ok: boolean
  status: number
  data: T & { error?: string; code?: string }
}

async function postJson<T>(url: string, body: Record<string, unknown>): Promise<ApiResult<T>> {
  const res = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  const data = (await res.json().catch(() => ({}))) as T & { error?: string; code?: string }
  return { ok: res.ok, status: res.status, data }
}

function normPathKey(path: string): string {
  return path.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase()
}

function samePath(a?: string | null, b?: string | null): boolean {
  if (!a || !b) return false
  return normPathKey(a) === normPathKey(b)
}

function folderBaseName(path: string): string {
  const trimmed = path.replace(/[\\/]+$/, '')
  if (!trimmed) return path
  const parts = trimmed.split(/[\\/]/)
  return parts[parts.length - 1] || trimmed
}

function suggestWorktreePath(repoRoot: string, branch: string): string {
  const cleaned = repoRoot.replace(/[\\/]+$/, '')
  const sep = cleaned.includes('\\') ? '\\' : '/'
  const idx = Math.max(cleaned.lastIndexOf('\\'), cleaned.lastIndexOf('/'))
  const parent = idx > 0 ? cleaned.slice(0, idx) : cleaned
  const slug = branch.trim().replace(/[\\/:*?"<>|\s]+/g, '-') || 'worktree'
  return `${parent}${sep}${slug}`
}

async function copyText(text: string): Promise<boolean> {
  if (!text) return false
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    // Fallback to textarea copy below.
  }
  try {
    const el = document.createElement('textarea')
    el.value = text
    el.style.position = 'fixed'
    el.style.opacity = '0'
    document.body.appendChild(el)
    el.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(el)
    return ok
  } catch {
    return false
  }
}

export function RepoShelf(props: RepoShelfProps) {
  useLanguage()
  const shelfRef = useRef<HTMLDivElement | null>(null)
  const reqIdRef = useRef(0)

  const [shelf, setShelf] = useState<WorkspaceShelfData | null>(null)
  const [loading, setLoading] = useState(false)
  const [working, setWorking] = useState(false)
  const [openMenu, setOpenMenu] = useState<ShelfMenu>(null)
  const [error, setError] = useState<string | null>(null)

  // Folders popover state
  const [showAddFolderForm, setShowAddFolderForm] = useState(false)
  const [newFolderPath, setNewFolderPath] = useState('')

  // Git popover state
  const [branchSearch, setBranchSearch] = useState('')
  const [confirmBranch, setConfirmBranch] = useState<string | null>(null)
  const [dirtyPrompt, setDirtyPrompt] = useState<{ branch: string; message: string } | null>(null)
  const [showNewBranchForm, setShowNewBranchForm] = useState(false)
  const [newBranchName, setNewBranchName] = useState('')
  const [showNewWorktreeForm, setShowNewWorktreeForm] = useState(false)
  const [wtBranchName, setWtBranchName] = useState('')
  const [wtDestination, setWtDestination] = useState('')
  const [wtDestTouched, setWtDestTouched] = useState(false)

  const resetTransient = useCallback(() => {
    setError(null)
    setShowAddFolderForm(false)
    setNewFolderPath('')
    setBranchSearch('')
    setConfirmBranch(null)
    setDirtyPrompt(null)
    setShowNewBranchForm(false)
    setNewBranchName('')
    setShowNewWorktreeForm(false)
    setWtBranchName('')
    setWtDestination('')
    setWtDestTouched(false)
  }, [])

  const closeMenu = useCallback(() => {
    setOpenMenu(null)
    resetTransient()
  }, [resetTransient])

  const openGitWindow = useCallback(() => {
    closeMenu()
    const open = (window as any).pixDesktop?.openGitWindow
    if (typeof open === 'function') {
      void open(props.project)
      return
    }
    window.open(`/?pixGit=1&project=${encodeURIComponent(props.project || '')}`, '_blank', 'width=1240,height=840')
  }, [closeMenu, props.project])

  const fetchShelf = useCallback(async (projectKey: string) => {
    const id = ++reqIdRef.current
    setLoading(true)
    try {
      const res = await fetch(`/api/workspace/shelf?project=${encodeURIComponent(projectKey || '')}`, {
        cache: 'no-store',
      })
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      const data = (await res.json()) as WorkspaceShelfData
      if (id === reqIdRef.current) {
        setShelf(data)
      }
    } catch {
      if (id === reqIdRef.current) {
        setShelf(null)
      }
    } finally {
      if (id === reqIdRef.current) {
        setLoading(false)
      }
    }
  }, [])

  useEffect(() => {
    closeMenu()
    void fetchShelf(props.project)
  }, [props.project, fetchShelf, closeMenu])

  // Dismiss on outside click or Escape key
  useEffect(() => {
    if (!openMenu) return
    function onPointerDown(e: MouseEvent) {
      if (shelfRef.current && !shelfRef.current.contains(e.target as Node)) {
        closeMenu()
      }
    }
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === 'Escape') {
        e.stopPropagation()
        closeMenu()
      }
    }
    document.addEventListener('mousedown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [openMenu, closeMenu])

  const toggleMenu = (menu: Exclude<ShelfMenu, null>) => {
    if (openMenu === menu) {
      closeMenu()
      return
    }
    resetTransient()
    setOpenMenu(menu)
    void fetchShelf(props.project)
  }

  const effectiveProject = shelf?.project ?? props.project
  const folders = shelf?.folders?.length
    ? shelf.folders
    : shelf?.main_folder
      ? [shelf.main_folder]
      : []
  const localPath = shelf?.repo?.root || shelf?.main_folder || ''
  const activeWorktrees = useMemo(
    () => (shelf?.repo?.worktrees || []).filter((wt) => !wt.bare && !wt.prunable && Boolean(wt.path)),
    [shelf?.repo?.worktrees],
  )
  const isGit = shelf ? shelf.is_git : Boolean(props.fallbackBranch)
  const branchLabel = shelf?.repo
    ? shelf.repo.branch || `${tr('游离 HEAD', 'Detached HEAD')} ${shelf.repo.head.slice(0, 8)}`
    : props.fallbackBranch || ''

  const worktreeBranchSet = useMemo(() => {
    const map = new Map<string, string>()
    for (const wt of activeWorktrees) {
      if (wt.branch) map.set(wt.branch, wt.path)
    }
    return map
  }, [activeWorktrees])

  const filteredBranches = useMemo(() => {
    const all = shelf?.repo?.branches || []
    const q = branchSearch.trim().toLowerCase()
    if (!q) return all
    return all.filter((b) => b.toLowerCase().includes(q))
  }, [shelf?.repo?.branches, branchSearch])

  const notify = (msg: string) => {
    props.onToast?.(msg)
  }

  // ---- Folder actions ----
  const handleFolderAction = async (action: 'add' | 'remove' | 'set_main', folder: string) => {
    const trimmed = folder.trim()
    if (!trimmed || working) return
    setWorking(true)
    setError(null)
    try {
      const res = await postJson<WorkspaceShelfData>('/api/workspace/folders', {
        project: effectiveProject,
        action,
        folder: trimmed,
      })
      if (!res.ok) {
        setError(res.data.error || `HTTP ${res.status}`)
        return
      }
      setShelf(res.data)
      setShowAddFolderForm(false)
      setNewFolderPath('')
      props.onShelfChanged?.()
      if (action === 'add') notify(tr('已添加工程文件夹', 'Project folder added'))
      else if (action === 'remove') notify(tr('已移除工程文件夹', 'Project folder removed'))
      else notify(tr('已切换主文件夹', 'Main folder switched'))
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setWorking(false)
    }
  }

  const handleAddFolderClick = async () => {
    setError(null)
    const desktop = (window as Window & { pixDesktop?: { chooseFolder?: () => Promise<string | null> } }).pixDesktop
    if (desktop?.chooseFolder) {
      try {
        const picked = await desktop.chooseFolder()
        if (picked) {
          await handleFolderAction('add', picked)
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err))
      }
      return
    }
    setShowAddFolderForm((v) => !v)
  }

  // ---- Local open & copy ----
  const handleOpenFolder = async (targetPath: string) => {
    if (!targetPath || working) return
    setWorking(true)
    setError(null)
    try {
      const res = await postJson<{ ok: boolean }>('/api/workspace/open', {
        project: effectiveProject,
        path: targetPath,
      })
      if (!res.ok) {
        setError(res.data.error || `HTTP ${res.status}`)
        return
      }
      closeMenu()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setWorking(false)
    }
  }

  const handleCopyPath = async () => {
    if (!localPath) return
    const ok = await copyText(localPath)
    if (ok) {
      notify(tr('已复制路径', 'Path copied'))
      closeMenu()
    } else {
      setError(tr('复制失败，请手动复制', 'Copy failed'))
    }
  }

  // ---- Git actions ----
  const handleSwitchBranch = async (branch: string, dirtyAction: 'cancel' | 'stash' | 'keep' = 'cancel') => {
    if (!branch || working) return
    setWorking(true)
    setError(null)
    try {
      const res = await postJson<{ ok: boolean; stash_id?: string; shelf: WorkspaceShelfData }>(
        '/api/workspace/git',
        {
          project: effectiveProject,
          action: 'switch',
          branch,
          dirty_action: dirtyAction,
        },
      )
      if (!res.ok) {
        if (res.status === 409 && res.data.code === 'dirty_worktree') {
          setConfirmBranch(null)
          setDirtyPrompt({
            branch,
            message: res.data.error || tr('工作区存在未提交改动', 'Working tree has uncommitted changes'),
          })
          return
        }
        setError(res.data.error || `HTTP ${res.status}`)
        return
      }
      setShelf(res.data.shelf)
      setConfirmBranch(null)
      setDirtyPrompt(null)
      props.onShelfChanged?.()
      if (res.data.stash_id) {
        notify(
          tr('已切换到 {branch}，改动已暂存 ({stash})', 'Switched to {branch}, changes stashed ({stash})')
            .replace('{branch}', branch)
            .replace('{stash}', res.data.stash_id.slice(0, 10)),
        )
      } else {
        notify(tr('已切换到分支 {branch}', 'Switched to branch {branch}').replace('{branch}', branch))
      }
      closeMenu()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setWorking(false)
    }
  }

  const handleCreateBranch = async (e: React.FormEvent) => {
    e.preventDefault()
    const branch = newBranchName.trim()
    if (!branch || working) return
    setWorking(true)
    setError(null)
    try {
      const res = await postJson<{ ok: boolean; branch: string; shelf: WorkspaceShelfData }>(
        '/api/workspace/git',
        {
          project: effectiveProject,
          action: 'create_branch',
          branch,
        },
      )
      if (!res.ok) {
        setError(res.data.error || `HTTP ${res.status}`)
        return
      }
      setShelf(res.data.shelf)
      setShowNewBranchForm(false)
      setNewBranchName('')
      setConfirmBranch(branch)
      props.onShelfChanged?.()
      notify(tr('已创建分支 {branch}', 'Branch {branch} created').replace('{branch}', branch))
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setWorking(false)
    }
  }

  const handleCreateWorktree = async (e: React.FormEvent) => {
    e.preventDefault()
    const branch = wtBranchName.trim()
    const destination = wtDestination.trim()
    if (!branch || !destination || working) return
    setWorking(true)
    setError(null)
    try {
      const res = await postJson<{ ok: boolean; path: string; shelf: WorkspaceShelfData }>(
        '/api/workspace/git',
        {
          project: effectiveProject,
          action: 'create_worktree',
          branch,
          destination,
        },
      )
      if (!res.ok) {
        setError(res.data.error || `HTTP ${res.status}`)
        return
      }
      setShelf(res.data.shelf)
      setShowNewWorktreeForm(false)
      setWtBranchName('')
      setWtDestination('')
      setWtDestTouched(false)
      props.onShelfChanged?.()
      notify(tr('已创建并切换工作树', 'Worktree created and selected'))
      closeMenu()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setWorking(false)
    }
  }

  const handleSelectWorktree = async (wtPath: string) => {
    if (!wtPath || working) return
    setWorking(true)
    setError(null)
    try {
      const res = await postJson<{ ok: boolean; shelf: WorkspaceShelfData }>(
        '/api/workspace/git',
        {
          project: effectiveProject,
          action: 'select_worktree',
          destination: wtPath,
        },
      )
      if (!res.ok) {
        setError(res.data.error || `HTTP ${res.status}`)
        return
      }
      setShelf(res.data.shelf)
      props.onShelfChanged?.()
      notify(tr('已切换工作树', 'Worktree switched'))
      closeMenu()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setWorking(false)
    }
  }

  const folderButtonTitle = shelf?.main_folder
    ? folders.length > 1
      ? `${tr('主文件夹', 'Main folder')}: ${shelf.main_folder}\n${folders.join('\n')}`
      : shelf.main_folder
    : props.projectName

  const displayProjectName = props.projectName || shelf?.name || tr('工程文件夹', 'Project Folders')

  return (
    <div className="repo-shelf" ref={shelfRef}>
      {/* 1. Project Folders */}
      <div className="repo-shelf-slot">
        <button
          type="button"
          className="repo-shelf-btn"
          data-shelf-btn="folders"
          aria-haspopup="dialog"
          aria-expanded={openMenu === 'folders'}
          title={folderButtonTitle}
          onClick={() => toggleMenu('folders')}
        >
          <Folder size={14} />
          <span className="repo-shelf-btn-label">{displayProjectName}</span>
          {shelf && !shelf.is_projectless && folders.length > 1 && (
            <span className="repo-shelf-count">{folders.length}</span>
          )}
        </button>

        {openMenu === 'folders' && (
          <div
            className="repo-shelf-popover"
            role="dialog"
            aria-label={tr('工程文件夹', 'Project Folders')}
          >
            <div className="repo-shelf-pop-head">
              <span className="repo-shelf-pop-title">{tr('工程文件夹', 'Project Folders')}</span>
              <button
                type="button"
                className="repo-shelf-icon-btn"
                title={tr('刷新', 'Refresh')}
                disabled={loading || working}
                onClick={() => void fetchShelf(props.project)}
              >
                <RefreshCw size={13} className={loading ? 'spin' : undefined} />
              </button>
            </div>

            {error && <div className="repo-shelf-error" role="alert">{error}</div>}

            <div className="repo-shelf-list">
              {folders.length === 0 ? (
                <div className="repo-shelf-empty">{tr('暂无可用文件夹', 'No folders available')}</div>
              ) : (
                folders.map((folder) => {
                  const isMain = samePath(folder, shelf?.main_folder)
                  const canSwitch = Boolean(shelf && !shelf.is_projectless && !isMain && !props.busy && !working)
                  const canRemove = Boolean(
                    shelf && !shelf.is_projectless && folders.length > 1 && !props.busy && !working,
                  )
                  return (
                    <div key={folder} className={isMain ? 'repo-shelf-row is-active' : 'repo-shelf-row'}>
                      <button
                        type="button"
                        className="repo-shelf-item"
                        title={folder}
                        disabled={isMain ? false : !canSwitch}
                        onClick={() => {
                          if (!isMain && canSwitch) void handleFolderAction('set_main', folder)
                        }}
                      >
                        {isMain ? (
                          <Check size={13} className="repo-shelf-check" />
                        ) : (
                          <Folder size={13} />
                        )}
                        <span className="repo-shelf-item-text">
                          <span className="repo-shelf-item-name">{folderBaseName(folder)}</span>
                          <span className="repo-shelf-item-sub">{folder}</span>
                        </span>
                        {isMain && <span className="repo-shelf-pill">{tr('主', 'Main')}</span>}
                      </button>
                      {shelf && !shelf.is_projectless && folders.length > 1 && (
                        <button
                          type="button"
                          className="repo-shelf-remove"
                          title={tr('移出工程', 'Remove folder')}
                          aria-label={tr('移出工程', 'Remove folder')}
                          disabled={!canRemove}
                          onClick={() => void handleFolderAction('remove', folder)}
                        >
                          <Trash2 size={12} />
                        </button>
                      )}
                    </div>
                  )
                })
              )}
            </div>

            {showAddFolderForm && shelf && !shelf.is_projectless && (
              <form
                className="repo-shelf-inline-form"
                onSubmit={(e) => {
                  e.preventDefault()
                  void handleFolderAction('add', newFolderPath)
                }}
              >
                <label>
                  <span>{tr('文件夹路径', 'Folder path')}</span>
                  <input
                    type="text"
                    value={newFolderPath}
                    onChange={(e) => setNewFolderPath(e.target.value)}
                    placeholder={tr('输入本地文件夹绝对路径', 'Enter absolute folder path')}
                    autoFocus
                  />
                </label>
                <div className="repo-shelf-inline-btns">
                  <button
                    type="button"
                    className="repo-shelf-btn-secondary"
                    onClick={() => {
                      setShowAddFolderForm(false)
                      setNewFolderPath('')
                    }}
                  >
                    {tr('取消', 'Cancel')}
                  </button>
                  <button
                    type="submit"
                    className="repo-shelf-btn-primary"
                    disabled={!newFolderPath.trim() || working || props.busy}
                  >
                    {tr('添加', 'Add')}
                  </button>
                </div>
              </form>
            )}

            <div className="repo-shelf-divider" />

            <div className="repo-shelf-actions">
              {shelf && !shelf.is_projectless && (
                <button
                  type="button"
                  className="repo-shelf-item"
                  disabled={working || props.busy}
                  onClick={() => void handleAddFolderClick()}
                >
                  <Plus size={13} />
                  <span>{tr('添加文件夹', 'Add folder')}</span>
                </button>
              )}
              <button
                type="button"
                className="repo-shelf-item"
                disabled={!shelf?.main_folder || working}
                onClick={() => {
                  if (shelf?.main_folder) void handleOpenFolder(shelf.main_folder)
                }}
              >
                <FolderOpen size={13} />
                <span>{tr('打开文件夹', 'Open folder')}</span>
              </button>
            </div>
          </div>
        )}
      </div>

      {/* 2. Local Environment */}
      <div className="repo-shelf-slot">
        <button
          type="button"
          className="repo-shelf-btn"
          data-shelf-btn="local"
          aria-haspopup="dialog"
          aria-expanded={openMenu === 'local'}
          title={shelf?.repo?.github_url || localPath}
          onClick={() => toggleMenu('local')}
        >
          <Laptop size={14} />
          <span className="repo-shelf-btn-label">Local</span>
        </button>

        {openMenu === 'local' && (
          <div
            className="repo-shelf-popover is-local"
            role="dialog"
            aria-label={tr('本地环境', 'Local workspace')}
          >
            <div className="repo-shelf-pop-head">
              <span className="repo-shelf-pop-title">{tr('本地路径', 'Local path')}</span>
            </div>

            {error && <div className="repo-shelf-error" role="alert">{error}</div>}

            <div className="repo-shelf-path-box" title={localPath}>
              {localPath || tr('未定位到本地目录', 'No local directory')}
            </div>

            <div className="repo-shelf-actions">
              <button
                type="button"
                className="repo-shelf-item"
                disabled={!localPath || working}
                onClick={() => void handleOpenFolder(localPath)}
              >
                <FolderOpen size={13} />
                <span>{tr('打开文件夹', 'Open folder')}</span>
              </button>
              <button
                type="button"
                className="repo-shelf-item"
                disabled={!localPath}
                onClick={() => void handleCopyPath()}
              >
                <Copy size={13} />
                <span>{tr('复制路径', 'Copy path')}</span>
              </button>
              {shelf?.repo?.github_url && (
                <a
                  className="repo-shelf-item"
                  href={shelf.repo.github_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  onClick={() => closeMenu()}
                >
                  <ExternalLink size={13} />
                  <span>GitHub ({shelf.repo.github})</span>
                </a>
              )}
            </div>
          </div>
        )}
      </div>

      {/* 3. Git Branch & Worktrees */}
      {isGit && (
        <div className="repo-shelf-slot">
          <button
            type="button"
            className="repo-shelf-btn"
            data-shelf-btn="git"
            aria-haspopup="dialog"
            aria-expanded={openMenu === 'git'}
            title={shelf?.repo ? `${tr('分支与工作树', 'Branches & Worktrees')}\n${shelf.repo.root}` : branchLabel}
            onClick={() => toggleMenu('git')}
          >
            <GitBranch size={14} />
            <span className="repo-shelf-btn-label">{branchLabel}</span>
            {activeWorktrees.length > 1 && (
              <span className="repo-shelf-count" title={tr('工作树数量', 'Worktrees')}>
                {activeWorktrees.length}
              </span>
            )}
          </button>

          {openMenu === 'git' && (
            <div
              className="repo-shelf-popover"
              role="dialog"
              aria-label={tr('分支与工作树', 'Branches & Worktrees')}
            >
              <div className="repo-shelf-pop-head">
                <span className="repo-shelf-pop-title">{tr('分支与工作树', 'Branches & Worktrees')}</span>
                <button
                  type="button"
                  className="repo-shelf-icon-btn"
                  title={tr('刷新', 'Refresh')}
                  disabled={loading || working}
                  onClick={() => void fetchShelf(props.project)}
                >
                  <RefreshCw size={13} className={loading ? 'spin' : undefined} />
                </button>
              </div>

              {props.busy && (
                <div className="repo-shelf-notice">
                  <AlertTriangle size={13} />
                  <span>{tr('请先停止正在运行的任务，再切换分支或工作树', 'Stop the active task before switching branches or worktrees')}</span>
                </div>
              )}

              {error && <div className="repo-shelf-error" role="alert">{error}</div>}

              {/* Dirty worktree decision panel */}
              {dirtyPrompt && (
                <div className="repo-shelf-confirm" role="alertdialog">
                  <div className="repo-shelf-confirm-title">
                    {tr('工作区存在未提交改动', 'Uncommitted changes detected')}
                  </div>
                  <div className="repo-shelf-confirm-desc">{dirtyPrompt.message}</div>
                  <div className="repo-shelf-inline-btns">
                    <button
                      type="button"
                      className="repo-shelf-btn-primary"
                      disabled={working || props.busy}
                      onClick={() => void handleSwitchBranch(dirtyPrompt.branch, 'stash')}
                    >
                      {tr('暂存后切换 (Stash)', 'Stash & Switch')}
                    </button>
                    <button
                      type="button"
                      className="repo-shelf-btn-secondary"
                      disabled={working || props.busy}
                      onClick={() => void handleSwitchBranch(dirtyPrompt.branch, 'keep')}
                    >
                      {tr('保留改动切换', 'Keep & Switch')}
                    </button>
                    <button
                      type="button"
                      className="repo-shelf-btn-secondary"
                      disabled={working}
                      onClick={() => setDirtyPrompt(null)}
                    >
                      {tr('取消', 'Cancel')}
                    </button>
                  </div>
                </div>
              )}

              {/* Branch switch confirmation */}
              {!dirtyPrompt && confirmBranch && (
                <div className="repo-shelf-confirm" role="alertdialog">
                  <div className="repo-shelf-confirm-title">
                    {tr('切换分支', 'Switch branch')}
                  </div>
                  <div className="repo-shelf-confirm-desc">
                    {tr('切换到分支 {branch}？工作目录中的文件将会改变。', 'Switch to branch {branch}? Files in your working directory will change.').replace(
                      '{branch}',
                      confirmBranch,
                    )}
                  </div>
                  <div className="repo-shelf-inline-btns">
                    <button
                      type="button"
                      className="repo-shelf-btn-secondary"
                      disabled={working}
                      onClick={() => setConfirmBranch(null)}
                    >
                      {tr('取消', 'Cancel')}
                    </button>
                    <button
                      type="button"
                      className="repo-shelf-btn-primary"
                      disabled={working || props.busy}
                      onClick={() => void handleSwitchBranch(confirmBranch, 'cancel')}
                    >
                      {tr('确认切换', 'Switch')}
                    </button>
                  </div>
                </div>
              )}

              {/* Branch search */}
              <div className="repo-shelf-search">
                <Search size={13} />
                <input
                  type="text"
                  value={branchSearch}
                  onChange={(e) => setBranchSearch(e.target.value)}
                  placeholder={tr('搜索本地分支', 'Search local branches')}
                />
              </div>

              {/* Local branches list */}
              <div className="repo-shelf-list">
                {filteredBranches.length === 0 ? (
                  <div className="repo-shelf-empty">{tr('没有匹配的本地分支', 'No matching local branches')}</div>
                ) : (
                  filteredBranches.map((branch) => {
                    const isCurrent = branch === shelf?.repo?.branch
                    const wtOwner = worktreeBranchSet.get(branch)
                    const inOtherWorktree = Boolean(wtOwner && !samePath(wtOwner, shelf?.repo?.root))
                    return (
                      <div key={branch} className={isCurrent ? 'repo-shelf-row is-active' : 'repo-shelf-row'}>
                        <button
                          type="button"
                          className="repo-shelf-item"
                          disabled={working || props.busy}
                          onClick={() => {
                            if (isCurrent) return
                            if (inOtherWorktree && wtOwner) {
                              void handleSelectWorktree(wtOwner)
                              return
                            }
                            setError(null)
                            setDirtyPrompt(null)
                            setConfirmBranch(branch)
                          }}
                        >
                          {isCurrent ? (
                            <Check size={13} className="repo-shelf-check" />
                          ) : (
                            <GitBranch size={13} />
                          )}
                          <span className="repo-shelf-item-text">
                            <span className="repo-shelf-item-name">{branch}</span>
                          </span>
                          {inOtherWorktree && (
                            <span className="repo-shelf-pill is-muted">worktree</span>
                          )}
                        </button>
                      </div>
                    )
                  })
                )}
              </div>

              {/* Inline create branch form */}
              {showNewBranchForm && (
                <form className="repo-shelf-inline-form" onSubmit={(e) => void handleCreateBranch(e)}>
                  <label>
                    <span>{tr('新分支名称', 'New branch name')}</span>
                    <input
                      type="text"
                      value={newBranchName}
                      onChange={(e) => setNewBranchName(e.target.value)}
                      placeholder="feature/my-branch"
                      autoFocus
                    />
                  </label>
                  <div className="repo-shelf-inline-btns">
                    <button
                      type="button"
                      className="repo-shelf-btn-secondary"
                      onClick={() => {
                        setShowNewBranchForm(false)
                        setNewBranchName('')
                      }}
                    >
                      {tr('取消', 'Cancel')}
                    </button>
                    <button
                      type="submit"
                      className="repo-shelf-btn-primary"
                      disabled={!newBranchName.trim() || working || props.busy}
                    >
                      {tr('创建', 'Create')}
                    </button>
                  </div>
                </form>
              )}

              {/* Worktrees list (shown when multiple worktrees exist) */}
              {activeWorktrees.length > 1 && (
                <>
                  <div className="repo-shelf-section-label">{tr('工作树', 'Worktrees')}</div>
                  <div className="repo-shelf-list">
                    {activeWorktrees.map((wt) => {
                      const isCurrentWt = samePath(wt.path, shelf?.repo?.root)
                      return (
                        <div key={wt.path} className={isCurrentWt ? 'repo-shelf-row is-active' : 'repo-shelf-row'}>
                          <button
                            type="button"
                            className="repo-shelf-item"
                            title={wt.path}
                            disabled={working || props.busy}
                            onClick={() => {
                              if (!isCurrentWt) void handleSelectWorktree(wt.path)
                            }}
                          >
                            {isCurrentWt ? (
                              <Check size={13} className="repo-shelf-check" />
                            ) : (
                              <GitFork size={13} />
                            )}
                            <span className="repo-shelf-item-text">
                              <span className="repo-shelf-item-name">{folderBaseName(wt.path)}</span>
                              <span className="repo-shelf-item-sub">{wt.path}</span>
                            </span>
                            {wt.branch && (
                              <span className={isCurrentWt ? 'repo-shelf-pill' : 'repo-shelf-pill is-muted'}>
                                {wt.branch}
                              </span>
                            )}
                          </button>
                        </div>
                      )
                    })}
                  </div>
                </>
              )}

              {/* Inline create worktree form */}
              {showNewWorktreeForm && (
                <form className="repo-shelf-inline-form" onSubmit={(e) => void handleCreateWorktree(e)}>
                  <label>
                    <span>{tr('工作树分支名', 'Worktree branch')}</span>
                    <input
                      type="text"
                      value={wtBranchName}
                      onChange={(e) => {
                        const val = e.target.value
                        setWtBranchName(val)
                        if (!wtDestTouched && shelf?.repo?.root) {
                          setWtDestination(suggestWorktreePath(shelf.repo.root, val))
                        }
                      }}
                      placeholder="feature/wt-task"
                      autoFocus
                    />
                  </label>
                  <label>
                    <span>{tr('工作树目录路径', 'Worktree directory')}</span>
                    <input
                      type="text"
                      value={wtDestination}
                      onChange={(e) => {
                        setWtDestTouched(true)
                        setWtDestination(e.target.value)
                      }}
                      placeholder={tr('输入新工作树路径', 'Enter new worktree path')}
                    />
                  </label>
                  <div className="repo-shelf-inline-btns">
                    <button
                      type="button"
                      className="repo-shelf-btn-secondary"
                      onClick={() => {
                        setShowNewWorktreeForm(false)
                        setWtBranchName('')
                        setWtDestination('')
                        setWtDestTouched(false)
                      }}
                    >
                      {tr('取消', 'Cancel')}
                    </button>
                    <button
                      type="submit"
                      className="repo-shelf-btn-primary"
                      disabled={!wtBranchName.trim() || !wtDestination.trim() || working || props.busy}
                    >
                      {tr('创建工作树', 'Create worktree')}
                    </button>
                  </div>
                </form>
              )}

              <div className="repo-shelf-divider" />

              <div className="repo-shelf-actions">
                <button
                  type="button"
                  className="repo-shelf-item"
                  disabled={working || props.busy}
                  onClick={() => {
                    setError(null)
                    setShowNewWorktreeForm(false)
                    setShowNewBranchForm((v) => !v)
                  }}
                >
                  <Plus size={13} />
                  <span>{tr('新建分支', 'New branch')}</span>
                </button>
                <button
                  type="button"
                  className="repo-shelf-item"
                  disabled={working || props.busy}
                  onClick={() => {
                    setError(null)
                    setShowNewBranchForm(false)
                    setShowNewWorktreeForm((v) => {
                      const next = !v
                      if (next && shelf?.repo?.root && !wtDestination) {
                        setWtDestination(suggestWorktreePath(shelf.repo.root, wtBranchName || 'worktree'))
                      }
                      return next
                    })
                  }}
                >
                  <GitFork size={13} />
                  <span>{tr('新建工作树', 'New worktree')}</span>
                </button>
              </div>
            </div>
          )}
        </div>
      )}
      {isGit && (
        <div className="repo-shelf-slot">
          <button
            type="button"
            className="repo-shelf-btn repo-shelf-git-window"
            data-shelf-btn="git-window"
            title={tr('Git 窗口：提交 / 推送 / 回滚 / 分支', 'Git window: commit / push / revert / branches')}
            onClick={openGitWindow}
          >
            <GitCommitHorizontal size={14} />
            <span className="repo-shelf-btn-label">Git</span>
          </button>
        </div>
      )}
    </div>
  )
}
