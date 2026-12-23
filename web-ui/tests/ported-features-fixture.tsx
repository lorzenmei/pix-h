import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { ConversationView } from '../src/components/ConversationView'
import { ChangelogDialog } from '../src/components/ChangelogDialog'
import { CodexSyncDialog } from '../src/components/CodexSyncDialog'
import { SetupWizardDialog } from '../src/components/SetupWizardDialog'
import { ArchivedSessionsDialog } from '../src/components/ArchivedSessionsDialog'
import { DshMarket } from '../src/components/DshMarket'
import { PluginMarketPage } from '../src/components/PluginMarketPage'
import { PixDialog } from '../src/components/PixDialog'
import type { ChatMessage } from '../src/api/chat'
import '../src/styles/theme.css'
import '../src/styles/workspace.css'
import '../src/styles/chat.css'

const SAMPLE_MESSAGES: ChatMessage[] = [
  { id: 'u1', role: 'user', text: 'Draw architecture diagram', at: 1000 },
  {
    id: 'a1',
    role: 'assistant',
    at: 1100,
    ended: 1500,
    streaming: false,
    intermediate: false,
    parts: [
      {
        kind: 'text',
        id: 't1',
        text: 'Diagram below:\n\n```mermaid\nsequenceDiagram\n  Alice->>Bob: Hi\n```\n\nNeedleKeywordHere',
      },
    ],
  },
]

function Fixture() {
  const [draft, setDraft] = useState('')
  const [slashRan, setSlashRan] = useState('')
  const [sideOpen, setSideOpen] = useState(false)
  const [modal, setModal] = useState<'changelog' | 'codex' | 'wizard' | 'archived' | 'dsh' | null>(null)

  return (
    <div className="app-shell">
      <div style={{ display: 'none' }} data-slash-ran={slashRan} data-side-open={sideOpen ? '1' : '0'} />
      <div style={{ position: 'fixed', bottom: 4, left: 4, zIndex: 99, display: 'flex', gap: 4 }}>
        <button type="button" data-open-modal="changelog" onClick={() => setModal('changelog')}>changelog</button>
        <button type="button" data-open-modal="codex" onClick={() => setModal('codex')}>codex</button>
        <button type="button" data-open-modal="wizard" onClick={() => setModal('wizard')}>wizard</button>
        <button type="button" data-open-modal="archived" onClick={() => setModal('archived')}>archived</button>
        <button type="button" data-open-modal="dsh" onClick={() => setModal('dsh')}>dsh</button>
      </div>
      <ConversationView
        conversationKey={1}
        project="__projectless__"
        projectName="通用对话"
        sessionTitle="测试对话"
        connected={true}
        streaming={false}
        messages={SAMPLE_MESSAGES}
        draft={draft}
        preferences={{ enter_queues_while_running: false, spellcheck_enabled: true, thinking_expanded: false }}
        screenshots={[]}
        attachments={[]}
        captureEnabled={false}
        onCapture={() => {}}
        onRemoveScreenshot={() => {}}
        onCaptureError={() => {}}
        modelPicker={{
          models: [{ provider: 'openai', id: 'gpt-5.2' }],
          currentModel: { provider: 'openai', id: 'gpt-5.2' },
          thinkingLevels: ['low', 'medium', 'high'],
          thinkingLevel: 'medium',
          conversationKey: 1,
          onSelectModel: () => {},
          onSelectThinking: () => {},
        }}
        rightOpen={false}
        sideChatOpen={sideOpen}
        slotProps={{ session: {} }}
        onDraftChange={setDraft}
        onSend={() => {}}
        onSlashCommand={(cmd) => { setSlashRan(cmd); return true }}
        onOpenMemory={() => {}}
        onOpenSkills={() => {}}
        onOpenMarket={() => {}}
        queue={[]}
        onQueue={() => {}}
        onRemoveQueued={() => {}}
        onAbort={() => {}}
        onToggleRight={() => {}}
        onToggleSideChat={() => setSideOpen(v => !v)}
      />
      {modal && (
        <PixDialog title={modal} onClose={() => setModal(null)}>
          {modal === 'changelog' && <ChangelogDialog />}
          {modal === 'codex' && <CodexSyncDialog onSynced={() => {}} onToast={() => {}} />}
          {modal === 'wizard' && <SetupWizardDialog onOpenAuth={() => {}} onOpenCodexSync={() => {}} onDone={() => setModal(null)} onToast={() => {}} />}
          {modal === 'archived' && <ArchivedSessionsDialog onOpenSession={() => {}} onChanged={() => {}} onToast={() => {}} />}
          {modal === 'dsh' && <DshMarket plugins={[]} onOpenAdapter={() => {}} onToggleAdapter={async () => {}} onDraft={() => {}} onAdapt={() => {}} />}
        </PixDialog>
      )}
    </div>
  )
}

createRoot(document.getElementById('root')!).render(location.pathname === '/inventory'
  ? <PluginMarketPage plugins={[]} models={[]} onBack={() => {}} onPluginsChanged={async () => {}}
      onOpenRightTab={() => {}} onToast={() => {}} />
  : <Fixture />)
