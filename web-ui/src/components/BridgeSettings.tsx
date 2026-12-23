import {useEffect, useRef, useState} from 'react'
import {apiPost} from '../api/client'
import {tr, useLanguage} from '../i18n'
import '../styles/bridges.css'

const PHONE = 'pix-phone-monitor'
const FEISHU = 'pix-feishu-bridge'
const endpoint = '/api/native-market/bridges'
export type BridgePlugin = typeof PHONE | typeof FEISHU
export interface BridgeSettingsProps { plugin: BridgePlugin; onClose?: () => void }
export function isBridgePlugin(value: unknown): value is BridgePlugin {
  return value === PHONE || value === FEISHU
}

type Address = { scope: 'lan' | 'local'; url: string }
type Tunnel = {
  tool?: 'cpolar'
  available: boolean
  exePath?: string
  bound: boolean
  authtoken?: string
  tokenSaved: boolean
  autostart: boolean
  hasLocalPkg?: boolean
  state: 'stopped' | 'starting' | 'running' | 'stopping' | 'error'
  error: string
  detail?: string
  url: string
}
type Feishu = { enabled: boolean; state: 'stopped' | 'connecting' | 'awaiting-chat' | 'connected' | 'disconnected'; appId: string; chatId: string; secretSaved: boolean; notifyTask: boolean; pairingVerification?: 'disabled' | 'not-configured' | 'awaiting-chat' | 'verified' }
interface Snapshot {
  phone: boolean
  phoneDetails: {
    enabled: boolean
    bridgeEnabled: boolean
    configPort: number
    port: number
    addresses: Address[]
    urls: string[]
  }
  tunnel: Tunnel
  feishuDetails: Feishu
  downloadUrl?: string
  opened?: string
}
type Control = (options: {
  start?: boolean
  scope?: 'tunnel' | 'cpolar-bind' | 'apply' | 'cpolar-pkg'
  port?: string
  enabled?: boolean
  autostart?: boolean
  authtoken?: string
  app_id?: string
  app_secret?: string
  chat_id?: string
  notify_task?: boolean
}) => Promise<Snapshot | null>

export function BridgeSettings(props: BridgeSettingsProps) {
  return <BridgePanel key={props.plugin} {...props}/>
}

function BridgePanel({plugin, onClose}: BridgeSettingsProps) {
  useLanguage()
  const [snapshot, setSnapshot] = useState<Snapshot>()
  const [error, setError] = useState('')
  const [loadError, setLoadError] = useState(false)
  const [busy, setBusy] = useState(false)
  const version = useRef(0)
  const action = useRef(false)
  useEffect(() => {
    const controller = new AbortController()
    let pending = false
    const refresh = async () => {
      if (pending || action.current) return
      pending = true
      const v = version.current
      try {
        const response = await fetch(endpoint, {cache: 'no-store', signal: controller.signal})
        if (!response.ok) throw new Error(`HTTP ${response.status}`)
        const state: Snapshot = await response.json()
        if (v === version.current && !controller.signal.aborted) {
          setSnapshot(state)
          setLoadError(false)
        }
      } catch {
        if (v === version.current && !controller.signal.aborted) setLoadError(true)
      } finally { pending = false }
    }
    void refresh()
    const id = window.setInterval(refresh, 1500)
    return () => { window.clearInterval(id); controller.abort() }
  }, [])

  const control: Control = async options => {
    if (action.current) return null
    action.current = true
    version.current++
    setBusy(true)
    setError('')
    try {
      const next = await apiPost<Snapshot>(endpoint, {plugin, ...options})
      setSnapshot(next)
      setLoadError(false)
      return next
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      return null
    } finally {
      action.current = false
      setBusy(false)
    }
  }
  return <section className="dsw-bridge" aria-label={plugin === PHONE ? tr('手机监控端', 'Phone monitor') : tr('飞书远程桥', 'Feishu bridge')}>
    {loadError && <p role="alert">{tr('无法读取连接状态，正在重试', 'Unable to read connection status; retrying')}</p>}
    {error && <p role="alert">{error}</p>}
    {!snapshot && !loadError && <p role="status">{tr('正在读取设置', 'Loading settings')}</p>}
    {snapshot && (plugin === PHONE
      ? <PhoneSettings snapshot={snapshot} control={control} busy={busy} onClose={onClose} onRefresh={() => {
          void fetch(endpoint, {cache: 'no-store'}).then(r => r.ok ? r.json() : null).then(s => { if (s) setSnapshot(s) }).catch(() => {})
        }}/>
      : <>
          <FeishuSettings feishu={snapshot.feishuDetails} control={control} busy={busy}/>
          {onClose && <div><button type="button" className="dsw-btn-secondary" onClick={onClose}>{tr('关闭', 'Close')}</button></div>}
        </>)}
  </section>
}

