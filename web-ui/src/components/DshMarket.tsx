import { useEffect, useRef, useState, type ReactNode } from 'react'
import { CalendarDays, ChevronRight, Layers, Library, ListChecks, Loader2, Network, PanelLeft, ShieldCheck, Sparkles, Workflow, type LucideIcon } from 'lucide-react'
import { apiGet, apiPost } from '../api/client'
import { tr, useLanguage } from '../i18n'
import type { PluginManifest } from '../kernel/pluginLoader'
import { DeepSeekBadge, DeepSeekIcon } from './DeepSeekIcon'
import { DshInstallForm } from './DshInstallForm'
import { PixDialog } from './PixDialog'
import { MarketAdapterButton, MissingCapabilities, type MarketRequest, type UpstreamItem } from './PluginInventory'

export const DSH_MARKET_ACTION = '/api/dsh-market/action'

interface MarketRow {
  id: string
  npm_name: string
  title: string
  description: string
  title_i18n: Record<string, string>
  description_i18n: Record<string, string>
  version: string
  versions: string[]
  origin: string
  recommended: boolean
  adapter: string | null
  compatibility: 'limited_adapter' | 'pix_adapter' | 'pix_feature' | 'partial' | 'needs_adaptation'
  mapping: string
  mapped: { capability: string; pix: string }[]
  unsupported: string[]
  missing_capabilities?: string[]
}

interface Catalog { items: MarketRow[] }
interface Resolution { item: MarketRow; reference: string }
export interface VerifiedSource {
  reference: string
  integrity: string
  file_count: number
  reviewed: boolean
}

interface DshMarketProps {
  plugins: PluginManifest[]
  upstream?: UpstreamItem[]
  onOpenAdapter: (id: string) => void
  onToggleAdapter: (id: string) => Promise<void>
  onDraft: (source: VerifiedSource) => void
  onAdapt?: (source: string, label?: string) => void
  installation?: {
    request?: MarketRequest
    busy: boolean
    onInstall: (name: string, version: string) => Promise<void>
  }
  studio?: ReactNode
  adapting?: boolean
}

function Mapping({ row }: { row: MarketRow }) {
  const copy: Record<string, [string, string]> = {
    token: [tr('Pix React：上下文占用、Token 面板和手动压缩。', 'Pix React: context usage, token panel, and manual compaction.'), tr('不接入 DSH 的重放与计量服务。', 'Does not use DSH replay or metering services.')],
    cards: [tr('Pix React：保存提示词卡片，填入输入框或手动执行。', 'Pix React: save prompt cards and fill the composer or run a prompt yourself.'), tr('不加载 DSH 卡片服务或运行时。', 'Does not load the DSH card service or runtime.')],
    workers: [tr('Pix 的 Worker 看板提供派工和进度跟踪。', 'The Pix Worker board provides delegation and progress tracking.'), tr('不支持 DSH 的 Cordis 调度、团队 DAG 或外部后端。', 'DSH Cordis scheduling, team DAGs, and external backends are not supported.')],
    schedule: [tr('可使用 Pix 的排期查看入口。', 'Pix has a built-in schedule view.'), tr('不注册 DSH 排期命令或后台服务。', 'Does not register DSH scheduling commands or background services.')],
    memory: [tr('可使用 Pix 的工程记忆检索和沉淀。', 'Use Pix project memory to search and save notes.'), tr('不读取或迁移 DSH Memory Vault 的数据。', 'Does not read or migrate DSH Memory Vault data.')],
    todo: ['', tr('尚无内置待办插件映射；可在工作室创建 Pix 草稿。', 'No built-in Todo mapping yet. Describe your needs in the studio to draft a Pix plugin.')],
    context: [tr('Pix 的 Token 面板提供当前会话上下文使用量。', 'The Pix Token panel shows context usage for the current conversation.'), tr('不等同于原版上下文生命周期快照。', 'Not equivalent to the original lifecycle snapshot.')],
    sidebar: ['', tr('没有完整映射：原生底部工作台、文件查看器服务和 Cordis 扩展接口未移植。', 'No full mapping: the native bottom workbench, file-viewer service, and Cordis extension APIs are not ported.')],
    archify: ['', tr('原版 Pix 已审阅 1.1.0 的架构图工作流，但其桌面图形模块不在此 Web 版中；不提供该方案的安装。', 'Original Pix reviewed the 1.1.0 architecture workflow, but its desktop graph module is not in this Web build, so that mapping cannot be installed here.')],
  }
  const [mapped, unsupported] = copy[row.mapping] || ['', '']
  return <dl className="pix-market-mapping">
    <div><dt>{tr('Pix 映射','Pix mapping')}</dt><dd>{mapped || tr('无已审阅的 Web 映射','No reviewed Web mapping')}</dd></div>
    {!mapped && row.mapped?.length > 0 && <div><dt>{tr('原版 Pix','Original Pix')}</dt><dd>{row.mapped.map(m => `${m.capability} → ${m.pix}`).join(' · ')}</dd></div>}
    <div><dt>{tr('不支持','Not supported')}</dt><dd>{unsupported || row.unsupported?.join(' · ') || tr('不加载上游插件运行时。','The upstream plugin runtime is not loaded.')}</dd></div>
  </dl>
}

