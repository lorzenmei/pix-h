import type { ProjectInfo, SessionMeta } from '../api/client'

const MONTHS_EN = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

function toMillis(raw: number): number {
  if (!Number.isFinite(raw) || raw <= 0) return 0
  return raw < 1e11 ? raw * 1000 : raw
}

/** Exact match to original Pix _fmt_rel_time: now/刚刚, 5m, 3h, 2d, MM-DD / Nov 23, YYYY-MM. */
export function formatRelativeTime(raw: number, lang: string, nowMs = Date.now()): string {
  const ms = toMillis(raw)
  if (!ms) return ''
  const diffSec = Math.max(0, (nowMs - ms) / 1000)
  if (diffSec < 60) return lang === 'en' ? 'now' : '刚刚'
  if (diffSec < 3600) return Math.floor(diffSec / 60) + 'm'
  if (diffSec < 86400) return Math.floor(diffSec / 3600) + 'h'
  if (diffSec < 7 * 86400) return Math.floor(diffSec / 86400) + 'd'
  const d = new Date(ms)
  const now = new Date(nowMs)
  const mm = String(d.getMonth() + 1).padStart(2, '0')
  const dd = String(d.getDate()).padStart(2, '0')
  if (d.getFullYear() === now.getFullYear()) {
    return lang === 'en' ? MONTHS_EN[d.getMonth()] + ' ' + dd : mm + '-' + dd
  }
  return d.getFullYear() + '-' + mm
}

/** Codex-style compact token label: 435120 -> "435k", 944000 -> "944k". */
export function formatContextTokens(n: number): string {
  const v = Math.max(0, Math.round(Number(n) || 0))
  return v >= 1000 ? Math.round(v / 1000) + 'k' : String(v)
}

/** Match original Pix _resolve_model_ctx_window fallback order. */
export function resolveContextWindow(reported: number, modelWindow?: number, modelId?: string): number {
  if (reported > 0) return Math.round(reported)
  if (modelWindow && modelWindow > 0) return Math.round(modelWindow)
  const mid = (modelId || '').trim().toLowerCase()
  if (mid.includes('gemini') || mid.includes('argon')) return 1_000_000
  if (mid.includes('gpt-5')) return 272_000
  return 200_000
}

export function formatFullTimestamp(raw: number): string {
  const ms = toMillis(raw)
  if (!ms) return ''
  const d = new Date(ms)
  const pad = (n: number) => String(n).padStart(2, '0')
  return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate())
    + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes())
}

export interface TimeSessionEntry {
  projectPath: string
  projectName: string
  session: SessionMeta
}

export interface TimeSessionGroup {
  key: string
  title: string
  items: TimeSessionEntry[]
}

function localIsoDay(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

function normSessionFile(file: string): string {
  return file.replace(/\\/g, '/').toLowerCase()
}

/** Group all sessions by recent time buckets (Pinned -> Ongoing -> Today -> Yesterday -> YYYY-MM-DD), matching Pix. */
export function groupSessionsByTime(
  projects: readonly ProjectInfo[],
  runningFiles: readonly string[],
  query = '',
  lang = 'zh',
  nowMs = Date.now(),
): TimeSessionGroup[] {
  const q = query.trim().toLowerCase()
  const runningSet = new Set(runningFiles.map(normSessionFile))
  const seen = new Set<string>()
  const entries: TimeSessionEntry[] = []

  for (const proj of projects) {
    for (const session of proj.sessions) {
      const norm = normSessionFile(session.file)
      if (!norm || seen.has(norm)) continue
      seen.add(norm)
      if (q && !session.title.toLowerCase().includes(q) && !proj.name.toLowerCase().includes(q)) {
        continue
      }
      entries.push({ projectPath: proj.path, projectName: proj.name, session })
    }
  }

  entries.sort((a, b) => {
    const aPinned = Boolean(a.session.pinned)
    const bPinned = Boolean(b.session.pinned)
    if (aPinned !== bPinned) return aPinned ? -1 : 1
    if (aPinned && bPinned) {
      const poDiff = (a.session.pin_order ?? 0) - (b.session.pin_order ?? 0)
      if (poDiff !== 0) return poDiff
    }
    const aRun = runningSet.has(normSessionFile(a.session.file))
    const bRun = runningSet.has(normSessionFile(b.session.file))
    if (aRun !== bRun) return aRun ? -1 : 1
    const timeDiff = toMillis(b.session.updated_at) - toMillis(a.session.updated_at)
    if (timeDiff !== 0) return timeDiff
    return a.session.file.localeCompare(b.session.file)
  })

  const now = new Date(nowMs)
  const todayIso = localIsoDay(now)
  const yesterdayIso = localIsoDay(new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1))

  const groups: TimeSessionGroup[] = []
  const byKey = new Map<string, TimeSessionGroup>()

  for (const entry of entries) {
    const { session } = entry
    let key: string
    let title: string
    if (session.pinned) {
      key = 'pinned'
      title = lang === 'en' ? 'Pinned' : '置顶'
    } else if (runningSet.has(normSessionFile(session.file))) {
      key = 'ongoing'
      title = lang === 'en' ? 'Ongoing' : '进行中'
    } else {
      const ms = toMillis(session.updated_at)
      if (!ms) {
        key = 'earlier'
        title = lang === 'en' ? 'Earlier' : '更早'
      } else {
        key = localIsoDay(new Date(ms))
        title = key === todayIso
          ? (lang === 'en' ? 'Today' : '今天')
          : key === yesterdayIso
            ? (lang === 'en' ? 'Yesterday' : '昨天')
            : key
      }
    }
    let grp = byKey.get(key)
    if (!grp) {
      grp = { key, title, items: [] }
      byKey.set(key, grp)
      groups.push(grp)
    }
    grp.items.push(entry)
  }

  return groups
}