function PhoneSettings({snapshot, control, busy, onRefresh, onClose}: {
  snapshot: Snapshot; control: Control; busy: boolean; onRefresh: () => void; onClose?: () => void
}) {
  const {phone, phoneDetails: info, tunnel} = snapshot
  const [port, setPort] = useState<string>(() => String(info.configPort || info.port || 8517))
  const [bridgeEnabled, setBridgeEnabled] = useState<boolean>(() => info.bridgeEnabled)
  const [autostart, setAutostart] = useState<boolean>(() => tunnel.autostart)
  const [authtoken, setAuthtoken] = useState<string>(() => tunnel.authtoken || '')
  const [statusMsg, setStatusMsg] = useState('')
  const [remoteMsg, setRemoteMsg] = useState('')
  const lastCopiedTunnel = useRef('')

  useEffect(() => {
    if (tunnel.url && tunnel.url !== lastCopiedTunnel.current) {
      lastCopiedTunnel.current = tunnel.url
      void navigator.clipboard.writeText(tunnel.url).catch(() => {})
    }
  }, [tunnel.url])

  const urls = info.urls?.length ? info.urls : info.addresses.map(a => a.url)
  const urlText = phone
    ? (urls.length ? urls.join('\n') : tr('(未找到局域网 IP，请检查网络)', '(No LAN IP found, check network)'))
    : tr('(服务未启用 — 勾选「启用手机监控端」后点「应用」)', '(Service disabled — check "Enable phone monitor" and click Apply)')

  const tunnelOn = Boolean(phone && tunnel.state === 'running' && tunnel.url)
  const tunnelPending = tunnel.state === 'starting' || tunnel.state === 'stopping'
  const tunnelErrorMap: Record<string, string> = {
    'not-installed': tr('未检测到 cpolar，请先完成第 2 步安装后再点「重检状态」', 'cpolar not detected. Install it in step 2 and click Recheck.'),
    'cpolar-notbound': tr('cpolar 还未绑定账号 — 第 3 步粘贴 authtoken 点「绑定」后再启动', 'cpolar is not bound yet. Paste authtoken in step 3 and click Bind first.'),
    'startup-timeout': tr('公网隧道进程已启动，但未能取得公网地址。', 'Tunnel started but did not obtain a public URL.'),
    'launch-failed': tr('隧道进程启动失败 — 请检查 cpolar 安装路径', 'Failed to launch cpolar — check installation path'),
    'exited': tr('cpolar 隧道进程已退出，请检查网络或账号状态。', 'cpolar tunnel exited. Check network or account status.'),
    'cleanup-failed': tr('未能结束 cpolar，请重试停止或在系统任务管理器结束进程。', 'Could not stop cpolar. Retry Stop or end it in Task Manager.'),
  }

  async function copyText(text: string, okMsg: string) {
    if (!text) return
    try {
      await navigator.clipboard.writeText(text)
      setStatusMsg(okMsg)
    } catch {
      setStatusMsg(text)
    }
  }

  async function openPkg() {
    const res = await control({scope: 'cpolar-pkg'})
    if (res?.downloadUrl) window.open(res.downloadUrl, '_blank', 'noopener,noreferrer')
  }

  async function bindToken() {
    const tok = authtoken.trim()
    if (!tok) {
      setRemoteMsg(tr('请先粘贴 authtoken', 'Paste authtoken first'))
      return
    }
    setRemoteMsg(tr('绑定中', 'Binding'))
    const res = await control({scope: 'cpolar-bind', authtoken: tok})
    if (res) setRemoteMsg(tr('✓ 绑定成功，点「启动公网隧道」', '✓ Bound — click Start public tunnel'))
    else setRemoteMsg('')
  }

  async function toggleTunnel() {
    setRemoteMsg('')
    if (tunnelOn || tunnelPending) {
      await control({scope: 'tunnel', start: false})
    } else {
      await control({scope: 'tunnel', start: true})
    }
  }

  async function applyBottom() {
    setStatusMsg('')
    setRemoteMsg('')
    await control({scope: 'apply', port, enabled: bridgeEnabled, autostart})
  }

  const defaultStatus = !phone
    ? tr('○ 服务未启用', '○ Service disabled')
    : tunnelOn
      ? tr('● 服务运行中 — 公网地址已就绪，手机随时可连', '● Running — public URL ready')
      : tr('● 服务运行中 (端口 {port}) — 局域网地址见第 1 步', '● Running (port {port}) — LAN URLs in step 1').replace('{port}', String(info.port))

  return <div className="dsw-phone-native">
    <div className="dsw-phone-step">
      <div className="dsw-phone-step-title">{tr('第 1 步 · 手机与电脑连同一 WiFi，手机浏览器打开地址即用', 'Step 1 · Same Wi-Fi — open URL in phone browser')}</div>
      <textarea className="dsw-textarea dsw-phone-urls" rows={3} readOnly value={urlText} aria-label={tr('局域网配对地址', 'LAN pairing URLs')}/>
      <div className="dsw-phone-row">
        <button type="button" className="dsw-btn-secondary" disabled={!phone || !urls.length}
          onClick={() => void copyText(urls[0] || '', tr('✓ 已复制局域网地址，手机浏览器打开即用', '✓ LAN URL copied'))}>
          {tr('复制局域网地址', 'Copy LAN URL')}
        </button>
      </div>
    </div>

    <div className="dsw-phone-step">
      <div className="dsw-phone-step-title">{tr('第 2 步 · 出门用流量：安装 cpolar（只在电脑跑，手机免装任何 App）', 'Step 2 · Cellular access: install cpolar (PC only)')}</div>
      <div className="dsw-phone-row dsw-phone-between">
        <span className="dsw-phone-path" role="status">
          {tunnel.available
            ? `${tr('✓ 已安装', '✓ Installed')}: ${tunnel.exePath || 'cpolar'}`
            : tr('○ 未检测到 cpolar — 点「获取安装包」安装后再「重检状态」', '○ cpolar not detected — install then click Recheck')}
        </span>
        <div className="dsw-phone-row">
          <button type="button" className="dsw-btn-secondary" disabled={busy} onClick={() => void openPkg()}>{tr('获取安装包', 'Get installer')}</button>
          <button type="button" className="dsw-btn-secondary" disabled={busy} onClick={onRefresh}>{tr('重检状态', 'Recheck')}</button>
        </div>
      </div>
      <div className="dsw-muted">{tr('双击 msi 一路下一步安装；装完点「重检状态」', 'Run the msi installer, then click Recheck')}</div>
    </div>

    <div className="dsw-phone-step">
      <div className="dsw-phone-step-title">{tr('第 3 步 · 注册 cpolar.com → 官网“验证”页复制 authtoken → 粘贴绑定 → 启动隧道', 'Step 3 · Register cpolar.com → copy authtoken → Bind → Start tunnel')}</div>
      <div className="dsw-phone-row">
        <input className="dsw-input dsw-phone-token" value={authtoken} onChange={e => setAuthtoken(e.target.value)}
          placeholder={tr('粘贴 authtoken', 'Paste authtoken')} autoComplete="off" maxLength={256} disabled={busy}/>
        <button type="button" className="dsw-btn-secondary" disabled={busy} onClick={() => void bindToken()}>{tr('绑定', 'Bind')}</button>
      </div>
      <div className="dsw-phone-row">
        <button type="button" className={tunnelOn || tunnelPending ? 'dsw-btn-secondary' : 'dsw-btn-primary'}
          disabled={busy || (!tunnelOn && !tunnelPending && !info.enabled)} onClick={() => void toggleTunnel()}>
          {tunnelOn || tunnelPending ? tr('停止公网隧道', 'Stop public tunnel') : tr('启动公网隧道', 'Start public tunnel')}
        </button>
        <button type="button" className="dsw-btn-secondary" disabled={!tunnelOn}
          onClick={() => void copyText(tunnel.url, tr('✓ 已复制公网地址，手机流量打开即用', '✓ Public URL copied'))}>
          {tr('复制公网地址', 'Copy public URL')}
        </button>
      </div>
      {remoteMsg && <div className="dsw-phone-remote" role="status">{remoteMsg}</div>}
      {!remoteMsg && tunnel.error && <div className="dsw-phone-remote" role="alert">
        ⚠ {tunnelErrorMap[tunnel.error] ?? tunnel.error}{tunnel.detail ? `（${tunnel.detail}）` : ''}
      </div>}
      {!remoteMsg && !tunnel.error && tunnelPending && <div className="dsw-phone-remote" role="status">
        {tunnel.detail || tr('隧道启动中 (首次约 3-8 秒)', 'Tunnel starting (3–8s)')}
      </div>}
      {!remoteMsg && !tunnel.error && tunnelOn && <div className="dsw-phone-remote dsw-phone-ok" role="status">
        <div>{tr('✓ 公网地址已生成并自动复制:', '✓ Public URL ready & copied:')} {tunnel.url}</div>
        <div>{tr('手机开流量打开它即可(地址已含配对码)', 'Open it on mobile data (includes pairing token)')}</div>
      </div>}
    </div>

    <div className="dsw-phone-bottom">
      <label className="dsw-phone-port">
        <span>{tr('端口:', 'Port:')}</span>
        <input className="dsw-input" type="number" min="1024" max="65535" step="1" value={port}
          onChange={e => setPort(e.target.value)} disabled={busy}/>
      </label>
      <label className="dsw-phone-check">
        <input type="checkbox" checked={bridgeEnabled} onChange={e => setBridgeEnabled(e.target.checked)} disabled={busy}/>
        <span>{tr('启用手机监控端', 'Enable phone monitor')}</span>
      </label>
      <label className="dsw-phone-check">
        <input type="checkbox" checked={autostart} onChange={e => setAutostart(e.target.checked)} disabled={busy}
          title={tr('pix 启动后自动拉起公网隧道; 配对码与 cpolar 授权均已持久化, 无需重新配置', 'Auto-start public tunnel on launch')}/>
        <span>{tr('启动时自动开公网隧道', 'Auto-start public tunnel on launch')}</span>
      </label>
      <div className="dsw-phone-bottom-actions">
        <button type="button" className="dsw-btn-secondary" disabled={busy} onClick={() => void applyBottom()}>{tr('应用', 'Apply')}</button>
        {onClose && <button type="button" className="dsw-btn-secondary" onClick={onClose}>{tr('关闭', 'Close')}</button>}
      </div>
    </div>

    <div className="dsw-phone-status" role="status">{statusMsg || defaultStatus}</div>
  </div>
}