function originLabel(origin: string) {
  switch (origin) {
    case 'npm-exact': return tr('官方 npm 元数据','Official npm metadata')
    case 'community-index': return tr('DSH 社区目录 · 未核验','DSH community catalog · unverified')
    case 'profile': return tr('本地 DSH 配置声明','Local DSH profile declaration')
    case 'local': return tr('本地目录声明','Local catalog declaration')
    default: return tr('Pix 整理的 DSH 条目','Pix-curated DSH entry')
  }
}

function compatibilityLabel(value: MarketRow['compatibility']) {
  switch (value) {
    case 'limited_adapter': return tr('受限适配', 'Limited adapter')
    case 'pix_adapter': return tr('Pix 原生适配器','Pix native adapter')
    case 'pix_feature': return tr('Pix 内置功能','Built into Pix')
    case 'partial': return tr('部分替代','Partial replacement')
    default: return tr('待适配','Needs adaptation')
  }
}

const CJK_RE = /[\u3400-\u9fff]/

export function getBilingualDescription(
  description?: string,
  i18n?: Record<string, string>,
): { en: string; zh: string } {
  const raw = (description || '').trim()
  let en = (i18n?.en || i18n?.['en-US'] || '').trim()
  let zh = (i18n?.zh || i18n?.['zh-CN'] || '').trim()
  if (raw) {
    if (CJK_RE.test(raw)) {
      if (!zh) zh = raw
    } else if (!en) {
      en = raw
    }
  }
  if (en && zh && en === zh) zh = ''
  return { en, zh }
}

const COMMUNITY_MARKET = '@dsh-market/plugin'
const OFFICIAL_MARKET = '@deepseek-ai/dsh-experimental-plugin-market-bundle'
const icons: Record<string, LucideIcon> = {
  cards: Layers, workers: Workflow, schedule: CalendarDays, memory: Library,
  todo: ListChecks, sidebar: PanelLeft, archify: Network,
}
const featuredOrder = [COMMUNITY_MARKET, 'token', 'cards', 'archify', 'sidebar', 'todo']

// /plugins/dsh/search returns raw index records as well as curated market rows.
// Only use local policy for Pix compatibility; never infer it from a title.
type OnlineRow = Pick<MarketRow, 'id' | 'npm_name' | 'title' | 'description' | 'title_i18n' | 'description_i18n' | 'version' | 'missing_capabilities'> & {
  origin?: string
  dsh_origin?: string
  versions?: (string | { version: string })[]
}
interface Results { items: OnlineRow[]; warnings?: string[] }

function mergeRows(local: MarketRow[], online: OnlineRow[], catalog: MarketRow[]) {
  const rows = new Map<string, MarketRow>()
  for (const item of online) {
    const name = item.npm_name
    if (!name || rows.has(name)) continue
    const known = catalog.find(r => r.npm_name === name)
    const version = item.version || known?.version || ''
    const versions = (item.versions || []).map(v => typeof v === 'string' ? v : v.version)
    const limited = known?.compatibility === 'limited_adapter'
    rows.set(name, {
      id: known?.id || item.id, npm_name: name, version,
      versions: [...new Set([version, ...versions, ...(known?.versions || [])].filter(Boolean))],
      title: known?.title || item.title || name, title_i18n: known?.title_i18n || item.title_i18n || {},
      description: item.description || known?.description || '',
      description_i18n: { ...known?.description_i18n, ...item.description_i18n },
      origin: item.origin || item.dsh_origin || 'community-index', recommended: false,
      adapter: known?.adapter || null, mapping: known?.mapping || '',
      compatibility: limited && known.version !== version ? 'needs_adaptation' : known?.compatibility || 'needs_adaptation',
      mapped: known?.mapped || [], unsupported: known?.unsupported || [],
      missing_capabilities: item.missing_capabilities || known?.missing_capabilities,
    })
  }
  for (const row of local) {
    if (row.mapping === 'market') continue // This page is the Pix catalog, not another installable market.
    const key = row.npm_name || `local:${row.id}`
    if (!rows.has(key)) rows.set(key, row)
  }
  return [...rows.values()]
}

