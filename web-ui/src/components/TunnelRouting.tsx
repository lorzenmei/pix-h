import {useState, type ReactNode} from 'react'
import {tr} from '../i18n'

const providers = ['cpolar', 'ngrok', 'natapp'] as const
export type Provider = typeof providers[number]
const names = {cpolar: 'cpolar', ngrok: 'ngrok', natapp: 'NATAPP'}
const downloads = {
  cpolar: 'https://www.cpolar.com/download',
  ngrok: 'https://ngrok.com/download',
  natapp: 'https://natapp.cn/#download',
}

type Preferences = {smart: boolean; order: Provider[]; failback: boolean; natappUrl: string}
export type Routing = Preferences & {
  active: string
  lastSwitch: number
  reason: string
  retryAt: number
  providers: Record<Provider, {installed: boolean; configured: boolean; status: string}>
}
type Draft = Preferences & {ngrokToken: string; natappToken: string}
export type SaveRouting = Draft & {scope: 'tunnel-routing'; consent: true}
type Props = {
  routing?: Routing; busy: boolean; port: number; children: ReactNode
  save: (options: SaveRouting) => Promise<boolean>
}

function displayName(id: string) {
  return id === 'natapp' ? names.natapp : id
}

// The bridge sends Chinese diagnostics, sometimes prefixed by the provider or followed by retry counts.
const diagnostics: Record<string, string> = {
  '运行中': 'Running', '已停止': 'Stopped', '正在启动': 'Starting', '正在连接': 'Connecting to',
  '正在复检': 'Rechecking', '恢复观察中': 'Checking stability', '已稳定恢复': 'is stable again',
  '备用': 'Backup', '待命': 'Ready', '未启用': 'Disabled', '未授权': 'Not authorized',
  '验证公网连通性': 'Checking public access', '未检测到客户端': 'Client not found',
  '请检查隧道凭据和配置': 'Check tunnel credentials and settings', '请检查 cpolar 绑定': 'Check cpolar account binding',
  '本地端口已变更，请核对 NATAPP 控制台映射': 'Local port changed. Check NATAPP port mapping.',
  '获取公网地址超时': 'Timed out getting a public URL', '客户端启动失败': 'Client failed to start',
  '客户端无法停止': 'Client failed to stop', '客户端已退出': 'Client exited', '客户端异常退出': 'Client exited unexpectedly',
  '连续三次 HTTPS 验证未通过，请检查线路、域名和端口': 'Three HTTPS checks failed. Check the route, domain and port.',
  '暂无可用线路，': 'No route available. Retrying in ', ' 秒后重试': ' seconds',
  '日志显示隧道服务域名 DNS 解析失败，请检查网络或 DNS 设置': 'DNS lookup failed. Check your network or DNS settings.',
  '远端认证服务不可用或超时': 'Authentication unavailable or timed out',
  '日志显示连接隧道服务超时，请检查网络': 'Connection timed out. Check your network.',
  '请检查隧道凭据是否有效': 'Check your tunnel credentials', '线路调度异常': 'Routing error',
}
export function tunnelDiagnostic(text: string) {
  for (const [zh, en] of Object.entries(diagnostics)) {
    if (text.includes(zh)) text = text.replace(zh, tr(zh, en))
  }
  return text
}

function RoutingStatus({routing}: {routing: Routing}) {
  const {order, active, lastSwitch, reason, retryAt} = routing
  return <div className="dsw-phone-remote">
    <div>{tr('已保存优先级：', 'Saved priority: ')}{order.map(displayName).join(' → ')}
      {active && <> · {tr('当前：', 'Active: ')}{displayName(active)}</>}</div>
    {lastSwitch > 0 && <div>{tr('最近切换：', 'Last switch: ')}{new Date(lastSwitch * 1000).toLocaleString()}</div>}
    {reason && <div>{tr('原因：', 'Reason: ')}{tunnelDiagnostic(reason)}</div>}
    {retryAt * 1000 > Date.now() && <div>{tr('冷却至：', 'Cooling down until: ')}{new Date(retryAt * 1000).toLocaleString()}</div>}
  </div>
}

