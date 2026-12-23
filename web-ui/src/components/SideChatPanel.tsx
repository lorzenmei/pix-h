import { useEffect, useMemo, useRef, useState } from 'react'
import { ArrowUp, Square, X } from 'lucide-react'
import type { ChatMessage } from '../api/chat'
import { liveMessages } from '../api/live'
import { conversationTimeline } from '../api/turns'
import { tr } from '../i18n'
import type { PickerModel } from './ComposerModelPicker'
import { ReplyBody } from './ReplyBody'
import { WorkSteps } from './WorkSteps'
import './SideChatPanel.css'

export function SideChatPanel({
  project,
  models,
  initialModel,
  initialThinking,
  onClose,
  onToast,
}: {
  project: string
  models: PickerModel[]
  initialModel: { provider: string; id: string } | null
  initialThinking: string
  onClose: () => void
  onToast?: (msg: string) => void
}) {
  const [connected, setConnected] = useState(false)
  const [streaming, setStreaming] = useState(false)
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [draft, setDraft] = useState('')
  const [currentModel, setCurrentModel] = useState(initialModel)
  const [thinkingLevels, setThinkingLevels] = useState<string[]>([])
  const [thinkingLevel, setThinkingLevel] = useState(initialThinking || 'medium')
  const wsRef = useRef<WebSocket | null>(null)
  const scrollRef = useRef<HTMLDivElement | null>(null)
  const timeline = useMemo(() => conversationTimeline(messages), [messages])
  const activeTurn = streaming ? timeline.filter(item => item.kind === 'turn').at(-1)?.id : undefined

  useEffect(() => {
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const ws = new WebSocket(`${proto}//${window.location.host}/ws/side`)
    wsRef.current = ws
    ws.onopen = () => {
      ws.send(JSON.stringify({
        type: 'connect',
        project,
        provider: initialModel?.provider || '',
        modelId: initialModel?.id || '',
        thinking: initialThinking || '',
      }))
    }
    ws.onclose = () => {
      setConnected(false)
      setStreaming(false)
    }
    ws.onmessage = ev => {
      let pkt: any
      try { pkt = JSON.parse(ev.data) } catch { return }
      if (pkt.type === 'connected') {
        setConnected(Boolean(pkt.ok))
        if (!pkt.ok && pkt.error) onToast?.(pkt.error)
        return
      }
      if (pkt.type === 'system_notice' || pkt.type === 'rpc_offline') {
        setMessages(prev => [...prev, { id: `side-note-${Date.now()}`, role: 'notice', text: String(pkt.text || '') }])
        if (pkt.type === 'rpc_offline') setStreaming(false)
        return
      }
      if (pkt.type !== 'pi_event') return
      const rec = pkt.event || {}
      if (rec.type === 'response' && rec.success && rec.command === 'get_state' && rec.data) {
        if (rec.data.model?.id) setCurrentModel({ provider: rec.data.model.provider || '', id: rec.data.model.id })
        if (typeof rec.data.thinkingLevel === 'string') setThinkingLevel(rec.data.thinkingLevel)
        return
      }
      if (rec.type === 'response' && rec.success && rec.command === 'get_available_thinking_levels') {
        setThinkingLevels(Array.isArray(rec.data?.levels) ? rec.data.levels : [])
        return
      }
      if (rec.type === 'agent_start') setStreaming(true)
      if (rec.type === 'agent_settled') setStreaming(false)
      setMessages(prev => liveMessages(prev, rec))
    }
    return () => {
      try { ws.close() } catch { /* ignore */ }
    }
  }, [project])

  useEffect(() => {
    const el = scrollRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [timeline])

  function sendMsg() {
    const text = draft.trim()
    const ws = wsRef.current
    if (!text || !ws || ws.readyState !== WebSocket.OPEN || !connected) return
    setMessages(prev => [...prev, { id: crypto.randomUUID(), role: 'user', text, at: Date.now() }])
    ws.send(JSON.stringify({ type: 'prompt', text }))
    setDraft('')
  }

  return (
    <aside className="side-chat-drawer" aria-label={tr('侧边对话', 'Side Chat')}>
      <div className="side-chat-header">
        <strong>{tr('侧边对话', 'Side Chat')}</strong>
        <button type="button" className="dsw-icon-btn" title={tr('关闭并丢弃侧边对话', 'Close and discard side chat')} onClick={onClose}>
          <X size={15} />
        </button>
      </div>
      <div className="side-chat-sub">
        {connected ? tr('临时对话 · 不保存到历史记录', 'Ephemeral · not saved to history') : tr('连接中', 'Connecting')}
      </div>
      <div className="side-chat-scroll" ref={scrollRef}>
        {timeline.map(item => {
          if (item.kind === 'notice') return <div key={item.id} className="chat-notice dsw-muted">{item.text}</div>
          const busy = item.id === activeTurn
          return (
            <div key={item.id} className="chat-turn">
              {item.user && <div className="msg-user">{item.user.text}</div>}
              {(item.hasAssistant || busy) && (
                <div className="msg-assistant">
                  <WorkSteps turn={item} busy={busy} follow={true} expandByDefault={false} />
                  {item.reply && <ReplyBody text={item.reply} project={project} busy={busy} endedAt={item.endedAt} onToast={onToast} />}
                  {!busy && item.error !== undefined && <div className="chat-error" role="status">
                    {tr('请求失败', 'Request failed')}: {item.error || tr('未提供错误详情', 'No error details provided')}
                  </div>}
                </div>
              )}
            </div>
          )
        })}
      </div>
      <div className="side-chat-composer">
        <textarea
          value={draft}
          placeholder={tr('提出侧边问题… Enter 发送 · Shift+Enter 换行', 'Ask a quick side question… Enter sends')}
          onChange={e => setDraft(e.target.value)}
          onKeyDown={e => {
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault()
              sendMsg()
            }
          }}
        />
        <div className="side-chat-controls">
          <select
            className="dsw-select"
            style={{ flex: 1, minWidth: 0, fontSize: 12 }}
            disabled={!connected}
            value={currentModel ? `${currentModel.provider}::${currentModel.id}` : ''}
            onChange={e => {
              const [provider, modelId] = e.target.value.split('::')
              if (provider && modelId) wsRef.current?.send(JSON.stringify({ type: 'set_model', provider, modelId }))
            }}
          >
            {models.map(m => (
              <option key={`${m.provider}::${m.id}`} value={`${m.provider}::${m.id}`}>{m.id}</option>
            ))}
          </select>
          {thinkingLevels.length > 0 && (
            <select
              className="dsw-select"
              style={{ width: 82, fontSize: 12 }}
              disabled={!connected}
              value={thinkingLevel}
              onChange={e => wsRef.current?.send(JSON.stringify({ type: 'set_thinking', level: e.target.value }))}
            >
              {thinkingLevels.map(lv => <option key={lv} value={lv}>{lv}</option>)}
            </select>
          )}
          {streaming ? (
            <button type="button" className="dsw-btn-secondary" onClick={() => wsRef.current?.send(JSON.stringify({ type: 'abort' }))}>
              <Square size={12} fill="currentColor" />
            </button>
          ) : (
            <button type="button" className="dsw-btn-primary" disabled={!connected || !draft.trim()} onClick={sendMsg}>
              <ArrowUp size={14} />
            </button>
          )}
        </div>
      </div>
    </aside>
  )
}