function titleOf(row: MarketRow) {
  if (row.npm_name === COMMUNITY_MARKET) return tr('DSH Market 社区版', 'DSH Market · Community')
  if (row.npm_name === OFFICIAL_MARKET) return tr('DSH Market 官方实验版', 'DSH Market · Experimental')
  return tr(row.title_i18n?.zh || row.title_i18n?.['zh-CN'] || row.title,
    row.title_i18n?.en || row.title_i18n?.['en-US'] || row.title)
}

function descriptionOf(row: MarketRow) {
  const { zh, en } = getBilingualDescription(row.description, row.description_i18n)
  return tr(zh || en, en || zh)
}

function Details({ initial, plugins, onClose, onOpenAdapter, onToggleAdapter, onAdapt, onDraft, adapting, onPreview }: DshMarketProps & {
  initial: MarketRow
  onClose: () => void
  onPreview?: (request: MarketRequest) => void
}) {
  const [row, setRow] = useState(initial)
  const [version, setVersion] = useState(initial.version)
  const [verified, setVerified] = useState<VerifiedSource>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const adapter = plugins.find(p => p.builtin && p.id === row.adapter)
  const title = titleOf(row)
  const desc = getBilingualDescription(row.description, row.description_i18n)
  const name = row.npm_name
  const reference = name + (version ? `@${version}` : '')
  const source = name ? reference : `仿照 DeepSeek Harness 的 ${title} (${row.id}) 插件：${descriptionOf(row)}，在 Pix Web UI 中以原生 React/TSX 插件实现其核心能力。`

  async function run(action: () => Promise<void>) {
    setBusy(true)
    setError('')
    try { await action() }
    catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }

  async function inspect() {
    if (!version) {
      const result = await apiPost<Resolution>(DSH_MARKET_ACTION, { op: 'resolve', reference })
      setRow(result.item)
      setVersion(result.item.version)
    } else {
      const result = await apiPost<Resolution & VerifiedSource>(DSH_MARKET_ACTION, { op: 'verify', reference })
      setVerified(result)
    }
  }

  return <PixDialog title={title} onClose={onClose}>
    <div className="dsw-plugin-stack pix-market-detail">
      <div className="pix-market-meta">
        <DeepSeekBadge />
        <span className="dsw-muted">{originLabel(row.origin)} · {compatibilityLabel(row.compatibility)}</span>
      </div>
      <code>{name || row.id}</code>
      {desc.zh && <p>{desc.zh}</p>}
      {desc.en && <p className="dsw-muted" lang="en">{desc.en}</p>}
      <MissingCapabilities names={row.missing_capabilities} />
      {row.compatibility !== 'limited_adapter' && <Mapping row={row} />}
      {adapter && <div className="pix-market-controls">
        {adapter.enabled && <button type="button" className="dsw-btn-secondary" onClick={() => { onClose(); onOpenAdapter(adapter.id) }}>{tr('打开 Pix 面板', 'Open Pix panel')}</button>}
        <button type="button" className="dsw-btn-secondary" disabled={busy} onClick={() => void run(() => onToggleAdapter(adapter.id))}>
          {adapter.enabled ? tr('停用适配器', 'Disable adapter') : tr('启用适配器', 'Enable adapter')}
        </button>
      </div>}
      {name && <div className="pix-market-controls">
        {version && <select className="composer-select" aria-label={tr('上游精确版本', 'Exact upstream version')} value={version} disabled={busy}
          onChange={e => { setVersion(e.target.value); setError(''); setVerified(undefined) }}>
          {row.versions.map(v => <option key={v}>{v}</option>)}
        </select>}
        {!verified && <button type="button" className="dsw-btn-secondary" disabled={busy} onClick={() => void run(inspect)}>
          {busy ? <Loader2 size={14} className="spin" /> : <ShieldCheck size={14} />}
          {version ? tr('核验上游归档', 'Verify upstream archive') : tr('解析 npm 版本', 'Resolve npm version')}
        </button>}
      </div>}
      {verified && <section className="dsw-plugin-stack pix-market-plan" role="status">
        <strong>{tr('归档 SHA-512 已核验', 'Archive SHA-512 verified')} · {verified.reference}</strong>
        <code>{verified.integrity}</code>
        <small>{tr(`读取 ${verified.file_count} 个文本文件，未安装或执行。摘要一致不代表安全或兼容。`, `Read ${verified.file_count} text files without installing or executing. Matching hashes do not guarantee safety or compatibility.`)}</small>
        {verified.reviewed && <small>{tr('与原版 Pix 审阅的版本和摘要一致。', 'Matches the version and digest reviewed by original Pix.')}</small>}
      </section>}
      {error && <p className="pix-market-error" role="alert">{error}</p>}
      <div className="pix-market-controls">
        {onPreview && name && name !== OFFICIAL_MARKET && <button type="button" className="dsw-btn-primary" disabled={busy}
          onClick={() => { onClose(); onPreview({ package: name, version }) }}>
          {tr('安装预检', 'Preflight')}
        </button>}
        {onAdapt && name !== COMMUNITY_MARKET && row.compatibility !== 'pix_feature' && (
          <button type="button" className="dsw-btn-secondary" disabled={busy || adapting}
            onClick={() => { onClose(); if (verified) onDraft(verified); else onAdapt(source, title) }}>
            <Sparkles size={14} />{tr('在 AI 工作室改造', 'Adapt in AI studio')}
          </button>
        )}
      </div>
    </div>
  </PixDialog>
}