function FeishuSettings({feishu, control, busy}: {feishu: Feishu; control: Control; busy: boolean}) {
  const [appId, setAppId] = useState<string>()
  const [chatId, setChatId] = useState<string>()
  const [secret, setSecret] = useState('')
  const [notifyTask, setNotifyTask] = useState<boolean>()
  const notifyEnabled = notifyTask ?? feishu.notifyTask ?? false
  const status = {stopped: tr('已停止', 'Stopped'), connecting: tr('正在连接飞书', 'Connecting to Feishu'),
    'awaiting-chat': feishu.pairingVerification === 'verified'
      ? tr('长连接已建立 · 如需发送远程指令，请先在授权私聊发送 /status', 'Long connection established · send /status in the authorized DM before sending commands')
      : tr('长连接已建立 · 等待授权私聊验证', 'Long connection established · waiting for direct-chat verification'),
    connected: tr('长连接已建立 · 仅授权单聊', 'Long connection established · authorized direct chat only'),
    disconnected: tr('连接未建立 · 检查应用配置后重试', 'Not connected · check app configuration and retry')}
  async function start() {
    const result = await control({start: true, app_id: appId ?? '', app_secret: secret, chat_id: chatId ?? '', notify_task: notifyEnabled})
    setSecret('')
    if (result) { setAppId(undefined); setChatId(undefined); setNotifyTask(undefined) }
  }
  return <>
    <fieldset>
      <legend>{tr('飞书远程桥 · 私聊长连接', 'Feishu bridge · direct chat over a long connection')}</legend>
      <p>{tr('不需要公网隧道。指定的飞书单聊可控制桌面当前会话，其他会话不能绑定或发指令。', 'No public tunnel is needed. Only the specified Feishu direct chat can control the selected desktop conversation; other chats cannot pair or send commands.')}</p>
      {!feishu.enabled && <p role="status">{tr('请先在 Pix 原生插件市场启用飞书远程桥。', 'Enable Feishu Bridge in the Pix native plugin market first.')}</p>}
      <p role="status">{status[feishu.state]}</p>
      {feishu.pairingVerification === 'awaiting-chat' && <p role="status">{tr('请在已配置的机器人私聊发送一次 /status。验证会保留，之后 Pix-H 重启并取得公网地址时会自动发送链接。', 'Send /status once in the configured bot DM. Pix-H remembers the verification and sends the public link when the tunnel is ready after restart.')}</p>}
      {feishu.pairingVerification === 'verified' && <p role="status">{tr('私聊已验证。启动后公网隧道就绪时发送手机端链接，每 24 小时刷新成功后再发一次。链接含配对码，请勿转发。此功能不受任务通知开关影响。', 'Direct chat verified. The phone link is sent on startup when the tunnel is ready and after each successful 24-hour refresh, independently of task notifications. Keep this pairing link private.')}</p>}
      <label className="dsw-bridge-consent">
        <input type="checkbox" checked={notifyEnabled} onChange={e => setNotifyTask(e.target.checked)} disabled={busy || !feishu.enabled}/>
        {tr('推送任务完成通知', 'Send task completion notifications')}
      </label>
      <p>{tr('后台会话的通知仅显示任务状态。点击「保存并启动」保存此设置。', 'Background session notifications show only the task status. Select “Save and start” to save this setting.')}</p>
      <form className="dsw-bridge-form" onSubmit={e => {e.preventDefault(); void start()}}>
        <label>App ID <input className="dsw-input" value={appId ?? feishu.appId} onChange={e => setAppId(e.target.value)} placeholder="cli_" autoComplete="off" maxLength={256} disabled={busy || !feishu.enabled}/></label>
        <label>App Secret <input className="dsw-input" type="password" autoComplete="new-password" value={secret} onChange={e => setSecret(e.target.value)}
          placeholder={feishu.secretSaved ? tr('已保存，留空沿用', 'Saved; blank keeps it') : tr('应用密钥', 'App secret')} maxLength={256} disabled={busy || !feishu.enabled}/></label>
        <label>{tr('授权单聊 chat_id', 'Authorized direct chat ID')} <input className="dsw-input" value={chatId ?? feishu.chatId} onChange={e => setChatId(e.target.value)} placeholder="oc_" autoComplete="off" maxLength={256} disabled={busy || !feishu.enabled}/></label>
        <div className="dsw-bridge-controls">
          <button disabled={busy || !feishu.enabled}>{tr('保存并启动', 'Save and start')}</button>
          <button type="button" disabled={busy || feishu.state === 'stopped'} onClick={() => {setSecret(''); void control({start: false})}}>{tr('停止飞书远程桥', 'Stop Feishu bridge')}</button>
        </div>
      </form>
    </fieldset>
    <details open><summary>{tr('飞书接入步骤', 'Feishu setup')}</summary>
      <ol>
        <li><a href="https://open.feishu.cn/app" target="_blank" rel="noreferrer">{tr('飞书开放平台', 'Feishu Open Platform')}</a>{tr('：创建企业自建应用并添加机器人，复制应用凭据。', ': Create a custom enterprise app, add a bot, and copy the app credentials.')}</li>
        <li>{tr('按需开通消息权限，允许接收私聊及发消息（如 im:message、im:message:send_as_bot）。在事件与回调选择长连接，订阅 im.message.receive_v1，发布应用并确保目标用户可使用。', 'Grant direct-message receive and send permissions (e.g. im:message and im:message:send_as_bot). Select long connection under Events & Callbacks, subscribe to im.message.receive_v1, and publish the app for the intended user.')}</li>
        <li>{tr('核对机器人私聊事件的 chat_type 为 p2p，将 message.chat_id（oc_…）填入上方。若没有事件日志，也可在飞书官方 API 调试台以 open_id 给目标用户发送测试消息，从返回的 data.chat_id 获取单聊 ID。不要填群聊 ID 或用户 ID。', 'Verify that the bot’s direct-chat event has chat_type p2p, then enter message.chat_id (oc_…). Without an event log, use Feishu’s official API explorer to send the intended user a test message by open_id and use the returned data.chat_id. Do not enter a group or user ID.')}</li>
        <li>{tr('保存并启动。如果开发者后台要求先建立长连接，再返回配置事件订阅。从授权私聊发送 /status 完成验证，之后也可发送文本任务或 /stop。', 'Save and start. If the developer console requires an active long connection first, return to it now to finish subscribing. Send /status from the authorized chat to verify it, then use text tasks or /stop.')}</li>
        <li>{tr('如需使用完成通知中的「查看状态」按钮，请在飞书后台将 card.action.trigger 配置为长连接回调。', 'To use the “View status” button on completion cards, configure card.action.trigger as a long-connection callback in Feishu.')}</li>
      </ol>
    </details>
  </>
}
