import { useEffect, useState } from 'react'
import { ArrowUpCircle, Globe, Settings2, Smartphone, Terminal, Wifi } from 'lucide-react'
import { tr, useLanguage } from '../i18n'

export type StatusIndicator =
  | 'disconnected'
  | 'connecting'
  | 'idle'
  | 'running'
  | 'stopping'
  | 'compacting'
  | 'failed'
  | 'offline'

export function resolveStatusMeta(
  status: StatusIndicator,
  translate: (zh: string, en?: string) => string = tr,
): { tone: 'idle' | 'connecting' | 'ok' | 'streaming' | 'error'; label: string } {
  switch (status) {
    case 'connecting':
      return { tone: 'connecting', label: translate('● 连接中', '● Connecting') }
    case 'failed':
      return { tone: 'error', label: translate('● 连接失败', '● Connection Failed') }
    case 'offline':
      return { tone: 'error', label: translate('● 连接断开', '● Disconnected') }
    case 'compacting':
      return { tone: 'streaming', label: translate('● 上下文压缩中', '● Compacting context') }
    case 'stopping':
      return { tone: 'streaming', label: translate('● 正在停止', '● Stopping') }
    case 'running':
      return { tone: 'streaming', label: translate('● 运行中', '● Running') }
    case 'idle':
      return { tone: 'ok', label: translate('● 空闲', '● Idle') }
    case 'disconnected':
    default:
      return { tone: 'idle', label: translate('● 未连接', '● Disconnected') }
  }
}

interface BridgeStatus {
  phone: boolean
  url: string
  phoneDetails?: { enabled: boolean; port: number; addresses: { scope: 'lan' | 'local'; url: string }[] }
  tunnel?: { available: boolean; state: 'stopped' | 'starting' | 'running' | 'stopping' | 'error'; error: string; url: string }
}

interface SshSummary {
  enabled: boolean
  hosts: { id: string; name: string; is_default: boolean; last_status: string; ssh_command: string }[]
}

