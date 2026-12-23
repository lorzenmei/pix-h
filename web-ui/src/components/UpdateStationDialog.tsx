import { useCallback, useEffect, useState } from 'react'
import { Play, RefreshCw, Square } from 'lucide-react'
import { apiGet, apiPost } from '../api/client'
import { tr } from '../i18n'

interface StationStatus {
  version: string
  running: boolean
  port: number
  updates_dir: string
  manifest: { version: string; file: string; size: number; sha256: string; notes?: string } | null
  station_url: string
}

export function UpdateStationDialog({ onToast }: { onToast: (msg: string) => void }) {
  const [status, setStatus] = useState<StationStatus | null>(null)
  const [url, setUrl] = useState('')
  const [busy, setBusy] = useState(false)
  const [checkMsg, setCheckMsg] = useState('')

  const refresh = useCallback(async () => {
    try {
      const s = await apiGet<StationStatus>('/api/update-station/status')
      setStatus(s)
      setUrl(prev => prev || s.station_url || (s.running ? `http://127.0.0.1:${s.port}` : ''))
    } catch {
      onToast(tr('无法读取局域网更新状态。', 'Could not load LAN update status.'))
    }
  }, [onToast])

  useEffect(() => {
    void refresh()
  }, [refresh])

  async function toggleStation() {
    setBusy(true)
    try {
      if (status?.running) {
        await apiPost('/api/update-station/stop', {})
      } else {
        const res = await apiPost<{ ok: boolean; message?: string }>('/api/update-station/start', {})
        if (!res.ok) onToast(res.message || tr('基站启动失败。', 'Failed to start update station.'))
      }
      await refresh()
    } finally {
      setBusy(false)
    }
  }

  async function checkRemote() {
    if (!url.trim()) return
    setBusy(true)
    setCheckMsg('')
    try {
      const res = await apiPost<{ ok: boolean; update_available: boolean; manifest?: { version: string; file: string; notes?: string }; error?: string }>(
        '/api/update-station/check',
        { url },
      )
      if (!res.ok) {
        setCheckMsg(res.error || tr('检查失败', 'Check failed'))
      } else if (res.update_available && res.manifest) {
        setCheckMsg(
          tr(`发现新版 V${res.manifest.version} (${res.manifest.file})`, `New version V${res.manifest.version} available (${res.manifest.file})`)
          + (res.manifest.notes ? `\n${res.manifest.notes}` : ''),
        )
      } else {
        setCheckMsg(tr('当前已是最新版本。', 'Already up to date.'))
      }
    } catch (err: any) {
      setCheckMsg(String(err?.message || tr('连接更新基站失败', 'Failed to contact update station')))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="dsw-plugin-stack">
      <div className="dsw-surface-card" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
        <strong>{tr('检查局域网更新 (客户端)', 'Check for LAN Updates')}</strong>
        <div className="dsw-row-gap">
          <input
            className="dsw-input"
            style={{ flex: 1 }}
            placeholder="http://192.168.x.x:8519"
            value={url}
            onChange={e => setUrl(e.target.value)}
          />
          <button type="button" className="dsw-btn-primary" disabled={busy || !url.trim()} onClick={() => void checkRemote()}>
            <RefreshCw size={13} />{tr('检查更新', 'Check')}
          </button>
        </div>
        {checkMsg && <div className="dialog-body" style={{ fontSize: 12.5 }}>{checkMsg}</div>}
      </div>

      <div className="dsw-surface-card" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
          <div>
            <strong>{tr('本机更新基站 (只读共享 updates/)', 'Local Update Station')}</strong>
            <div className="dsw-muted" style={{ fontSize: 12 }}>
              {status?.running
                ? tr(`运行中 · 端口 ${status.port}`, `Running · port ${status.port}`)
                : tr('未启动', 'Stopped')}
            </div>
          </div>
          <button type="button" className="dsw-btn-secondary" disabled={busy} onClick={() => void toggleStation()}>
            {status?.running ? <><Square size={13} />{tr('停止基站', 'Stop')}</> : <><Play size={13} />{tr('启动基站', 'Start')}</>}
          </button>
        </div>
        {status?.updates_dir && <div className="dsw-muted" style={{ fontSize: 11.5 }}><code>{status.updates_dir}</code></div>}
        <div className="dsw-muted" style={{ fontSize: 12 }}>
          {status?.manifest
            ? tr(`当前清单: V${status.manifest.version} · ${status.manifest.file}`, `Manifest: V${status.manifest.version} · ${status.manifest.file}`)
            : tr('updates/manifest.json 尚未发布清单', 'No manifest in updates/manifest.json')}
        </div>
      </div>
    </div>
  )
}