export function DshMarket(props: DshMarketProps) {
  useLanguage()
  const { installation, studio, plugins, upstream } = props
  const [query, setQuery] = useState('')
  const [catalog, setCatalog] = useState<MarketRow[]>([])
  const [matches, setMatches] = useState<MarketRow[]>([])
  const [online, setOnline] = useState<Results>()
  const [detail, setDetail] = useState<MarketRow>()
  const [preview, setPreview] = useState<MarketRequest>()
  const [loading, setLoading] = useState(true)
  const [searching, setSearching] = useState(false)
  const [showAll, setShowAll] = useState(false)
  const [error, setError] = useState('')
  const generation = useRef(0)

  useEffect(() => {
    setDetail(undefined)
    setPreview(installation?.request)
  }, [installation?.request])

  useEffect(() => {
    let cancelled = false
    apiGet<Catalog>('/api/dsh-market?q=').then(res => {
      if (!cancelled) setCatalog(res.items)
    }).catch(() => {
      if (!cancelled) setError(tr('无法读取本地目录，请尝试在线搜索。', 'Catalog unavailable. Try searching online.'))
    }).finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true; generation.current++ }
  }, [])

  function changeQuery(value: string) {
    generation.current++
    setQuery(value)
    setOnline(undefined)
    setMatches([])
    setError('')
    setSearching(false)
    setShowAll(false)
  }

  async function search(value: string) {
    changeQuery(value)
    setSearching(true)
    const current = generation.current
    // Consult the full indexed catalog too, not only the initial shortlist.
    if (value && value.length <= 160) {
      void apiGet<Catalog>(`/api/dsh-market?q=${encodeURIComponent(value)}`).then(res => {
        if (generation.current === current) setMatches(res.items)
      }).catch(() => { /* Keep the locally filtered list. */ })
    }
    try {
      const results = await apiPost<Results>('/api/plugins/dsh/search', { query: value })
      if (generation.current === current) setOnline(results)
    } catch (e) {
      if (generation.current === current) setError(`${tr('在线搜索失败', 'Search failed')}: ${e instanceof Error ? e.message : String(e)}`)
    } finally {
      if (generation.current === current) setSearching(false)
    }
  }

  const messages: Record<string, string> = {
    legacy_market: tr('旧包名已失效。社区版与官方版是不同项目，请核对来源。', 'Obsolete name. The community and official packages are separate projects.'),
    invalid_reference: tr('无法解析 npm 包名或版本。', 'Invalid npm reference.'),
    npm_not_found: tr('npm 未找到该包或版本。', 'Package or version not found on npm.'),
    invalid_manifest: tr('该包不符合 DSH 组合包要求。', 'Not a valid DSH bundle manifest.'),
    npm_failed: tr('npm 查询失败，请稍后重试。', 'npm lookup failed. Try again later.'),
    catalog_failed: tr('无法获取社区目录，结果可能不完整。', 'Community catalog unavailable. Results may be incomplete.'),
  }
  const filtering = Boolean(query || online || searching)
  const needle = query.toLowerCase().replace(/^(?:dsh|pix) plugin (?:--profile \S+ )?add /, '')
  const local = !query ? catalog : catalog.filter(row => [row.id, row.npm_name, `${row.npm_name}@${row.version}`,
    titleOf(row), row.title, row.description, ...Object.values(row.title_i18n || {}), ...Object.values(row.description_i18n || {}),
  ].some(text => text?.toLowerCase().includes(needle)))
  const rows = mergeRows([...local, ...matches], online?.items || [], catalog)
  const featured = featuredOrder.map(key => rows.find(row => row.recommended && (row.mapping || row.npm_name) === key))
    .filter((row): row is MarketRow => Boolean(row))
  const visible = filtering || showAll || !featured.length ? rows : featured

  return <section className="dsw-plugin-stack pix-market-discovery">
    {installation && <DshInstallForm request={preview} busy={installation.busy} onInstall={installation.onInstall}
      search={{ onSubmit: search, onChange: changeQuery, pending: searching }} />}
    <div className="pix-market-toolbar">
      <h2>{filtering ? tr('搜索结果', 'Results') : showAll ? tr('本地目录', 'Local catalog') : tr('精选插件', 'Featured')}</h2>
      {!filtering && featured.length > 0 && featured.length < rows.length && (
        <button className="pix-market-link" type="button" onClick={() => setShowAll(!showAll)}>
          {showAll ? tr('只看精选', 'Featured only') : tr('查看全部', 'View all')}
        </button>
      )}
      {studio}
    </div>
    {error && <p className="pix-market-error" role="alert">{error}</p>}
    {online?.warnings?.map(w => <p key={w} className="dsw-muted" role="status">{messages[w] || w}</p>)}
    {!visible.length && !error && !online?.warnings?.length && <p role="status" className="dsw-muted">
      {loading || searching ? tr('正在查找插件…', 'Looking up plugins…') : online ? tr('没有找到匹配的插件。', 'No matching plugins.') : tr('本地目录无匹配项，按回车在线搜索。', 'No local matches. Press Enter to search online.')}
    </p>}
    <div className="market-grid" aria-busy={loading || searching}>
      {visible.map(row => {
        const original = row.npm_name ? upstream?.find(p => p.npm_name === row.npm_name) : undefined
        const adapter = plugins.find(p => p.builtin && p.id === row.adapter)
        const limited = row.npm_name === COMMUNITY_MARKET && row.compatibility === 'limited_adapter'
        const Icon = icons[row.mapping] || DeepSeekIcon
        const status = limited ? compatibilityLabel(row.compatibility) : original ? tr('已安装', 'Installed') :
          adapter ? tr('Pix 内置', 'Built in') : row.version ? `v${row.version}` : ''
        return <article key={row.npm_name || row.id} className="dsw-surface-card dsw-plugin-stack pix-market-card" data-compatibility={row.compatibility}>
          <div className="pix-market-card-heading">
            <strong className="dsh-card-title"><span className="pix-market-icon"><Icon size={18} /></span><span>{titleOf(row)}</span></strong>
            {status && <span className={limited || original ? 'dsw-tag' : 'dsw-tag pix-market-tag-muted'}>{status}</span>}
          </div>
          <p className="pix-market-desc">{limited
            ? tr('在侧栏浏览、搜索和收藏社区插件，由 Pix 统一管理安装。', 'Browse, search and save community plugins in the sidebar. Pix handles installation.')
            : descriptionOf(row)}</p>
          <div className="pix-market-controls">
            {limited ? <MarketAdapterButton installed={original} /> :
              <code title={row.npm_name || row.id}>{row.npm_name || row.id}</code>}
            <button type="button" className="pix-market-link" onClick={() => setDetail(row)}>
              {tr('详情', 'Details')}<ChevronRight size={14} />
            </button>
          </div>
        </article>
      })}
    </div>
    {detail && <Details {...props} initial={detail} onClose={() => setDetail(undefined)} onPreview={installation && setPreview} />}
  </section>
}