export function StatusStrip({ connected, busy, status, version, piUpdate, bridgeRefreshKey = 0, onOpenPhone, onOpenSsh, onOpenPiUpdate, onToast }: {
  connected: boolean
  busy: boolean
  status?: StatusIndicator
  version: string
  /** 新版本号；有值时在状态栏显示一键更新按钮 */
  piUpdate?: string
  bridgeRefreshKey?: number
  onOpenPhone?: () => void
  onOpenSsh?: () => void
  onOpenPiUpdate?: () => void
  onToast?: (message: string) => void
}) {
  useLanguage()
  const [bridge, setBridge] = useState<BridgeStatus | null>(null)
  const [sshInfo, setSshInfo] = useState<SshSummary | null>(null)

  useEffect(() => {
    let alive = true
    let inflight = false
    const poll = async () => {
      if (inflight) return
      inflight = true
      try {
        const [bRes, sRes] = await Promise.all([
          fetch('/api/native-market/bridges', { cache: 'no-store' }),
          fetch('/api/ssh/hosts', { cache: 'no-store' }),
        ])
        if (bRes.ok && alive) setBridge(await bRes.json())
        if (sRes.ok && alive) setSshInfo(await sRes.json())
      } catch {
        /* ignore transient local polling errors */
      } finally {
        inflight = false
      }
    }
    void poll()
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') void poll()
    }, 3000)
    const onVisible = () => { if (document.visibilityState === 'visible') void poll() }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      alive = false
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [bridgeRefreshKey])

  const phoneOn = Boolean(bridge?.phone)
  const tunnelState = bridge?.tunnel?.state || 'stopped'
  const tunnelUrl = phoneOn && tunnelState === 'running' ? (bridge?.tunnel?.url || '') : ''
  const lanUrl = phoneOn
    ? (bridge?.phoneDetails?.addresses.find(a => a.scope === 'lan')?.url
      || bridge?.phoneDetails?.addresses[0]?.url || bridge?.url || '')
    : ''

  async function onPhoneClick() {
    if (tunnelUrl) {
      try {
        await navigator.clipboard.writeText(tunnelUrl)
        onToast?.(tr('✓ 已复制公网地址(含配对码)，手机流量打开即用'))
        return
      } catch { /* fall through to open phone dialog */ }
    } else if (phoneOn && lanUrl) {
      try {
        await navigator.clipboard.writeText(lanUrl)
        onToast?.(tr('✓ 已复制局域网地址'))
        return
      } catch { /* fall through to open phone dialog */ }
    }
    onOpenPhone?.()
  }

  const phoneState = tunnelUrl ? 'public' : (phoneOn && tunnelState === 'starting') ? 'starting' : phoneOn ? 'lan' : 'off'
  const phoneLabel = phoneState === 'public'
    ? tr('手机远程端 · 公网在线', 'Phone · Public online')
    : phoneState === 'starting'
      ? tr('手机远程端 · 公网连接中', 'Phone · Connecting')
      : phoneState === 'lan'
        ? tr('手机远程端 · 仅局域网', 'Phone · LAN only')
        : tr('手机远程端 · 未开启', 'Phone · Off')
  const phoneTip = phoneState === 'public'
    ? `${tr('手机远程端 · 公网在线', 'Phone · Public online')}\n${tr('点击复制公网配对地址，右键或点设置管理', 'Click to copy public pairing URL; right-click or open settings to manage')}`
    : phoneState === 'lan'
      ? `${tr('手机远程端 · 仅局域网', 'Phone · LAN only')}\n${tr('点击复制局域网配对地址，点设置开启公网隧道', 'Click to copy LAN URL; open settings for public tunnel')}`
      : tr('手机远程端未启用 (设置 → 手机监控端)')

  const effectiveStatus: StatusIndicator = status ?? (busy ? 'running' : connected ? 'idle' : 'disconnected')
  const statusMeta = resolveStatusMeta(effectiveStatus)

  return <footer className="status-strip">
    <span className={`status-indicator status-${statusMeta.tone}`} data-status={effectiveStatus}>{statusMeta.label}</span>
    <aside>
      {sshInfo?.enabled !== false && onOpenSsh && (() => {
        const def = sshInfo?.hosts?.find(h => h.is_default) || sshInfo?.hosts?.[0]
        const online = def?.last_status === 'online'
        const label = def ? `SSH · ${def.name}` : tr('SSH 远程', 'Remote SSH')
        const tip = def
          ? `${def.ssh_command}\n${tr('点击打开 SSH 远程开发工作站', 'Click to open Remote SSH workstation')}`
          : tr('点击连接远程 Ubuntu 主机 (如 ssh root@192.168.0.101)', 'Click to connect a remote Ubuntu host')
        return (
          <button
            type="button"
            className={`status-phone ${online ? 'status-phone-public' : def ? 'status-phone-lan' : 'status-phone-off'}`}
            title={tip}
            onClick={onOpenSsh}
          >
            <Terminal size={12} />
            <span>{label}</span>
          </button>
        )
      })()}
      <span className="status-phone-group">
        <button
          type="button"
          className={`status-phone status-phone-${phoneState}`}
          data-phone-state={phoneState}
          title={phoneTip}
          onClick={() => void onPhoneClick()}
          onContextMenu={e => { if (onOpenPhone) { e.preventDefault(); onOpenPhone() } }}
        >
          {phoneState === 'public' ? <Globe size={12}/>
            : phoneState === 'starting' ? <Globe size={12} className="spin"/>
              : phoneState === 'lan' ? <Wifi size={12}/>
                : <Smartphone size={12}/>}
          <span>{phoneLabel}</span>
        </button>
        {onOpenPhone && phoneOn && <button
          type="button"
          className="status-phone-manage"
          title={tr('打开手机监控端与公网隧道设置', 'Open phone monitor & tunnel settings')}
          aria-label={tr('打开手机监控端与公网隧道设置', 'Open phone monitor & tunnel settings')}
          onClick={onOpenPhone}
        ><Settings2 size={11}/></button>}
      </span>
      {piUpdate && onOpenPiUpdate && (
        <button
          type="button"
          className="status-pi-update"
          title={tr('点击打开 pi CLI 更新面板', 'Open pi CLI update panel')}
          onClick={onOpenPiUpdate}
        >
          <ArrowUpCircle size={12}/>
          <span>{tr('更新 pi CLI {v}', 'Update pi CLI {v}').replace('{v}', piUpdate)}</span>
        </button>
      )}
      <span className="status-runtime">{version && `pi CLI ${version} · `}pi RPC</span>
    </aside>
  </footer>
}
