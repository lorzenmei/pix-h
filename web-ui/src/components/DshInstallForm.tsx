import { useEffect, useRef, useState } from 'react'
import { Download, Loader2, Search, ShieldCheck } from 'lucide-react'
import { apiPost } from '../api/client'
import { tr } from '../i18n'
import { MissingCapabilities, type MarketRequest } from './PluginInventory'

interface Plan {
  package: string
  version: string
  adapter?: string
  bundle_patch?: string
  host_entry?: string
  client_entry?: string
  missing_capabilities: string[]
  limitations: string[]
}

interface SearchOptions {
  pending: boolean
  onChange: (value: string) => void
  onSubmit: (value: string) => void
}

// Without search this remains a standalone preflight form. No form submission
// or incoming request can install a package: only the plan's confirm button can.
export function DshInstallForm({ request, busy, onInstall, search }: {
  request?: MarketRequest
  busy: boolean
  onInstall: (packageName: string, version: string) => Promise<void>
  search?: SearchOptions
}) {
  const [input, setInput] = useState('')
  const [plan, setPlan] = useState<Plan>()
  const [checking, setChecking] = useState(false)
  const [error, setError] = useState('')
  const generation = useRef(0)
  const form = useRef<HTMLFormElement>(null)

  function change(value: string) {
    generation.current++
    setInput(value)
    setPlan(undefined)
    setChecking(false)
    setError('')
    search?.onChange(value.trim())
  }

  async function preview(reference: string) {
    const current = ++generation.current
    setPlan(undefined)
    setChecking(true)
    setError('')
    try {
      const result = await apiPost<Plan>('/api/plugins/preflight', { reference })
      if (current === generation.current) setPlan(result)
    } catch (e) {
      if (current === generation.current) setError(e instanceof Error ? e.message : String(e))
    } finally {
      if (current === generation.current) setChecking(false)
    }
  }

  useEffect(() => {
    if (request?.package) {
      const reference = request.package + (request.version ? `@${request.version}` : '')
      change(reference)
      form.current?.scrollIntoView({ block: 'center' })
      void preview(reference)
    } else {
      setChecking(false)
      setPlan(undefined)
    }
    return () => { generation.current++ }
  }, [request])

  async function confirm(result: Plan) {
    const current = ++generation.current
    setPlan(undefined)
    setError('')
    try {
      await onInstall(result.package, result.version)
    } catch (e) {
      if (current === generation.current) setError(e instanceof Error ? e.message : String(e))
    }
  }

  const value = input.trim()
  const hint = search
    ? tr('关键词、npm 包名或 dsh plugin add 命令', 'Keyword, npm package or dsh plugin add command')
    : tr('输入 npm 包名或 dsh plugin add 命令', 'npm package or dsh plugin add command')
  const showPreview = !search || (!plan && /^(?:[@a-z0-9][\w@./+-]*|(?:pix|dsh)\s+plugin\s+.+)$/.test(value))
  return <>
    <form ref={form} className="pix-market-controls pix-market-search" onSubmit={e => {
      e.preventDefault()
      if (busy || checking || search?.pending) return
      if (search) {
        setError('')
        search.onSubmit(value)
      } else if (value) void preview(value)
    }}>
      <label className="pix-market-field">
        <Search size={17} aria-hidden="true" />
        <input type="search" aria-label={hint} placeholder={hint} maxLength={1024} autoComplete="off" spellCheck={false}
          value={input} disabled={busy} onChange={e => change(e.target.value)} />
      </label>
      {showPreview && <button type={search ? 'button' : 'submit'} className={search ? 'dsw-btn-secondary' : 'dsw-btn-primary'}
        disabled={busy || checking || !value} onClick={search ? () => void preview(value) : undefined}>
        {checking ? <Loader2 size={14} className="spin" /> : <ShieldCheck size={14} />}{tr('安装预检', 'Preflight')}
      </button>}
      {search && <button type="submit" className="dsw-btn-primary" disabled={busy || checking || search.pending}>
        {search.pending && <Loader2 size={14} className="spin" />}{tr('在线搜索', 'Search online')}
      </button>}
    </form>
    {error && <p className="pix-market-error" role="alert">{error}</p>}
    {plan && <section className="dsw-plugin-stack pix-market-plan" data-install-plan={plan.package}>
      <strong>{plan.package}@{plan.version}</strong>
      {plan.adapter ? <span>{tr('DSH Market · 受限适配', 'DSH Market · Limited adapter')}</span> :
        <small>{tr('声明入口', 'Declared entries')}: {[plan.host_entry, plan.client_entry].filter(Boolean).join(' / ') || plan.bundle_patch || '—'}</small>}
      {plan.limitations.map(line => <small key={line}>{line}</small>)}
      <MissingCapabilities names={plan.missing_capabilities} />
      <small>{tr('插件可运行第三方代码，请仅安装可信来源。', 'Plugins can run third-party code. Install only from trusted sources.')}</small>
      <div className="pix-market-controls">
        <button className="dsw-btn-primary" type="button" disabled={busy || checking} onClick={() => void confirm(plan)}>
          <Download size={14} />{tr('确认安装并启用', 'Install and enable')}
        </button>
        <button className="dsw-btn-secondary" type="button" disabled={busy || checking} onClick={() => setPlan(undefined)}>{tr('取消', 'Cancel')}</button>
      </div>
    </section>}
  </>
}
