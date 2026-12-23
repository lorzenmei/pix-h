import { createRoot } from 'react-dom/client'
import { useState } from 'react'
import { ConversationView } from '../src/components/ConversationView'
import { normalizeHistoryMessages, type ChatMessage } from '../src/api/chat'
import { liveMessages } from '../src/api/live'
import { SubagentInspectorPanel } from '../src/components/SubagentInspectorPanel'
import '../src/styles/theme.css'
import '../src/styles/workspace.css'
import '../src/styles/chat.css'

const noop = () => {}
const history = normalizeHistoryMessages(Array.from({ length: 160 }, (_, i) => [
  { entry_id: `u${i}`, role: 'user', content: `Question ${i}\nMore prompt details` },
  { role: 'assistant', stopReason: 'toolUse', content: `Intermediate ${i}` },
  { role: 'assistant', stopReason: 'stop', content: `## Final answer ${i}\n\n` + ('Details for this answer. '.repeat(45)) },
]).flat())
const live: ChatMessage = { role: 'user', id: 'live', text: 'Live prompt' }
const summaryHistory = normalizeHistoryMessages([
  { entry_id: 'recent', role: 'user', content: 'Recent question' },
  { role: 'assistant', stopReason: 'toolUse', content: 'Hidden work' },
  { role: 'assistant', stopReason: 'stop', content: '## 最新总结\n\nMarkdown **keeps** the source.' },
  { entry_id: 'failed', role: 'user', content: 'Failed question' },
  { role: 'assistant', stopReason: 'error', content: 'Failed partial', errorMessage: 'test failure' },
])
const earlierSummary = normalizeHistoryMessages([
  { entry_id: 'earlier', role: 'user', content: 'Earlier question' },
  { role: 'assistant', stopReason: 'stop', content: '## Earlier summary\n\n<p onclick="void 0">Safe HTML</p>\n\n**Formatted**' },
])

const planUser = { id: 'plan-user', role: 'user', text: 'Plan fixture' } as const
const planDetails = (status: string) => ({ pixTaskPlan: { version: 1, steps: [{ title: '检查实现', status: 'completed' }, { title: '验证行为', status }] } })

function Fixture() {
  const [conversationKey, setKey] = useState(1)
  const [messages, setMessages] = useState<ChatMessage[]>(history)
  const [streaming, setStreaming] = useState(false)
  const [historyMore, setHistoryMore] = useState(false)
  const [pages, setPages] = useState(0)
  const [loadingEarlier, setLoadingEarlier] = useState(false)
  const [inspect, setInspect] = useState(false)
  Object.assign(window, { railFixture: {
    start() { setStreaming(true); setMessages([...history, live]) },
    progress(length: number) { setMessages([...history, live, { role: 'assistant', id: 'answer', streaming: true,
      parts: [{ kind: 'text', id: 'text', text: 'Streaming answer. '.repeat(length) }] }]) },
    finish() { setStreaming(false); setMessages([...history, live, { role: 'assistant', id: 'answer', streaming: false,
      parts: [{ kind: 'text', id: 'text', text: 'Settled answer. '.repeat(80) }] }]) },
    seedChanges() {
      setKey(key => key + 1); setStreaming(false); setHistoryMore(false)
      setMessages(history.slice(0, 72).flatMap((row, i): ChatMessage[] => i % 3 !== 2 ? [row] : [row,
        { id: 'changes-' + i, role: 'turn_changes', changeIds: ['c' + i] }]))
    },
    seedPages() {
      setKey(key => key + 1); setStreaming(false); setHistoryMore(true); setPages(2)
      setMessages(history.slice(60))
    },
    prepend() {
      setMessages(current => [...history.slice((pages - 1) * 30, pages * 30), ...current])
      setPages(pages - 1); setHistoryMore(pages > 1); setLoadingEarlier(false)
    },
    seedSummary() {
      setHistoryMore(true); setStreaming(true)
      setMessages([...summaryHistory, live, { role: 'assistant', id: 'answer', streaming: true,
        parts: [{ kind: 'text', id: 'text', text: 'Streaming answer' }] }])
    },
    plan(status: string, fromHistory: boolean) {
      setStreaming(!fromHistory)
      const toolCall = { type: 'toolCall', id: 'update', name: 'pix_update_plan' }
      if (fromHistory) {
        setMessages(normalizeHistoryMessages([
          { ...planUser, entry_id: 'plan-user', content: planUser.text },
          { entry_id: 'tool', role: 'assistant', stopReason: 'toolUse', content: [toolCall] },
          { entry_id: 'result', role: 'toolResult', toolCallId: 'update', content: [], details: planDetails(status) },
          { entry_id: 'final', role: 'assistant', stopReason: 'stop', content: 'Plan reply' },
        ]))
      } else {
        const started = liveMessages([planUser], { type: 'agent_start' })
        setMessages(liveMessages(started, { type: 'tool_execution_end', toolCallId: 'update', toolName: 'pix_update_plan',
          result: { details: planDetails(status) } }))
      }
    },
    inspect() { setInspect(true) },
    reset() { setKey(key => key + 1); setHistoryMore(false); setStreaming(false); setMessages([]) },
  } })
  if (inspect) return <SubagentInspectorPanel sessionFile="fixture.jsonl" candidateIds={['sub_old']} />
  return <div className="app-shell"><ConversationView conversationKey={conversationKey} projectName="Fixture" sessionTitle="Turn rail"
    connected streaming={streaming} messages={messages} historyMore={historyMore}
    loadingEarlier={loadingEarlier}
    onLoadEarlier={() => {
      if (pages) { setLoadingEarlier(true); return }
      setHistoryMore(false); setMessages(current => [...earlierSummary, ...current])
    }}
    draft="" preferences={{ thinking_expanded: false,
      spellcheck_enabled: true, enter_queues_while_running: true }} screenshots={[]} captureEnabled={false}
    onCapture={noop} onRemoveScreenshot={noop} onCaptureError={noop}
    modelPicker={{ conversationKey, models: [], currentModel: null, thinkingLevels: [], thinkingLevel: 'off',
      onSelectModel: noop, onSelectThinking: noop }} rightOpen={false} slotProps={{}} onDraftChange={noop} onSend={noop}
    onOpenMemory={noop} onOpenSkills={noop} onOpenMarket={noop} queue={[]} onQueue={noop} onRemoveQueued={noop}
    onAbort={noop} onToggleRight={noop}/></div>
}

createRoot(document.getElementById('root')!).render(<Fixture/>)
