import { useEffect, useMemo, useRef, type ComponentType } from 'react'
import { FileText, Puzzle, Store, Zap } from 'lucide-react'
import { tr } from '../i18n'
import { PluginErrorBoundary } from '../kernel/slots'
import './SlashPopup.css'

export interface SlashCatalogItem {
  name: string
  skill_cmd?: string
  icon?: ComponentType<{ size: number }>
  display: string
  sub_display?: string
  insert: string
  description: string
  kind: 'skill' | 'command' | 'prompt' | string
  immediate: boolean
  aliases: string[]
}

export interface SlashContext {
  start: number
  end: number
  token: string
  skillsOnly: boolean
}

export function currentSlashContext(text: string, cursorPos: number): SlashContext | null {
  const pos = Math.max(0, Math.min(cursorPos, text.length))
  const before = text.slice(0, pos)
  const m = /(?:^|\s)(\/([^\s]*))$/.exec(before)
  if (!m) return null
  const slashPart = m[1]
  const rawToken = m[2] || ''
  const start = pos - slashPart.length
  const rest = text.slice(pos)
  const afterMatch = /^[^\s]*/.exec(rest)
  const end = pos + (afterMatch ? afterMatch[0].length : 0)
  const fullToken = text.slice(start + 1, end)
  if (fullToken.toLowerCase().startsWith('skill:')) {
    return { start, end, token: fullToken.slice(6), skillsOnly: true }
  }
  return { start, end, token: rawToken, skillsOnly: false }
}

export function filterSlashItems(catalog: SlashCatalogItem[], ctx: SlashContext | null, limit = 14): SlashCatalogItem[] {
  if (!ctx) return []
  const q = ctx.token.trim().toLowerCase()
  const pool = ctx.skillsOnly ? catalog.filter(item => item.kind === 'skill') : catalog
  if (!q) return pool.slice(0, limit)

  const scored: { score: number; idx: number; item: SlashCatalogItem }[] = []
  pool.forEach((item, idx) => {
    const name = item.name.toLowerCase()
    const aliases = (item.aliases || []).map(a => a.toLowerCase())
    const desc = (item.description || '').toLowerCase()
    let score = 99
    if (name === q || aliases.includes(q)) score = 0
    else if (name.startsWith(q)) score = 1
    else if (aliases.some(a => a.startsWith(q))) score = 2
    else if (name.includes(q) || aliases.some(a => a.includes(q))) score = 3
    else if (desc.includes(q)) score = 4
    if (score < 99) scored.push({ score, idx, item })
  })
  scored.sort((a, b) => a.score - b.score || a.idx - b.idx)
  return scored.slice(0, limit).map(s => s.item)
}

function EntryIcon({ entry }: { entry: SlashCatalogItem }) {
  if (entry.kind === 'dsh-pet' && entry.icon) return (
    <PluginErrorBoundary pluginId="dsh-pet" fallback={<Puzzle size={14} />}><entry.icon size={14} /></PluginErrorBoundary>
  )
  if (entry.kind === 'skill') return <Puzzle size={14} aria-hidden="true" />
  if (entry.kind === 'prompt') return <FileText size={14} aria-hidden="true" />
  if (entry.name === 'market' || entry.name === 'dsh-context') return <Store size={14} aria-hidden="true" />
  return <Zap size={14} aria-hidden="true" />
}

export function SlashPopup({
  items,
  activeIndex,
  onHover,
  onAccept,
}: {
  items: SlashCatalogItem[]
  activeIndex: number
  onHover: (idx: number) => void
  onAccept: (item: SlashCatalogItem, viaEnter: boolean) => void
}) {
  const listRef = useRef<HTMLDivElement | null>(null)
  const clamped = useMemo(() => (items.length ? Math.max(0, Math.min(activeIndex, items.length - 1)) : 0), [items.length, activeIndex])

  useEffect(() => {
    const el = listRef.current?.querySelector<HTMLElement>(`[data-slash-idx="${clamped}"]`)
    el?.scrollIntoView({ block: 'nearest' })
  }, [clamped, items])

  if (!items.length) return null

  return (
    <div ref={listRef} className="slash-popup" role="listbox" aria-label={tr('斜杠命令与技能', 'Slash commands and skills')}>
      {items.map((item, idx) => (
        <button
          key={`${item.kind}-${item.name}`}
          type="button"
          role="option"
          data-slash-idx={idx}
          aria-selected={idx === clamped}
          className="slash-item"
          onMouseEnter={() => onHover(idx)}
          onMouseDown={e => {
            e.preventDefault()
            onAccept(item, false)
          }}
        >
          <span className="slash-item-icon"><EntryIcon entry={item} /></span>
          <span className="slash-item-main">
            <span className="slash-item-cmd">{item.display}</span>
            <span className="slash-item-desc">{item.description}</span>
          </span>
          <span className="slash-item-kind">
            {item.kind === 'dsh-pet' ? tr('桌宠', 'Pet') : item.kind === 'skill' ? tr('技能', 'Skill') : tr('命令', 'Cmd')}
          </span>
        </button>
      ))}
    </div>
  )
}
