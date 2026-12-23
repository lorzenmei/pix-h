import { useEffect, useState } from 'react'
import { apiGet, apiPost } from '../api/client'
import { tr } from '../i18n'

interface Row {
  id: string
  title: string
  installed: boolean
  description: string
  source_type: 'pix-native' | 'pix-lan'
  package_digest: string | null
  author_tag: string
}
interface Catalog { items: Row[]; sharing: boolean; lanPort: number }
const base = '/api/native-market'
const bridges = new Set(['pix-phone-monitor', 'pix-feishu-bridge'])
const sshPluginId = 'pix-remote-ssh'
const blueprintPluginId = 'pix-blueprint'

export function NativeMarket({ onConfigureNative, onNativeChanged }: {
  onConfigureNative?: (id: string) => void; onNativeChanged?: (id: string, enabled: boolean) => void
}) {
  const [catalog, setCatalog] = useState<Catalog | null>(null)
  const [peers, setPeers] = useState('')
  const [id, setId] = useState('')
  const [skill, setSkill] = useState('')
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const load = async () => setCatalog(await apiGet<Catalog>(base))
  const failure = (e: unknown) => setError(e instanceof Error ? e.message : String(e))
  useEffect(() => { void load().catch(failure) }, [])

  async function action(data: Record<string, unknown>) {
    setBusy(true)
    setError('')
    setStatus('')
    try {
      const res = await apiPost<{ message?: string }>(base + '/action', data)
      setStatus(res.message || tr('已保存', 'Saved'))
      if (typeof data.id === 'string' && data.op === 'install') {
        onNativeChanged?.(data.id, true)
      }
      await load()
    } catch (e) { failure(e) }
    finally { setBusy(false) }
  }

  return <section className="dsw-plugin-stack" aria-busy={busy}>
    <h2>{tr('Pix 原生与局域网插件', 'Pix native and LAN plugins')}</h2>
    <details className="dsw-surface-card pix-market-lan">
      <summary>{tr('局域网共享', 'LAN sharing')}
        <span className="dsw-muted"> · {catalog?.sharing ? tr('已开启', 'On') : tr('未开启', 'Off')}</span>
      </summary>
      <div className="pix-market-controls">
        <button type="button" className="dsw-btn-secondary" disabled={!catalog || busy} onClick={() => void action({ op: 'lan', enabled: !catalog?.sharing })}>
          {catalog?.sharing ? `${tr('关闭共享', 'Disable sharing')}${catalog.lanPort ? ` · ${catalog.lanPort}` : ''}` : tr('启用局域网共享', 'Enable LAN sharing')}
        </button>
        <input className="dsw-input" aria-label={tr('伙伴局域网 IP', 'Peer LAN IPs')} placeholder={tr('伙伴局域网 IP（可选，逗号分隔）', 'Peer LAN IPs (optional, comma separated)')} value={peers} onChange={e => setPeers(e.target.value)} />
        <button type="button" className="dsw-btn-secondary" disabled={!catalog || busy} onClick={() => void action({ op: 'sync', peers: peers.split(',').map(p => p.trim()).filter(Boolean) })}>{tr('同步目录', 'Sync catalog')}</button>
      </div>
      <details>
        <summary>{tr('发布我的 Skill 至局域网', 'Publish a skill to the LAN')}</summary>
        <div className="dsw-plugin-stack pix-market-draft">
          <input className="dsw-input" aria-label={tr('唯一插件 ID', 'Unique plugin ID')} placeholder={tr('唯一插件 ID', 'Unique plugin ID')} value={id} onChange={e => setId(e.target.value)} />
          <textarea className="dsw-textarea" aria-label="SKILL.md" placeholder={tr('仅分享可公开的 SKILL.md，不含凭据', 'Publishable SKILL.md only; do not include credentials')} value={skill} onChange={e => setSkill(e.target.value)} />
          <button type="button" className="dsw-btn-primary pix-market-start" disabled={!catalog?.sharing || !skill.trim() || !id.trim() || busy} onClick={() => void action({ op: 'publish', id: id.trim(), skill })}>{tr('发布并共享', 'Publish and share')}</button>
        </div>
      </details>
    </details>
    {status && <p className="dsw-muted" role="status">{status}</p>}
    {error && <p className="pix-market-error" role="alert">{error}</p>}
    <div className="market-grid">{catalog?.items.map(row => <article key={row.id} className="dsw-surface-card dsw-plugin-stack pix-market-card">
      <div className="pix-market-card-heading"><strong>{row.title}</strong><span className="dsw-tag pix-market-tag-muted">{row.source_type === 'pix-native' ? tr('Pix 原生', 'Pix native') : tr('局域网', 'LAN')}</span></div>
      {row.source_type === 'pix-lan' && <small className="pix-market-subline">{row.author_tag}</small>}
      <p className="pix-market-desc" title={row.description}>{row.description}</p>
      <div className="pix-market-controls">
        {row.installed ? <span className="dsw-tag">{tr('已安装', 'Installed')}</span> :
          <button type="button" className="dsw-btn-secondary" disabled={busy} onClick={() => void action({ op: 'install', id: row.id, digest: row.package_digest })}>
            {tr('订阅', 'Subscribe')}
          </button>}
        {row.installed && bridges.has(row.id) && onConfigureNative && <button type="button" className="dsw-btn-primary" onClick={() => onConfigureNative(row.id)}>{tr('配置远程桥', 'Configure bridge')}</button>}
        {row.installed && row.id === blueprintPluginId && onConfigureNative && <button type="button" className="dsw-btn-primary" onClick={() => onConfigureNative(row.id)}>{tr('打开蓝图', 'Open Blueprint')}</button>}
        {row.installed && row.id === sshPluginId && onConfigureNative && <button type="button" className="dsw-btn-primary" onClick={() => onConfigureNative(row.id)}>{tr('打开远程工作站', 'Open SSH Workstation')}</button>}
      </div>
    </article>)}</div>
  </section>
}
