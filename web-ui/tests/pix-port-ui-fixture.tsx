import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { ConversationView, nextSkillsMode, type QueuedItem, type SkillsMode } from '../src/components/ConversationView'
import { RightPanel, SUBAGENT_TAB_KEY } from '../src/components/RightPanel'
import { ScheduledTasksPage } from '../src/components/ScheduledTasksPage'
import { DEFAULT_ADVISOR_SETTINGS, type AdvisorSettings } from '../src/api/advisor'
import type { ChatMessage } from '../src/api/chat'
import '../src/styles/theme.css'
import '../src/styles/workspace.css'
import '../src/styles/chat.css'

const SAMPLE_MESSAGES: ChatMessage[] = [
  { id: 'u1', role: 'user', text: 'Run subagent scan', at: 1000 },
  {
    id: 'a1',
    role: 'assistant',
    at: 1100,
    ended: 1500,
    streaming: false,
    intermediate: false,
    parts: [
      {
        kind: 'tool',
        id: 'tc1',
        name: 'subagent_wait',
        args: { agent_ids: ['sub_2_k4bsa'] },
        output: 'sub_2_k4bsa completed',
        done: true,
        isError: false,
      },
      {
        kind: 'text',
        id: 't1',
        text: '![Demo](C:/clips/demo.mp4)\n\nCheck `src/App.tsx:42` or [GPT citation](/C:/fixture/Work%20Tree/src/App.tsx#L42C8)',
      },
    ],
  },
]

function Fixture() {
  const [conversationKey, setConversationKey] = useState(1)
  const [drafts, setDrafts] = useState<Record<number, string>>({ 1: 'initial text' })
  const draft = drafts[conversationKey] || ''
  const setDraft = (value: string | ((previous: string) => string)) => setDrafts(prev => ({
    ...prev, [conversationKey]: typeof value === 'string' ? value : value(prev[conversationKey] || ''),
  }))
  const [queue, setQueue] = useState<QueuedItem[]>([
    { text: 'queued task one', attachments: [{ path: 'a.txt', name: 'a.txt' }], imageCount: 1 },
  ])
  const [rightOpen, setRightOpen] = useState(false)
  const [rightTab, setRightTab] = useState('')
  const [subagentIds, setSubagentIds] = useState<string[]>([])
  const [steered, setSteered] = useState('')
  const [skillsMode, setSkillsMode] = useState<SkillsMode>('auto')
  const [skillsPanelOpened, setSkillsPanelOpened] = useState(0)
  const [localAdvisor, setLocalAdvisor] = useState<AdvisorSettings | null>(null)
  const [advisor, setAdvisor] = useState<AdvisorSettings>(DEFAULT_ADVISOR_SETTINGS)

  return (
    <div className="app-shell">
      <ConversationView
        key={conversationKey}
        conversationKey={conversationKey}
        project="__projectless__"
        projectName="通用对话"
        sessionTitle="测试对话"
        connected={true}
        streaming={true}
        messages={SAMPLE_MESSAGES}
        draft={draft}
        preferences={{ enter_queues_while_running: true, spellcheck_enabled: false, thinking_expanded: false }}
        screenshots={[]}
        attachments={[]}
        captureEnabled={false}
        onCapture={() => {}}
        onRemoveScreenshot={() => {}}
        onCaptureError={() => {}}
        modelPicker={{
          models: [{ provider: 'openai', id: 'gpt-5.2' }, { provider: 'anthropic', id: 'claude-opus-4', name: 'Claude Opus 4' }],
          currentModel: { provider: 'openai', id: 'gpt-5.2' },
          thinkingLevels: ['low', 'medium', 'high'],
          thinkingLevel: 'medium',
          conversationKey: 1,
          onSelectModel: () => {},
          onSelectThinking: () => {},
        }}
        advisor={localAdvisor ?? advisor}
        advisorSessionFile="C:/sessions/demo.jsonl"
        advisorOverridden={!!localAdvisor}
        onAdvisorOverride={async enabled => setLocalAdvisor(enabled ? { ...advisor, scope: 'all', projects: [] } : null)}
        projects={[{ path: 'C:/repo', name: 'Fixture repo' }]}
        onAdvisorChange={async patch => {
          if (localAdvisor) { setLocalAdvisor({ ...localAdvisor, ...patch }); return }
          const res = await fetch('/api/advisor/settings', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(patch),
          })
          setAdvisor(await res.json())
        }}
        skillsMode={skillsMode}
        onCycleSkillsMode={() => setSkillsMode(prev => nextSkillsMode(prev))}
        rightOpen={rightOpen}
        slotProps={{ session: { sessionFile: 'C:/sessions/demo.jsonl' } }}
        onDraftChange={setDraft}
        onSend={() => {
          // Real App: while streaming, the accent Send follows the Enter preference.
          if (rightOpen || true) {
            setQueue(prev => [...prev, { text: draft }])
            setDraft('')
          }
        }}
        onOpenMemory={() => {}}
        onOpenSkills={() => setSkillsPanelOpened(n => n + 1)}
        onOpenMarket={() => {}}
        onOpenSubagent={ids => {
          setSubagentIds(ids)
          setRightTab(SUBAGENT_TAB_KEY)
          setRightOpen(true)
        }}
        queue={queue}
        onQueue={() => {
          setQueue(prev => [...prev, { text: draft }])
          setDraft('')
        }}
        onRemoveQueued={idx => setQueue(prev => prev.filter((_, i) => i !== idx))}
        onSendQueuedNow={idx => {
          setSteered(queue[idx]?.text || '')
          setQueue(prev => prev.filter((_, i) => i !== idx))
        }}
        onEditQueued={(idx, text) => setQueue(prev => prev.map((q, i) => i === idx ? { ...q, text } : q))}
        onRecallQueued={idx => {
          const item = queue[idx]
          if (item) setDraft(prev => prev ? `${prev}\n\n${item.text}` : item.text)
          setQueue(prev => prev.filter((_, i) => i !== idx))
        }}
        onAbort={() => {}}
        onToggleRight={() => setRightOpen(v => !v)}
      />
      <RightPanel
        open={rightOpen}
        activeTabKey={rightTab}
        slotProps={{ session: { sessionFile: 'C:/sessions/demo.jsonl' } }}
        subagentCandidateIds={subagentIds}
        onSelectTab={setRightTab}
        onClose={() => setRightOpen(false)}
        onOpenMarket={() => {}}
      />
      <button id="switch-chat" type="button" hidden onClick={() => setConversationKey(k => 3 - k)}>Switch chat</button>
      <output id="draft" hidden>{draft}</output>
      <output id="steered">{steered}</output>
      <output id="skills-panel-opened">{skillsPanelOpened}</output>
    </div>
  )
}

createRoot(document.getElementById('root')!).render(location.search === '?scheduled' ? (
  <ScheduledTasksPage projects={[]} models={[
    { provider: 'first', id: 'shared', name: 'Shared' }, { provider: 'second', id: 'shared', name: 'Shared' },
  ]} onBack={() => {}} onOpenSession={() => {}} onToast={() => {}} />
) : <Fixture />)
