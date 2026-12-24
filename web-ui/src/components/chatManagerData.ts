export type ManagerRequest = {
  mode: 'manage' | 'clean' | 'clear' | 'purgeProject' | 'archive' | 'trash' | 'favorites'
  project?: string
}

export type Action = 'trash' | 'restore' | 'purge' | 'archive' | 'unarchive' | 'purgeProject'
export interface Row {
  file: string
  revision: string
  project: string
  title: string
  updated_at: number
  size: number
  turns: number
  archived: boolean
  pinned: boolean
  favorite: boolean
  protected: 'running' | 'linked' | ''
  missing: boolean
  trashed_at: number
}
export type Catalog = { sessions: Row[]; projects: { path: string; name: string }[] }
export type Filters = {
  project?: string
  query: string
  status: 'active' | 'archived' | 'all'
  kind: 'all' | 'blank' | 'single' | 'missing' | 'large' | 'pinned'
  days: number
  sort: 'new' | 'old' | 'size' | 'turns'
  protectMarked: boolean
  keepRecent: boolean
}

export function defaults({ mode, project }: ManagerRequest): Filters {
  return {
    project, query: '', kind: 'all', days: mode === 'clean' ? 30 : 0,
    status: mode === 'favorites' || mode === 'trash' ? 'all' : 'active',
    sort: mode === 'clean' ? 'old' : 'new', protectMarked: true, keepRecent: mode === 'clean',
  }
}

export function bytes(rows: Row[]) {
  return rows.reduce((sum, r) => sum + r.size, 0)
}

export function storageStats(rows: Row[]) {
  const groups = {
    active: { count: 0, size: 0 }, archived: { count: 0, size: 0 }, trash: { count: 0, size: 0 },
  }
  for (const r of rows) {
    const group = r.trashed_at ? groups.trash : r.archived ? groups.archived : groups.active
    group.count++
    group.size += r.size
  }
  return groups
}

export function formatSize(size: number) {
  const unit = size < 1024 ? 0 : Math.min(4, Math.floor(Math.log2(size) / 10))
  return `${(size / 1024 ** unit).toFixed(unit ? 1 : 0)} ${['B', 'KB', 'MB', 'GB', 'TB'][unit]}`
}

function newestTen(rows: Row[]) {
  const counts = new Map<string, number>()
  const keep = new Set<string>()
  for (const r of [...rows].sort((a, b) => b.updated_at - a.updated_at)) {
    const count = counts.get(r.project) ?? 0
    if (count < 10) keep.add(r.file)
    counts.set(r.project, count + 1)
  }
  return keep
}

export function preview(catalog: Catalog, request: ManagerRequest, f: Filters, now: number) {
  const { mode } = request
  const purge = mode === 'purgeProject'
  const fixed = purge || mode === 'archive' || mode === 'clear'
  const project = fixed ? request.project : f.project
  const names = new Map(catalog.projects.map(p => [p.path, p.name]))
  for (const r of catalog.sessions) {
    if (!names.has(r.project)) names.set(r.project, r.project)
  }
  const scoped = catalog.sessions.filter(r =>
    (project === undefined ? !fixed : project === r.project) &&
    (mode === 'trash') === (r.trashed_at > 0) && (mode !== 'favorites' || r.favorite))
  const archived = scoped.filter(r => r.archived).length
  // Compute retention before applying search/age/size filters, never across projects.
  const keep = mode === 'clean' && f.keepRecent ? newestTen(scoped) : new Set<string>()
  const q = f.query.trim().toLowerCase()
  const stamp = (r: Row) => mode === 'trash' ? r.trashed_at : r.updated_at
  const rows = scoped.filter(r => {
    if (fixed) return !r.archived || (mode !== 'archive' && f.status === 'all')
    if (f.status !== 'all' && r.archived !== (f.status === 'archived')) return false
    if (f.days && (!stamp(r) || stamp(r) >= now - f.days * 86400)) return false
    if (q && !`${r.title} ${r.project} ${names.get(r.project)}`.toLowerCase().includes(q)) return false
    switch (f.kind) {
      case 'blank': return r.turns === 0
      case 'single': return r.turns === 1
      case 'missing': return r.missing
      case 'large': return r.size >= 1024 ** 2
      case 'pinned': return r.pinned
      default: return true
    }
  }).sort((a, b) => {
    if (f.sort === 'size') return b.size - a.size
    if (f.sort === 'turns') return b.turns - a.turns
    return f.sort === 'old' ? stamp(a) - stamp(b) : stamp(b) - stamp(a)
  })
  const locks = new Map<string, string>()
  for (const r of rows) {
    if (r.protected) locks.set(r.file, r.protected)
    else if (keep.has(r.file)) locks.set(r.file, 'recent')
    // Trash and favorites support safe actions (restore/export) even for marked chats.
    else if (mode !== 'trash' && mode !== 'favorites' && f.protectMarked && (r.pinned || r.favorite)) {
      locks.set(r.file, 'marked')
    }
  }
  const eligible = rows.filter(r => !locks.has(r.file))
  const canPurge = purge && !!project && catalog.projects.some(p => p.path === project)
    && !locks.size && project !== '__projectless__'
  return { names, scoped, archived, rows, locks, eligible, canPurge }
}

export function plan(action: Action, request: ManagerRequest, f: Filters, view: ReturnType<typeof preview>, checked: Set<string>) {
  const purge = action === 'purgeProject'
  if (purge !== (request.mode === 'purgeProject') || (purge && !view.canPurge)) return null
  if ((action === 'restore' || action === 'purge') !== (request.mode === 'trash')) return null
  const rows = purge ? view.rows : view.eligible.filter(r => checked.has(r.file)
    && (action !== 'archive' || !r.archived) && (action !== 'unarchive' || r.archived))
  const protectMarked = action !== 'restore' && f.protectMarked
  if (!purge && !rows.length) return null
  if (protectMarked && rows.some(r => r.favorite || r.pinned)) return null
  return {
    rows,
    body: {
      action, items: rows.map(({ file, revision }) => ({ file, revision })), protectMarked,
      ...(purge ? { project: request.project, includeArchived: f.status === 'all' } : {}),
    },
  }
}

export function toggleRange(rows: Row[], locks: Map<string, string>, checked: Set<string>, index: number, anchor: number) {
  const next = new Set(checked)
  const add = !checked.has(rows[index].file)
  const from = anchor < 0 ? index : anchor
  for (let i = Math.min(index, from); i <= Math.max(index, from); i++) {
    const file = rows[i].file
    if (!locks.has(file)) add ? next.add(file) : next.delete(file)
  }
  return next
}