// Only accept an origin, never a pairing link, credentials, or a path.
function validOrigin(text: string) {
  const origin = text.replace(/\/$/, '')
  return origin.length <= 261 && /^https:\/\/(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/i.test(origin)
}

export function TunnelRouting({routing, busy, port, children, save}: Props) {
  const [draft, setDraft] = useState<Draft>()
  const [saved, setSaved] = useState(false)
  if (!routing) return <>{children}</>

  const {smart, order, failback, natappUrl} = draft ?? routing
  const {ngrokToken = '', natappToken = ''} = draft ?? {}
  const useNatapp = smart && order.includes('natapp')
  const useNgrok = smart && order.includes('ngrok')
  const invalid = smart && !order.length ? tr('请至少选择一个服务商。', 'Select at least one provider.')
    : useNatapp && !validOrigin(natappUrl.trim()) ? tr('请填写固定 HTTPS 域名，不含端口、路径或参数。', 'Enter a fixed HTTPS domain without a port, path or query.') : ''

  function update(change: Partial<Draft>) {
    setDraft({smart, order, failback, natappUrl, ngrokToken, natappToken, ...change})
    setSaved(false)
  }

  function move(index: number, offset: number) {
    const next = [...order]
    const target = index + offset
    next.splice(target, 0, ...next.splice(index, 1))
    update({order: next})
  }

  async function submit() {
    if (!routing || invalid || busy) return
    const ok = await save({scope: 'tunnel-routing', consent: true, smart,
      order: smart ? order : ['cpolar'], failback,
      natappUrl: useNatapp ? natappUrl.trim() : routing.natappUrl,
      ngrokToken: useNgrok ? ngrokToken.trim() : '', natappToken: useNatapp ? natappToken.trim() : ''})
    if (ok) {
      setDraft(undefined)
      setSaved(true)
    }
  }

  return <div className="dsw-phone-step">
    <div className="dsw-phone-row">
      <label className="dsw-phone-check">
        <input type="checkbox" checked={smart} disabled={busy} onChange={e => update({smart: e.target.checked})}/>
        {tr('智能模式', 'Smart mode')}
      </label>
      {!smart && <span>{tr('默认仅使用 cpolar', 'Default: cpolar only')}</span>}
      {smart && <label className="dsw-phone-check">
        <input type="checkbox" checked={failback} disabled={busy || order.length < 2} onChange={e => update({failback: e.target.checked})}/>
        {tr('主隧道恢复后自动回切', 'Switch back when primary recovers')}
      </label>}
    </div>
    {smart && <>
      <p>{tr('可只选一家。第一项为主，其余按顺序备用。勾选并保存即同意通过所选服务商公开手机端；多家探测期间，手机端可能同时暴露在多个公网地址。', 'Select one or more providers. The first is primary; others are backups in order. Saving authorizes public access via all selected providers. During checks, multiple public URLs may expose your phone monitor at once.')}</p>
      {[...order, ...providers.filter(id => !order.includes(id))].map(id => {
        const index = order.indexOf(id)
        const state = routing.providers[id]
        const name = names[id]
        return <div key={id} className="dsw-provider-row">
          <label className="dsw-phone-check">
            <input type="checkbox" checked={index >= 0} disabled={busy} onChange={e => update({
              order: e.target.checked ? [...order, id] : order.filter(item => item !== id),
            })}/>
            {name}
          </label>
          {index >= 0 && <div className="dsw-phone-row">
            {index === 0 ? tr('主', 'Primary') : `${tr('备用', 'Backup')} ${index}`}
            {[-1, 1].map(offset => <button key={offset} type="button" className="dsw-btn-secondary"
              disabled={busy || !order[index + offset]} onClick={() => move(index, offset)}
              aria-label={`${offset < 0 ? tr('上移', 'Move up') : tr('下移', 'Move down')} ${name}`}>
              {offset < 0 ? '↑' : '↓'}
            </button>)}
          </div>}
          <span className="dsw-phone-remote">
            {state.installed ? tr('已安装', 'Installed') : tr('未检测到', 'Not detected')} · {state.configured ? tr('已配置', 'Configured') : tr('未配置', 'Not configured')}
            {state.status && ` · ${tunnelDiagnostic(state.status)}`}
          </span>
          <a href={downloads[id]} target="_blank" rel="noopener noreferrer">{tr('官网下载', 'Download')} {name}</a>
        </div>
      })}
      {(useNgrok || useNatapp) && <p className="dsw-muted">{tr('将官方客户端安装到系统 PATH 或放入 ~/.pi/pix 目录。变更 PATH 后请重启 Pix-H。', 'Install the official client on PATH or in ~/.pi/pix. Restart Pix-H after changing PATH.')}</p>}
      {(useNgrok || useNatapp) && <p>{tr('令牌保存在本机，留空沿用已保存的令牌。', 'Tokens are stored on this computer. Leave blank to reuse saved tokens.')}</p>}
      {useNgrok && <>
        <label className="dsw-phone-row">ngrok authtoken
          <input className="dsw-input dsw-phone-token" type="password" autoComplete="new-password" disabled={busy}
            value={ngrokToken} onChange={e => update({ngrokToken: e.target.value})}/>
        </label>
        <p className="dsw-muted">{tr('ngrok 免费版有流量和请求额度限制，首次在浏览器访问时可能需要确认继续。', 'ngrok free plans limit traffic and requests. First-time visitors may need to confirm in the browser.')}</p>
      </>}
      {useNatapp && <>
        <label className="dsw-phone-row">NATAPP authtoken
          <input className="dsw-input dsw-phone-token" type="password" autoComplete="new-password" disabled={busy}
            value={natappToken} onChange={e => update({natappToken: e.target.value})}/>
        </label>
        <label className="dsw-phone-row">{tr('NATAPP 固定 HTTPS 域名（必填）', 'NATAPP fixed HTTPS origin (required)')}
          <input className="dsw-input dsw-phone-token" type="url" placeholder="https://phone.example.com" required disabled={busy}
            value={natappUrl} onChange={e => update({natappUrl: e.target.value})}/>
        </label>
        <p className="dsw-muted">{tr('请在 NATAPP 控制台将隧道指向以下本机端口，端口变更后须重新核对并保存隧道设置：', 'Map the following local port in NATAPP. Recheck and save tunnel settings after port changes: ')}{port}</p>
      </>}
    </>}
    {(!smart || order.includes('cpolar')) && children}
    {invalid && <p role="alert">{invalid}</p>}
    {(smart || routing.smart || draft || saved) && <div className="dsw-phone-row">
      <button type="button" className="dsw-btn-secondary" disabled={busy || !!invalid || (!draft && !useNatapp)} onClick={() => void submit()}>
        {tr('保存隧道设置', 'Save tunnel settings')}
      </button>
      {saved ? <span role="status">{tr('隧道设置已保存', 'Tunnel settings saved')}</span>
        : <span>{tr('运行中保存会重连；下方「应用」不保存隧道设置。', 'Saving reconnects a running tunnel. Apply below does not save these settings.')}</span>}
    </div>}
    <RoutingStatus routing={routing}/>
  </div>
}
