import React, { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  apiDelete,
  apiGet,
  apiPost,
  setSessionFlag,
  type SessionFlagAction,
  type BootstrapData,
  type ChatPreferences,
  type ModelItem,
  type ProjectInfo,
  type ArchivedSessionInfo,
} from './api/client'
import { ConversationView, nextSkillsMode, normalizeSkillsMode, type QueuedItem } from './components/ConversationView'
import { RightPanel, SUBAGENT_TAB_KEY } from './components/RightPanel'
import { SettingsPage } from './components/SettingsPage'
import { Sidebar } from './components/Sidebar'
import type { ManagerRequest } from './components/ChatManager'
import { RemovalProvider, focusIdleComposer, useRemoval } from './components/RemovalProvider'
import { syncPlugins, type PluginManifest } from './kernel/pluginLoader'
import { bindDshHost, publishDshSession, syncDshRuntimePlugins, type DshRuntimeSnapshot } from './kernel/dshModuleLoader'
import {StatusStrip, type StatusIndicator} from './components/StatusStrip'
import {initLanguage,toggleLanguage,useLanguage,tr} from './i18n'
import { assistantError, assistantParts, isIntermediate, normalizeHistoryMessages, type ChatMessage } from './api/chat'
import { announceLiveUser, liveMessages } from './api/live'
import { fetchHistoryPage, mergeHistoryTail, nextHistoryCursor, prependHistoryPage } from './api/history'
import { useComposerPreferences } from './api/composerPreferences'
import { type AdvisorSnapshot, fetchAdvisorSettings, saveAdvisorSettings, type AdvisorSettings } from './api/advisor'
import type { PickerModel } from './components/ComposerModelPicker'
import { globalSlots, Slot } from './kernel/slots'
import { DshMainPanel, useDshNavigation, type DshPanel } from './kernel/dshLayout'

import { InteractionDialog } from './components/InteractionDialog'
import { PixDialog } from './components/PixDialog'
import { AdvancedMenu, SettingsMenu, isDesktopPanel, panelLabels, type DesktopPanel } from './components/AdvancedMenu'
import { type AdvancedSettings } from './components/AdvancedOptions'
import { DesktopTitleBar } from './components/DesktopTitleBar'
import { WorkstationDialog, type WorkstationBridge } from './components/WorkstationDialog'
import { MigrationDialog } from './components/MigrationDialog'
import { MigrationDownload, useMigrationDownload, type MigrationProgress } from './components/MigrationDownload'
import { ConversationPreferences, defaultChatPreferences } from './components/ConversationPreferences'
import { MAX_ATTACHMENTS, inspectLocalFiles, uploadBrowserFile, type AttachedFile } from './components/AttachmentBar'
import { MAX_SCREENSHOT_ATTACHMENTS, toPromptImages, type ScreenshotAttachment } from './components/ScreenshotButton'
import { resolveContextWindow } from './components/ContextRing'
import { hasCompletionTarget, TaskCompletionCards, type TaskCompletion } from './components/TaskCompletionCards'
import { ContextCompactionCards, isContextCompaction, type ContextCompaction } from './components/ContextCompactionCards'
import { ContextHintCard, CONTEXT_HINT_THRESHOLDS, type ContextHint } from './components/ContextHintCard'

const MemoryPage = lazy(() => import('./components/MemoryPage').then(m => ({ default: m.MemoryPage })))
const PluginMarketPage = lazy(() => import('./components/PluginMarketPage').then(m => ({ default: m.PluginMarketPage })))
const WorkerBoard = lazy(() => import('./components/WorkerBoard').then(m => ({ default: m.WorkerBoard })))
const ScheduledTasksPage = lazy(() => import('./components/ScheduledTasksPage').then(m => ({ default: m.ScheduledTasksPage })))
const NeuralFlowPanel = lazy(() => import('./components/NeuralFlowPanel').then(m => ({ default: m.NeuralFlowPanel })))
const EnginePreferences = lazy(() => import('./components/EnginePreferences').then(m => ({ default: m.EnginePreferences })))
const ExtensionCenter = lazy(() => import('./components/ExtensionCenter').then(m => ({ default: m.ExtensionCenter })))
const BridgeSettings = lazy(() => import('./components/BridgeSettings').then(m => ({ default: m.BridgeSettings })))
const ModelSettings = lazy(() => import('./components/ModelSettings').then(m => ({ default: m.ModelSettings })))
const ArchivedSessionsDialog = lazy(() => import('./components/ArchivedSessionsDialog').then(m => ({ default: m.ArchivedSessionsDialog })))
const ChatManager = lazy(() => import('./components/ChatManager').then(m => ({ default: m.ChatManager })))
const CodexSyncDialog = lazy(() => import('./components/CodexSyncDialog').then(m => ({ default: m.CodexSyncDialog })))
const ChangelogDialog = lazy(() => import('./components/ChangelogDialog').then(m => ({ default: m.ChangelogDialog })))
const SetupWizardDialog = lazy(() => import('./components/SetupWizardDialog').then(m => ({ default: m.SetupWizardDialog })))
const UpdateStationDialog = lazy(() => import('./components/UpdateStationDialog').then(m => ({ default: m.UpdateStationDialog })))
const PiUpdateDialog = lazy(() => import('./components/PiUpdateDialog').then(m => ({ default: m.PiUpdateDialog })))
const SideChatPanel = lazy(() => import('./components/SideChatPanel').then(m => ({ default: m.SideChatPanel })))
const RemoteSshPanel = lazy(() => import('./components/RemoteSshPanel').then(m => ({ default: m.RemoteSshPanel })))

function modelSettingsKey(model: ModelItem) {
  return `${model.provider}/${model.id}`
}

function isBridgePlugin(id: string): boolean {
  return id === 'pix-phone-monitor' || id === 'pix-feishu-bridge'
}

declare global {
  interface Window {
    pixDesktop?: WorkstationBridge & {
      setLanguage?(lang: string): void
      setTheme?(theme: 'dark' | 'light'): void
      setUnreadCount?(count: number): void
      chooseFolder?(): Promise<string | null>
      chooseFiles?(): Promise<string[]>
      saveSummary?(file: import('./components/summaryExport').SummaryExportFile): Promise<{ filename: string } | null>
      readClipboard?(): Promise<{ kind: 'files'; paths: string[] } | { kind: 'image'; mimeType: 'image/png'; data: string; width: number; height: number } | null>
      readClipboardText?(): Promise<string>
      writeClipboardText?(text: string): Promise<boolean>
      openPath?(filePath: string): Promise<boolean>
      startMigrationDownload?(): Promise<string | null>
      revealMigrationDownload?(): Promise<boolean>
      onMigrationProgress?(listener: (progress: MigrationProgress) => void): () => void
      openGitWindow?(project: string): Promise<boolean>
      openExternal?(url: string): Promise<boolean>
      getPathForFile?(file: File): string
      notifyReady?(): void
      notifyCompletion?(value: Pick<TaskCompletion, 'id' | 'project' | 'sessionFile'> & Partial<Pick<TaskCompletion, 'projectName' | 'title' | 'elapsedMs'>>): void
      onCommand?(handler: (command: string, value: unknown) => void): (() => void) | void
      quit?(): void
    }
  }
}

function normalizeQueueItems(items: unknown): QueuedItem[] {
  if (!Array.isArray(items)) return []
  return items.map(item =>
    typeof item === 'string'
      ? { text: item }
      : {
          text: String((item as any)?.text || ''),
          attachments: Array.isArray((item as any)?.attachments) ? (item as any).attachments : undefined,
          imageCount: Number((item as any)?.imageCount || 0) || undefined,
        },
  )
}

interface SessionConnection {
  view: number
  project: string
  sessionFile: string
  startEmpty: boolean
}

interface StoredDraft {
  text: string
  attachments: AttachedFile[]
  rawPaths?: string[]
  screenshots: ScreenshotAttachment[]
}

function normDraftPath(raw: string): string {
  const s = raw.trim()
  if (!s) return ''
  if (/^[A-Za-z]:/.test(s) || s.includes('\\')) {
    return s.replace(/[\\/]+/g, '\\').replace(/\\+$/, '').toLowerCase()
  }
  return s.replace(/\/+/g, '/').replace(/\/+$/, '') || '/'
}

function draftKeyFor(project: string, sessionFile: string): string {
  if (sessionFile && sessionFile.trim()) return normDraftPath(sessionFile)
  const proj = (project || '__projectless__').trim()
  if (proj.startsWith('__')) return `__new_proj__:${proj}`
  return `__new_proj__:${normDraftPath(proj)}`
}

export function App() {
  return <RemovalProvider><Workspace /></RemovalProvider>
}

function Workspace() {
  const confirmRemoval = useRemoval()
  const lang=useLanguage()
  useEffect(()=>window.pixDesktop?.setLanguage?.(lang),[lang])
  const [runningFiles,setRunningFiles] = useState<string[]>([])
  const switching = useRef(0)
  const pendingConnection = useRef<SessionConnection | null>(null)
  const queueEditing = useRef(false)
  const [completions, setCompletions] = useState<TaskCompletion[]>([])
  const seenCompletions = useRef(new Set<string>())
  const [queue, setQueue] = useState<QueuedItem[]>([]), [piVersion, setPiVersion] = useState('')
  // pi CLI 自动更新提醒 (移植自 Pix main_window._auto_check_pi_update): 有新版时状态栏显示一键更新按钮
  const [piUpdateAvailable, setPiUpdateAvailable] = useState('')
  const [piUpdatePanel, setPiUpdatePanel] = useState<{ manual: boolean } | null>(null)
  const piUpdateNotified = useRef('')   // 本轮已 toast 过的版本, 避免重复打扰
  const piUpdateInFlight = useRef(false)
  const [subagentCandidateIds, setSubagentCandidateIds] = useState<string[]>([])
  const [section, setSection] = useState<'auth'|'experts'>('auth')
  const [panel, setPanel] = useState<DesktopPanel | null>(null)
  const [sshInitialSpec, setSshInitialSpec] = useState('')
  const [bridgeRefreshKey, setBridgeRefreshKey] = useState(0)
  const [focusSearchKey, setFocusSearchKey] = useState(0)
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false)
  const [sideChatOpen, setSideChatOpen] = useState(false)
  const [chatPreferences, setChatPreferences] = useState<ChatPreferences>(defaultChatPreferences)
  const [info, setInfo] = useState<{title:string; body:string}|null>(null)
  const [workstation, setWorkstation] = useState<'closed' | 'open' | 'minimized'>('closed')
  const [migrationOpen, setMigrationOpen] = useState(false)
  const migrationDownload = useMigrationDownload()
  const infoRequest = useRef(0)
  const [questions,setQuestions] = useState<React.ComponentProps<typeof InteractionDialog>['question'][]>([])
  const [version, setVersion] = useState('')
  const [theme, setTheme] = useState<'dark' | 'light'>('dark')
  useEffect(() => {
    document.documentElement.dataset.theme = theme
    if (theme === 'dark') document.body.setAttribute('data-ds-dark-theme', '')
    else document.body.removeAttribute('data-ds-dark-theme')
    window.pixDesktop?.setTheme?.(theme)
  }, [theme])
  const [codemode, setCodemode] = useState<'off' | 'on' | 'only'>('off')
  const [skillsMode, setSkillsMode] = useState('auto')
  const [mcpEnabled, setMcpEnabled] = useState(true)
  const [superagentEnabled, setSuperagentEnabled] = useState(true)
  const [constitutionEnabled, setConstitutionEnabled] = useState(true)
  const [pluginOfferEnabled, setPluginOfferEnabled] = useState(false)
  const [minimalUi, setMinimalUi] = useState(false)
  // 工程记忆（跨会话沉淀）状态：启用时聊天框图标为绿色，且“全局生效”偏好持久化
  const [memoryEnabled, setMemoryEnabled] = useState(true)
  const [memoryGlobalDefault, setMemoryGlobalDefault] = useState(false)
  const [blueprintEnabled, setBlueprintEnabled] = useState(false)
  const [blueprintBatch, setBlueprintBatch] = useState('')
  const [taskListView, setTaskListView] = useState<'project' | 'time'>('project')
  const [gitBranch, setGitBranch] = useState('')
  const [projects, setProjects] = useState<ProjectInfo[]>([])
  const [archivedSessions, setArchivedSessions] = useState<ArchivedSessionInfo[]>([])
  const [managerRequest, setManagerRequest] = useState<ManagerRequest | null>(null)
  // Pix `_sync_taskbar_badge`: tray / taskbar badge = number of unread sessions (archived already filtered server-side).
  const unreadCount = useMemo(
    () => projects.reduce((n, p) => n + p.sessions.reduce((m, s) => m + (s.unread ? 1 : 0), 0), 0),
    [projects])
  useEffect(()=>window.pixDesktop?.setUnreadCount?.(unreadCount),[unreadCount])
  const [plugins, setPlugins] = useState<PluginManifest[]>([])
  const [models, setModels] = useState<PickerModel[]>([])
  const [advisorState, setAdvisor] = useState<(AdvisorSnapshot & { file: string; view: number }) | null>(null)
  const composerPrefs = useComposerPreferences()
  const [pickerRequest, setPickerRequest] = useState(0)
  const [boost, setBoost] = useState({ enabled: false, supported: false })
  const [disabledModels, setDisabledModels] = useState<ModelItem[]>([])
  const modelOptions = useMemo(() => {
    const hidden = new Set(disabledModels.map(modelSettingsKey))
    return models.filter(model => !hidden.has(modelSettingsKey(model)))
  }, [models, disabledModels])
  const [currentModel, setCurrentModel] = useState<ModelItem | null>(null)
  const currentModelRef = useRef(currentModel)
  currentModelRef.current = currentModel
  const [thinkingLevels, setThinkingLevels] = useState<string[]>([])
  const [thinkingLevel, setThinkingLevel] = useState('medium')

  const [activeProject, setActiveProject] = useState('__projectless__')
  const [activeSessionFile, setActiveSessionFile] = useState('')
  const [page, setPage] = useState<'chat' | 'market' | 'memory' | 'settings' | 'workers' | 'blueprint' | 'scheduled' | DshPanel>('chat')
  useDshNavigation(setPage)
  const [marketRequest, setMarketRequest] = useState<{ package?: string; version?: string; key?: string }>()
  useEffect(() => {
    const manage = (event: Event) => {
      const detail = (event as CustomEvent).detail
      setMarketRequest({
        package: typeof detail?.package === 'string' ? detail.package : undefined,
        version: typeof detail?.version === 'string' ? detail.version : undefined,
        key: typeof detail?.key === 'string' ? detail.key : undefined,
      })
      setPage('market')
    }
    window.addEventListener('pix:dsh-manage', manage)
    return () => window.removeEventListener('pix:dsh-manage', manage)
  }, [])
  useEffect(() => {
    if (page !== 'market') setMarketRequest(undefined)
  }, [page])
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [conversationKey, setConversationKey] = useState(0)
  const previousPage = useRef(page)
  React.useLayoutEffect(() => {
    if (previousPage.current === 'market' && page === 'chat') focusIdleComposer()
    previousPage.current = page
  }, [page])
  const [historyMore, setHistoryMore] = useState(false)
  const [loadingEarlier, setLoadingEarlier] = useState(false)
  const [historyPhase, setHistoryPhase] = useState<'ready' | 'loading' | 'failed'>('ready')
  const historyCursor = useRef({ before: '', paged: false })
  const historyLoad = useRef(0)
  const earlierLoad = useRef(false)
  const [forking, setForking] = useState(false)
  const forkPending = useRef(false)
  const [forkPicker, setForkPicker] = useState(false)
  const expectedSession = useRef('')
  const requireOpenedFile = useRef(false)
  const [draft, setDraft] = useState('')
  const [screenshots, setScreenshots] = useState<ScreenshotAttachment[]>([])
  const [attachments, setAttachments] = useState<AttachedFile[]>([])
  const draftRef = useRef('')
  const screenshotsRef = useRef<ScreenshotAttachment[]>([])
  const attachmentsRef = useRef<AttachedFile[]>([])
  const draftsCacheRef = useRef<Record<string, StoredDraft>>({})
  const activeDraftKeyRef = useRef<string>('')
  const draftTimerRef = useRef<number | null>(null)
  const restoringDraftRef = useRef(false)
  draftRef.current = draft
  screenshotsRef.current = screenshots
  attachmentsRef.current = attachments
  const activeProjectRef = useRef(activeProject)
  activeProjectRef.current = activeProject
  useEffect(() => { document.body.dataset.pixProject = activeProject || '' }, [activeProject])
  const activeSessionFileRef = useRef('')
  activeSessionFileRef.current = activeSessionFile
  const connPhaseRef = useRef<'disconnected' | 'connecting' | 'ok' | 'failed' | 'offline'>('disconnected')
  const pendingModelCmdRef = useRef<Record<string, any> | null>(null)
  const recoverWsRef = useRef<(() => void) | null>(null)
  const pendingScreenshot = useRef<{ id: string; text: string; screenshots: ScreenshotAttachment[]; attachments: AttachedFile[] } | null>(null)
  const pendingTextPrompts = useRef(new Map<string, string>())
  const pendingQueue = useRef<{ text: string; files: AttachedFile[]; shots: ScreenshotAttachment[] } | null>(null)
  const [connected, setConnected] = useState(false)
  const [streaming, setStreaming] = useState(false)
  const [finishing, setFinishing] = useState(false)
  const [connPhase, setConnPhase] = useState<'disconnected' | 'connecting' | 'ok' | 'failed' | 'offline'>('disconnected')
  connPhaseRef.current = connPhase
  const streamingRef = useRef(false)
  streamingRef.current = streaming
  const [stopping, setStopping] = useState(false)
  const [compactions, setCompactions] = useState<ContextCompaction[]>([])
  const [compactRequests, setCompactRequests] = useState(() => new Map<string, string>())
  const compactKey = normDraftPath(activeSessionFile)
  const currentCompaction = compactions.find(job => normDraftPath(job.sessionFile) === compactKey)
  const compacting = compactRequests.has(compactKey) || currentCompaction?.status === 'running'
  const canCompact = connected && Boolean(compactKey) && !streaming && !compacting && queue.length === 0

  const [stats, setStats] = useState({
    ctxTokens: 0,
    ctxWindow: 0,
    totalTokens: 0,
    costDisplay: '$0.0000',
  })

  const [rightOpen, setRightOpen] = useState(false)
  const [rightTab, setRightTab] = useState('')
  const [toastMsg, setToastMsg] = useState('')
  // Context hints are evaluated ONLY on get_session_stats responses scoped to the
  // current view (never on agent_settled, whose stats reply may lag or belong to a
  // queued follow-up that already started). One hint per session file per variant.
  const [contextHint, setContextHint] = useState<(ContextHint & { sessionKey: string }) | null>(null)
  const hintDismissedRef = useRef<Set<string>>(new Set())
  const wsRef = useRef<WebSocket | null>(null)
  const toastTimer = useRef<number | null>(null)

  const showToast = useCallback((msg: string) => {
    setToastMsg(msg)
    if (toastTimer.current) window.clearTimeout(toastTimer.current)
    toastTimer.current = window.setTimeout(() => setToastMsg(''), 3600)
  }, [])

  const advisor = advisorState?.file === activeSessionFile && advisorState.view === conversationKey ? advisorState : null
  const advisorRequest = useRef(0)
  const advisorWrite = useRef<Promise<AdvisorSnapshot> | null>(null)
  const [advisorRefresh, setAdvisorRefresh] = useState(0)
  // New chats can have a path before Pi has created the file. Recheck after
  // the first response, without refetching on every turn of an existing chat.
  const checkNewSession = !!activeSessionFile && !advisor?.sessionAvailable && !streaming && messages.length > 0
  useEffect(() => {
    const request = ++advisorRequest.current
    let alive = true
    const current = () => alive && request === advisorRequest.current && conversationKey === switching.current &&
      activeSessionFile === activeSessionFileRef.current
    // A save from the previous chat can also affect this chat's global defaults.
    void (async () => {
      await advisorWrite.current?.catch(() => {})
      if (!current()) return
      const snapshot = await fetchAdvisorSettings(activeSessionFile)
      if (current()) setAdvisor({ ...snapshot, file: activeSessionFile, view: conversationKey })
    })().catch(() => { if (current()) setAdvisor(null) })
    return () => { alive = false }
  }, [activeSessionFile, conversationKey, connected, checkNewSession, advisorRefresh])

  const changeAdvisor = useCallback(async (patch: Partial<AdvisorSettings>, override?: boolean) => {
    const current = () => conversationKey === switching.current && activeSessionFile === activeSessionFileRef.current
    if (!advisor || !current() || advisorWrite.current || (override !== undefined && !advisor.sessionAvailable)) {
      throw new Error(tr('顾问配置正在更新，请重试。', 'Advisor settings are updating. Please retry.'))
    }
    const request = ++advisorRequest.current
    const write = saveAdvisorSettings(patch, advisor.sessionAvailable ? activeSessionFile : '', advisor.overridden, override)
    advisorWrite.current = write
    try {
      const snapshot = await write
      if (!current() || request !== advisorRequest.current) return
      setAdvisor({ ...snapshot, file: activeSessionFile, view: conversationKey })
      if ('mode' in patch) {
        const labels = {
          periodic: tr('顾问模式：定期审阅', 'Advisor: periodic review'),
          on_demand: tr('顾问模式：按需咨询', 'Advisor: on demand'),
          guided: tr('顾问模式：智能指挥', 'Advisor: guided'),
          off: tr('顾问模式已关闭', 'Advisor disabled'),
        }
        showToast(labels[snapshot.settings.mode])
      }
    } catch (error) {
      if (current()) setAdvisorRefresh(count => count + 1)
      throw error
    } finally {
      advisorWrite.current = null
    }
  }, [activeSessionFile, conversationKey, advisor, showToast])

  const openRightTab = useCallback((keyOrPrefix: string) => {
    const tabs = globalSlots.entries('sidebar.right.tab')
    const match = tabs.find((t) => t.key === keyOrPrefix || t.key.startsWith(keyOrPrefix))
    setRightTab(match ? match.key : tabs[0]?.key || '')
    setRightOpen(true)
  }, [])

  const refreshPlugins = useCallback(async () => {
    const [res, rt] = await Promise.all([
      apiGet<{ plugins: PluginManifest[] }>('/api/plugins'),
      apiGet<DshRuntimeSnapshot>('/api/dsh-runtime/status').catch(() => null),
    ])
    const list = res.plugins || []
    setPlugins(list)
    await syncPlugins(list, { openRightTab, toast: showToast })
    if (rt?.plugins) await syncDshRuntimePlugins(rt.plugins, { openRightTab, toast: showToast }, rt.commands)
  }, [openRightTab, showToast])

  const projectRefresh = useRef(0)
  const refreshProjects = useCallback(async () => {
    const request = ++projectRefresh.current
    const [res, archived] = await Promise.all([
      apiGet<{ projects: ProjectInfo[] }>('/api/projects'),
      apiGet<{ sessions: ArchivedSessionInfo[] }>('/api/sessions/archived')
        .catch(() => ({ sessions: [] as ArchivedSessionInfo[] })),
    ])
    if (request !== projectRefresh.current) return
    setProjects(res.projects || [])
    setArchivedSessions(archived.sessions || [])
  }, [])

  const wsSend = useCallback((payload: Record<string, any>, scope: 'view' | 'global' = 'view') => {
    const ws = wsRef.current
    if (!ws || ws.readyState !== WebSocket.OPEN) return
    if (scope === 'global') {
      ws.send(JSON.stringify(payload))
    } else {
      const expectedSessionFile = activeSessionFileRef.current
      const targetsSession = ['prompt', 'enqueue', 'abort', 'compact', 'edit_queue', 'dequeue', 'recall_queue',
        'send_queued_now', 'queue_editing', 'set_model', 'set_thinking', 'set_boost', 'ui_answer'].includes(payload.type)
      ws.send(JSON.stringify({ ...payload, view: switching.current,
        ...(targetsSession && expectedSessionFile ? { expectedSessionFile } : {}) }))
    }
  }, [])

  const requestCompaction = () => {
    if (!canCompact || wsRef.current?.readyState !== WebSocket.OPEN ||
        compactKey !== normDraftPath(activeSessionFileRef.current)) {
      showToast(!compactKey ? tr('当前对话还没有可压缩的历史。', 'This chat has no history to compact.')
        : tr('请等当前对话空闲且排期清空后再压缩。', 'Wait until this chat is idle and its queue is empty.'))
      return
    }
    setCompactRequests(prev => new Map(prev).set(compactKey, currentCompaction?.id || ''))
    setContextHint(null)
    wsSend({ type: 'compact' })
  }

  const cancelCompaction = ({ id, sessionFile, project }: ContextCompaction) => {
    if (wsRef.current?.readyState !== WebSocket.OPEN) {
      showToast(tr('连接已断开，暂时无法取消上下文压缩。', 'Not connected. Could not cancel context compaction.'))
      return
    }
    // The job on this card may belong to another view, or already have been replaced.
    wsSend({ type: 'cancel_compaction', jobId: id, sessionFile, project }, 'global')
  }

  const flushConnection = useCallback(() => {
    const next = pendingConnection.current
    if (!next || next.view !== switching.current) return
    if (wsRef.current?.readyState !== WebSocket.OPEN) {
      recoverWsRef.current?.()
      return
    }
    pendingConnection.current = null
    wsSend({ type: 'connect', project: next.project, sessionFile: next.sessionFile, startEmpty: next.startEmpty })
  }, [wsSend])

  const setQueueEditing = useCallback((active: boolean) => {
    if (queueEditing.current === active) return
    queueEditing.current = active
    wsSend({ type: 'queue_editing', active })
  }, [wsSend])

  const persistDraftNow = useCallback((key: string, text: string, files: AttachedFile[], shots: ScreenshotAttachment[], keepalive = false) => {
    if (!key) return
    if (draftTimerRef.current) {
      window.clearTimeout(draftTimerRef.current)
      draftTimerRef.current = null
    }
    if (text || files.length || shots.length) {
      draftsCacheRef.current[key] = { text, attachments: files, screenshots: shots }
    } else {
      delete draftsCacheRef.current[key]
    }
    void fetch('/api/drafts', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      keepalive,
      body: JSON.stringify({
        key,
        text,
        attachments: files.map(f => ({ path: f.path, name: f.name, is_image: f.is_image, mime: f.mime })),
      }),
    }).catch(() => {})
  }, [])

  const restoreDraftFor = useCallback((project: string, sessionFile: string) => {
    const nextKey = draftKeyFor(project, sessionFile)
    activeDraftKeyRef.current = nextKey
    const entry = draftsCacheRef.current[nextKey]
    const view = switching.current
    restoringDraftRef.current = true
    setDraft(draftRef.current = entry?.text || '')
    setScreenshots(screenshotsRef.current = entry?.screenshots || [])
    setAttachments(attachmentsRef.current = entry?.attachments || [])
    window.setTimeout(() => { if (view === switching.current) restoringDraftRef.current = false }, 0)
    if (entry?.rawPaths?.length && !entry.attachments.length) {
      void inspectLocalFiles(entry.rawPaths, null).then(res => {
        if (draftsCacheRef.current[nextKey] !== entry) return
        entry.attachments = res.items
        delete entry.rawPaths
        if (view === switching.current && activeDraftKeyRef.current === nextKey) {
          setAttachments(res.items)
        }
      }).catch(() => {})
    }
  }, [])

  useEffect(() => {
    if (restoringDraftRef.current || !activeDraftKeyRef.current) return
    const key = activeDraftKeyRef.current
    if (draft || attachments.length || screenshots.length) {
      draftsCacheRef.current[key] = { text: draft, attachments, screenshots }
    } else {
      delete draftsCacheRef.current[key]
    }
    if (draftTimerRef.current) window.clearTimeout(draftTimerRef.current)
    draftTimerRef.current = window.setTimeout(() => {
      draftTimerRef.current = null
      persistDraftNow(key, draftRef.current, attachmentsRef.current, screenshotsRef.current)
    }, 300)
  }, [draft, attachments, screenshots, persistDraftNow])

  useEffect(() => {
    const flush = () => {
      if (activeDraftKeyRef.current) {
        persistDraftNow(activeDraftKeyRef.current, draftRef.current, attachmentsRef.current, screenshotsRef.current, true)
      }
    }
    window.addEventListener('beforeunload', flush)
    window.addEventListener('pagehide', flush)
    return () => {
      window.removeEventListener('beforeunload', flush)
      window.removeEventListener('pagehide', flush)
    }
  }, [persistDraftNow])

  const loadHistoryTail = useCallback(async (view: number, file: string) => {
    if (!file) return
    const request = ++historyLoad.current
    const current = () => request === historyLoad.current && view === switching.current &&
      normDraftPath(activeSessionFileRef.current) === normDraftPath(file)
    try {
      const page = await fetchHistoryPage(file)
      if (!current()) return
      const journal = normalizeHistoryMessages(page.messages || [])
      setMessages(prev => view === switching.current ? mergeHistoryTail(prev, journal) : prev)
      if (!historyCursor.current.paged) {
        historyCursor.current.before = nextHistoryCursor(page)
        setHistoryMore(Boolean(historyCursor.current.before))
      }
      setHistoryPhase('ready')
    } catch {
      if (current()) setHistoryPhase('failed')
    }
  }, [])

  const connectSession = useCallback(
    async (project: string, sessionFile: string, startEmpty = false, confirmFile = false) => {
      if (activeDraftKeyRef.current) {
        persistDraftNow(activeDraftKeyRef.current, draftRef.current, attachmentsRef.current, screenshotsRef.current)
      }
      wsSend({ type: 'view', visible: false })
      setQueueEditing(false)
      const view = ++switching.current
      pendingConnection.current = null
      pendingModelCmdRef.current = null
      ++historyLoad.current
      historyCursor.current = { before: '', paged: false }
      earlierLoad.current = false
      setHistoryMore(false)
      setLoadingEarlier(false)
      setForkPicker(false)
      setConversationKey(view)
      setMessages([])
      setConnected(false)
      setConnPhase('connecting')
      setStreaming(false)
      setFinishing(false)
      setStopping(false)
      setQuestions([])
      setQueue([])
      setSubagentCandidateIds([])
      setGitBranch('')
      setCurrentModel(null)
      setThinkingLevel('medium')
      setThinkingLevels([])
      setBoost({ enabled: false, supported: false })
      setStats({ ctxTokens: 0, ctxWindow: 0, totalTokens: 0, costDisplay: '$0.0000' })
      // Session switch: hints never carry over; dismissal memory stays per session file.
      setContextHint(null)
      pendingScreenshot.current = null
      pendingTextPrompts.current.clear()
      pendingQueue.current = null
      const effectiveSession = startEmpty ? '' : sessionFile
      if (effectiveSession) {
        setCompletions(prev => prev.filter(card => !card.background || card.project !== project || card.sessionFile !== effectiveSession))
      }
      activeProjectRef.current = project
      activeSessionFileRef.current = expectedSession.current = effectiveSession
      requireOpenedFile.current = confirmFile
      setActiveProject(project)
      setActiveSessionFile(effectiveSession)
      restoreDraftFor(project, effectiveSession)
      setPage('chat')
      setHistoryPhase(effectiveSession ? 'loading' : 'ready')
      pendingConnection.current = { view, project, sessionFile: effectiveSession, startEmpty }
      flushConnection()
      if (effectiveSession) void loadHistoryTail(view, effectiveSession)
    },
    [wsSend, setQueueEditing, persistDraftNow, restoreDraftFor, flushConnection, loadHistoryTail]
  )

  const dismissCompletion = useCallback((id: string) => {
    setCompletions(prev => prev.filter(card => card.id !== id))
  }, [])

  const openCompletion = useCallback((target: unknown) => {
    if (!hasCompletionTarget(target)) return
    const { project, sessionFile } = target
    setPanel(null)
    infoRequest.current++
    setInfo(null)
    void connectSession(project, sessionFile, false)
  }, [connectSession])

  useEffect(() => window.pixDesktop?.onCommand?.((command, value) => {
    if (command === 'open-task-completion') openCompletion(value)
    else if (command === 'system-resume') recoverWsRef.current?.()
  }), [openCompletion])

  // Global capture-phase external link guard across chat, dialogs, and plugins:
  // always open http(s)/mailto links in the OS default browser, never navigate Pix away.
  useEffect(() => {
    const handleExternalLink = (e: MouseEvent) => {
      if (e.type === 'auxclick' && e.button !== 1) return
      const node = e.target instanceof Element ? e.target : (e.target instanceof Node ? e.target.parentElement : null)
      const link = node?.closest<HTMLAnchorElement>('a[href]')
      if (!link) return
      const raw = (link.getAttribute('href') || '').trim()
      const href = /^www\./i.test(raw) ? `https://${raw}` : raw
      if (!/^(?:https?:\/\/|mailto:)/i.test(href)) return
      e.preventDefault()
      e.stopPropagation()
      const openExt = window.pixDesktop?.openExternal
      if (typeof openExt === 'function') {
        void Promise.resolve(openExt(href)).then(ok => {
          if (!ok) void apiPost('/api/open-external', { url: href }).catch(() => {})
        }).catch(() => { void apiPost('/api/open-external', { url: href }).catch(() => {}) })
      } else {
        window.open(href, '_blank', 'noopener,noreferrer')
      }
    }
    document.addEventListener('click', handleExternalLink, true)
    document.addEventListener('auxclick', handleExternalLink, true)
    return () => {
      document.removeEventListener('click', handleExternalLink, true)
      document.removeEventListener('auxclick', handleExternalLink, true)
    }
  }, [])

  // Initial bootstrap + WebSocket connection (parallelized for faster launch)
  useEffect(() => {
    let alive = true
    void initLanguage().catch(() => {})
    void apiGet<{ version: string }>('/api/pi/local').then(r => { if (alive) setPiVersion(r.version) }).catch(() => {})

    // ---- pi CLI 静默自动检查 (Pix: 5s 后首发, 失败退避 60s/180s, 之后每 6h 复查) ----
    const PI_RETRY_DELAYS_MS = [60_000, 180_000]
    const PI_POLL_INTERVAL_MS = 6 * 3600 * 1000
    let piTimer: number | null = null
    let piRetries = 0
    const schedulePiCheck = (delay: number) => {
      if (!alive) return
      if (piTimer !== null) window.clearTimeout(piTimer)
      piTimer = window.setTimeout(() => void runPiCheck(), Math.max(1000, delay))
    }
    const applyPiCheck = (s: { local?: string | null; latest?: string | null; needs_update?: boolean; dismissed?: boolean; reason?: string }) => {
      if (!alive) return
      if (s.local) setPiVersion(s.local)
      if (!s.latest) {
        if (piRetries < PI_RETRY_DELAYS_MS.length) schedulePiCheck(PI_RETRY_DELAYS_MS[piRetries++])
        else { piRetries = 0; schedulePiCheck(PI_POLL_INTERVAL_MS) }
        return
      }
      piRetries = 0
      schedulePiCheck(PI_POLL_INTERVAL_MS)
      if (!s.needs_update || s.dismissed) { setPiUpdateAvailable(''); return }
      setPiUpdateAvailable(s.latest || '')
      if (piUpdateNotified.current !== s.latest) {
        piUpdateNotified.current = s.latest || ''
        showToast(tr('pi CLI 可更新: {cur} → {latest}（状态栏可一键更新）', 'pi CLI update available: {cur} → {latest} (one-click in status bar)')
          .replace('{cur}', s.local || '?').replace('{latest}', s.latest || ''))
      }
    }
    const runPiCheck = async () => {
      if (piUpdateInFlight.current) return
      piUpdateInFlight.current = true
      try {
        const mod = await import('./components/PiUpdateDialog')
        const s = await mod.fetchPiUpdate(false)
        applyPiCheck(s)
      } catch {
        schedulePiCheck(PI_RETRY_DELAYS_MS[Math.min(piRetries++, PI_RETRY_DELAYS_MS.length - 1)])
      } finally {
        piUpdateInFlight.current = false
      }
    }
    schedulePiCheck(5000)
    ;(async () => {
      try {
        const [boot, savedDrafts] = await Promise.all([
          apiGet<BootstrapData>('/api/bootstrap'),
          apiGet<{ drafts: Record<string, { text?: string; attachments?: { path: string }[] }> }>('/api/drafts')
            .catch((): { drafts: Record<string, { text?: string; attachments?: { path: string }[] }> } => ({ drafts: {} })),
        ])
        if (!alive) return
        const hydrated: Record<string, StoredDraft> = {}
        for (const [k, v] of Object.entries(savedDrafts.drafts || {})) {
          const normKey = k.startsWith('__new_proj__:') ? draftKeyFor(k.slice('__new_proj__:'.length), '') : (k.startsWith('__') ? k : normDraftPath(k))
          hydrated[normKey] = {
            text: String(v?.text || ''),
            attachments: [],
            rawPaths: (v?.attachments || []).map(a => a?.path).filter((p): p is string => Boolean(p)),
            screenshots: [],
          }
        }
        draftsCacheRef.current = { ...hydrated, ...draftsCacheRef.current }
        setVersion(boot.version)
        setTheme(boot.theme || 'dark')
        setCodemode(boot.codemode || 'off')
        setSkillsMode(boot.skills_mode || 'auto')
        setMcpEnabled(boot.mcp_enabled !== false)
        setSuperagentEnabled(boot.superagent_enabled !== false)
        setConstitutionEnabled(boot.constitution_enabled !== false)
        setPluginOfferEnabled(Boolean(boot.plugin_offer_enabled))
        setMinimalUi(Boolean(boot.minimal_ui))
        setMemoryEnabled(boot.project_memory_enabled !== false)
        setMemoryGlobalDefault(Boolean(boot.memory_default_global))
        setBlueprintEnabled(boot.blueprint_enabled === true)
        setTaskListView(boot.task_list_view === 'time' ? 'time' : 'project')
        setChatPreferences(boot.conversation_preferences || defaultChatPreferences)
        setProjects(boot.projects || [])
        // The archived sidebar group needs its own list; bootstrap only carries active chats.
        void refreshProjects().catch(() => {})
        setModels(boot.models || [])
        setDisabledModels(boot.disabled_models || [])
        setPlugins(boot.plugins || [])

        const initProj = boot.active_project || '__projectless__'
        const projObj = (boot.projects || []).find((p) => p.path === initProj) || boot.projects?.[0]
        const firstSess = projObj?.sessions?.[0]?.file || ''
        const initPath = projObj?.path || '__projectless__'
        if (switching.current === 0) {
          activeProjectRef.current = initPath
          activeSessionFileRef.current = expectedSession.current = firstSess
          setActiveProject(initPath)
          setActiveSessionFile(firstSess)
          setHistoryPhase(firstSess ? 'loading' : 'ready')
          setCurrentModel(boot.default_model)
          restoreDraftFor(initPath, firstSess)
          setConnPhase('connecting')
        }

        // Open the socket and load plugins without blocking on the initial history.
        void syncPlugins(boot.plugins || [], { openRightTab, toast: showToast }).catch(() => {})
        // Reconcile from the live runtime snapshot rather than the boot payload: the Node
        // sidecar starts asynchronously, and a failed first mount used to leave no pet until
        // the user reloaded the whole app.
        const reconcileRuntimePlugins = async () => {
          const rt = await apiGet<DshRuntimeSnapshot>('/api/dsh-runtime/status').catch(() => null)
          if (alive && rt?.plugins) {
            await syncDshRuntimePlugins(rt.plugins, { openRightTab, toast: showToast }, rt.commands).catch(() => {})
          }
          return rt
        }
        void reconcileRuntimePlugins()
        const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
        const wsUrl = `${proto}//${window.location.host}/ws`
        let reconnectTimer: number | null = null
        let pingTimer: number | null = null
        let reconnectAttempt = 0
        let disconnectedNotified = false
        let connectingSince = Date.now()
        let lastProbeAt = 0
        let reconcileTimer: number | null = null
        let reconcileLeft = 6

        const clearTimers = () => {
          if (reconnectTimer !== null) { window.clearTimeout(reconnectTimer); reconnectTimer = null }
          if (pingTimer !== null) { window.clearTimeout(pingTimer); pingTimer = null }
          if (reconcileTimer !== null) { window.clearInterval(reconcileTimer); reconcileTimer = null }
        }
        // Bounded cold-start repair window: retry mounting DSH clients while the sidecar warms up.
        reconcileTimer = window.setInterval(() => {
          if (!alive || --reconcileLeft <= 0) {
            if (reconcileTimer !== null) { window.clearInterval(reconcileTimer); reconcileTimer = null }
            return
          }
          void reconcileRuntimePlugins()
        }, 5000)

        const scheduleReconnect = () => {
          if (!alive || reconnectTimer !== null) return
          const delay = Math.min(5000, 600 * Math.pow(1.7, reconnectAttempt))
          reconnectAttempt = Math.min(reconnectAttempt + 1, 6)
          reconnectTimer = window.setTimeout(() => {
            reconnectTimer = null
            if (alive) openSocket(true)
          }, delay)
        }

        const openSocket = (isReconnect: boolean) => {
          if (!alive) return
          clearTimers()
          const prev = wsRef.current
          if (prev && (prev.readyState === WebSocket.OPEN || prev.readyState === WebSocket.CONNECTING)) {
            wsRef.current = null
            try { prev.close() } catch { /* ignore */ }
          }
          connectingSince = Date.now()
          if (isReconnect) { setConnPhase('connecting'); setCompactRequests(new Map()) }
          const ws = new WebSocket(wsUrl)
          let compactRevision = -1
          let lastCompactions: ContextCompaction[] = []
          wsRef.current = ws

          ws.onopen = () => {
            if (!alive || wsRef.current !== ws) { try { ws.close() } catch { /* ignore */ }; return }
            reconnectAttempt = 0
            if (!pendingConnection.current && isReconnect) {
              const proj = activeProjectRef.current || '__projectless__'
              const sf = activeSessionFileRef.current || ''
              pendingConnection.current = { view: switching.current, project: proj, sessionFile: sf, startEmpty: !sf }
            }
            wsSend({ type: 'get_compactions' })
            flushConnection()
          }

          ws.onclose = () => {
            if (!alive || wsRef.current !== ws) return
            wsRef.current = null
            pendingQueue.current = null
            if (pingTimer !== null) { window.clearTimeout(pingTimer); pingTimer = null }
            setConnected(false)
            setStreaming(false)
            setFinishing(false)
            setConnPhase('connecting')
            setStopping(false)
            setCompactRequests(new Map())
            if (!disconnectedNotified) {
              disconnectedNotified = true
              showToast(tr('连接已断开，正在自动重连', 'Connection lost, reconnecting'))
            }
            scheduleReconnect()
          }

          ws.onerror = () => {
            // onclose always follows and triggers reconnect
          }

          ws.onmessage = (ev) => {
          if (!alive || wsRef.current !== ws) return
          let pkt: any
          try {
            pkt = JSON.parse(ev.data)
          } catch {
            return
          }
          if (!pkt || typeof pkt !== 'object') return
          if (pkt.type === 'pong') {
            if (pingTimer !== null) { window.clearTimeout(pingTimer); pingTimer = null }
            if (pkt.online === false || connPhaseRef.current !== 'ok') {
              const proj = activeProjectRef.current || '__projectless__'
              const sf = activeSessionFileRef.current || ''
              setConnPhase('connecting')
              wsSend({ type: 'connect', project: proj, sessionFile: sf, startEmpty: !sf })
            }
            return
          }
          if(pkt.type==='catalog_changed'){
            // A refresh ping without runningFiles (e.g. from the scheduled-task runtime) must not
            // wipe the run rings of the conversations the user is currently watching.
            if (Array.isArray(pkt.runningFiles)) setRunningFiles(pkt.runningFiles)
            refreshProjects().catch(()=>{})
            return
          }
          // Compactions belong to a session, not to the selected websocket view.
          if (pkt.type === 'context_compactions') {
            if (!Array.isArray(pkt.jobs) || !Number.isInteger(pkt.revision) || pkt.revision <= compactRevision) return
            compactRevision = pkt.revision
            const jobs = (pkt.jobs as unknown[]).filter(isContextCompaction)
            const current = normDraftPath(activeSessionFileRef.current)
            const completed = jobs.find(job => job.status === 'done' && normDraftPath(job.sessionFile) === current &&
              !lastCompactions.some(prev => prev.id === job.id && prev.status === 'done'))
            const anyCompleted = jobs.some(job => job.status === 'done' && lastCompactions.some(prev => prev.id === job.id && prev.status === 'running'))
            lastCompactions = jobs
            setCompactions(jobs)
            setCompactRequests(prev => {
              const next = new Map(prev)
              for (const job of jobs) {
                const key = normDraftPath(job.sessionFile)
                if (prev.has(key) && prev.get(key) !== job.id) next.delete(key)
              }
              return next.size === prev.size ? prev : next
            })
            if (completed && connPhaseRef.current === 'ok') {
              wsSend({ type: 'get_stats' })
              void loadHistoryTail(switching.current, activeSessionFileRef.current)
            }
            if (anyCompleted) void refreshProjects().catch(() => {})
            return
          }
          if (pkt.type === 'compact_rejected') {
            const key = normDraftPath(String(pkt.sessionFile || ''))
            setCompactRequests(prev => { const next = new Map(prev); next.delete(key); return next })
            showToast(String(pkt.error || tr('无法开始压缩上下文。', 'Could not start context compaction.')))
            return
          }
          if (pkt.type === 'compact_cancel_rejected') {
            showToast(String(pkt.error || tr('无法取消上下文压缩。', 'Could not cancel context compaction.')))
            return
          }
          if (pkt.type === 'task_finished') {
            const { id, project, projectName, title, sessionFile, elapsedMs, background } = pkt
            if (typeof id !== 'string' || !id || typeof project !== 'string' || typeof projectName !== 'string' ||
              typeof title !== 'string' || typeof sessionFile !== 'string' || !Number.isFinite(elapsedMs) || typeof background !== 'boolean') return
            const seen = seenCompletions.current
            if (seen.has(id)) return
            seen.add(id)
            if (seen.size > 64) seen.delete(seen.values().next().value!)
            setCompletions(prev => [{ id, project, projectName, title, sessionFile, elapsedMs, background }, ...prev].slice(0, 4))
            if (background) {
              const cleanName = projectName.replace(/[\x00-\x1f\x7f]/g, ' ').trim().slice(0, 120)
              const cleanTitle = title.replace(/[\x00-\x1f\x7f]/g, ' ').trim().slice(0, 160)
              window.pixDesktop?.notifyCompletion?.({
                id,
                project,
                sessionFile,
                projectName: cleanName,
                title: cleanTitle,
                elapsedMs: Math.max(0, Math.round(elapsedMs)),
              })
            }
            return
          }
          const view = switching.current
          if (typeof pkt.view === 'number' && pkt.view !== view) return
          if (pkt.type === 'queue_error') { pendingQueue.current = null; showToast(pkt.text); return }
          if (pkt.type === 'boost_state') {
            setBoost({ enabled: pkt.enabled === true, supported: pkt.supported === true })
            if (pkt.error) showToast(tr('当前模型无法使用 Boost。'))
            return
          }
          if (pkt.type === 'model_unavailable') { showToast(tr('该模型当前不可用。')); return }
          if (pkt.type === 'prompt_sent' || pkt.type === 'prompt_error') {
            const pending = pendingScreenshot.current
            if (pending && pending.id === pkt.client_id) {
              pendingScreenshot.current = null
              if (pkt.type === 'prompt_error') {
                setMessages(prev => prev.filter(message => message.id !== pending.id))
                setDraft(prev => prev && pending.text ? pending.text + '\n\n' + prev : prev || pending.text)
                setScreenshots(prev => [...pending.screenshots, ...prev].slice(0, MAX_SCREENSHOT_ATTACHMENTS))
                setAttachments(prev => [...pending.attachments, ...prev].slice(0, MAX_ATTACHMENTS))
              }
            }
            const pendingText = pendingTextPrompts.current.get(pkt.client_id)
            pendingTextPrompts.current.delete(pkt.client_id)
            if (pendingText !== undefined && pkt.type === 'prompt_error' && ['compact_busy', 'session_mismatch', 'pi_updating', 'rpc_offline'].includes(pkt.code)) {
              setMessages(prev => prev.filter(message => message.id !== pkt.client_id))
              setDraft(prev => prev ? `${pendingText}\n\n${prev}` : pendingText)
            }
            if (pkt.type === 'prompt_error') showToast(pkt.code === 'session_mismatch'
              ? tr('会话已切换，消息未发送。请重新选择原对话再试。', 'Session changed. Message not sent. Reopen the original chat and retry.')
              : pkt.code === 'pi_updating'
              ? tr('正在切换 Pi CLI 版本，消息未发送，请稍后再试。', 'Pi CLI is switching versions. Your message was not sent; try again shortly.')
              : pkt.code === 'compact_busy'
              ? tr('上下文压缩中，请稍后发送。', 'Context compaction is running. Try sending again after it finishes.')
              : tr(pkt.code === 'invalid_screenshot' ? '截图格式或大小不受支持。' : '消息未发送，请重试。'))
            return
          }
          if(pkt.type==='queue'||pkt.type==='remote_prompt'){
            if(pkt.items)setQueue(normalizeQueueItems(pkt.items))
            const queued = pendingQueue.current
            if (queued && pkt.accepted === queued.text) {
              pendingQueue.current = null
              setDraft(prev => prev === queued.text ? '' : prev)
              setAttachments(prev => prev.filter(item => !queued.files.includes(item)))
              setScreenshots(prev => prev.filter(item => !queued.shots.includes(item)))
              showToast(tr('✓ 任务已加入排期队列 ({n}/{max})').replace('{n}', String(pkt.items?.length ?? 1)).replace('{max}', '6'))
            }
            if (pkt.recalled && typeof pkt.recalled === 'object') {
              const rText = String(pkt.recalled.text || '')
              if (rText) setDraft(prev => prev ? `${prev}\n\n${rText}` : rText)
              const rAtts = Array.isArray(pkt.recalled.attachments)
                ? pkt.recalled.attachments.map((a: any) => String(a?.path || '')).filter(Boolean)
                : []
              if (rAtts.length) {
                void inspectLocalFiles(rAtts, currentModelRef.current)
                  .then(res => { if (alive && view === switching.current) mergeAttachments(res.items, res.warnings) })
                  .catch(() => {})
              }
              const rImgs = Array.isArray(pkt.recalled.images) ? pkt.recalled.images : []
              if (rImgs.length) {
                setScreenshots(prev => [
                  ...prev,
                  ...rImgs.filter((img: any) => img?.data).map((img: any) => ({
                    mimeType: 'image/png' as const,
                    data: String(img.data),
                    width: Number(img.width || 1),
                    height: Number(img.height || 1),
                  })),
                ].slice(0, MAX_SCREENSHOT_ATTACHMENTS))
              }
            }
            if (pkt.started !== undefined) {
              const sText = String(pkt.started || '')
              const sAtts = Array.isArray(pkt.startedAttachments) ? pkt.startedAttachments : []
              const sImgs = Array.isArray(pkt.startedImages) ? pkt.startedImages : []
              const fileTags = sAtts.filter((a: any) => !a?.is_image).map((a: any) => '📎 ' + String(a?.name || a?.path || ''))
              const displayText = [sText, ...fileTags].filter(Boolean).join('\n')
              const previews = [
                ...sImgs.map((img: any) => String(img?.data || '')).filter(Boolean),
                ...sAtts.filter((a: any) => a?.is_image && a?.preview_url).map((a: any) => String(a.preview_url)),
              ]
              if (displayText || previews.length) {
                setMessages(prev => view === switching.current ? announceLiveUser(prev, {
                  role: 'user', text: displayText, id: crypto.randomUUID(), at: Date.now(),
                  steering: pkt.steering === true,
                  ...(previews.length ? { imagePreviews: previews } : {}),
                }) : prev)
              }
            }
            return
          }
          if (pkt.type === 'rpc_offline') {
            setConnected(false)
            pendingQueue.current = null
            setConnPhase('offline')
            setStreaming(false)
            setFinishing(false)
            setStopping(false)
            setCompactRequests(prev => { const next = new Map(prev); next.delete(normDraftPath(activeSessionFileRef.current)); return next })
          }
          if (pkt.type === 'plugin_draft') {
            const text = String(pkt.text || '').trim()
            if (text && pkt.sessionFile && pkt.sessionFile === activeSessionFileRef.current &&
                window.confirm(String(pkt.plugin) + tr(' 请求将以下引用追加到当前草稿（不会自动发送）：',
                  ' wants to append this citation to your draft (not sent automatically):') + '\n\n' + text)) {
              setDraft(prev => prev ? prev + '\n\n' + text : text)
            }
            return
          }
          if (pkt.type === 'system_notice' || pkt.type === 'rpc_offline') {
            setMessages(prev => [...prev, { id: crypto.randomUUID(), role: 'notice', text: String(pkt.text || '') }])
            return
          }
          if (pkt.type === 'connected') {
            if (pkt.ok && expectedSession.current && (requireOpenedFile.current || pkt.sessionFile) &&
                normDraftPath(String(pkt.sessionFile || '')) !== normDraftPath(expectedSession.current)) {
              setConnected(false)
              setConnPhase('failed')
              showToast(tr('Pi 未打开所选会话，消息未发送。', 'Pi did not open the selected chat. Nothing was sent.'))
              return
            }
            setConnected(!!pkt.ok)
            setStreaming(!!pkt.ok && (!!pkt.running || pkt.finishing === true))
            setFinishing(!!pkt.ok && pkt.finishing === true)
            setQueue(normalizeQueueItems(pkt.queue))
            setConnPhase(pkt.ok ? 'ok' : 'failed')
            setStopping(false)
            if (pkt.ok) {
              if (disconnectedNotified) {
                disconnectedNotified = false
                showToast(tr('✓ 连接已自动恢复', 'Connection restored'))
              }
              const queuedCmd = pendingModelCmdRef.current
              if (queuedCmd) {
                pendingModelCmdRef.current = null
                wsSend(queuedCmd)
              }
            } else if (pkt.error) {
              showToast(pkt.error)
            }
            if (pkt.ok && pkt.sessionFile) {
              const file = String(pkt.sessionFile)
              activeSessionFileRef.current = file
              setActiveSessionFile(file)
              if (isReconnect) void loadHistoryTail(view, file)
            }
            return
          }
          if (pkt.type !== 'pi_event') return
          const rec = pkt.event || {}
          const et = rec.type
          if (et === 'extension_ui_request') {
            if (['select','confirm','input','editor'].includes(rec.method)) {
              setQuestions(q => [...q,rec]);
              if (rec.timeout > 0) window.setTimeout(() => {
                if (alive && view === switching.current) setQuestions(q => q.filter(x => x.id !== rec.id))
              }, rec.timeout)
            } else if (rec.method === 'notify') showToast(String(rec.message || ''))
            return
          }

          if (et === 'response' && rec.success) {
            if (rec.command === 'get_state' && rec.data) {
              const row = rec.data.model
              setCurrentModel(row?.id ? { provider: row.provider || '', id: row.id, contextWindow: Number(row.contextWindow) || undefined } : null)
              if (typeof rec.data.thinkingLevel === 'string') setThinkingLevel(rec.data.thinkingLevel)
              if (rec.data.sessionFile && (!expectedSession.current ||
                  normDraftPath(rec.data.sessionFile) === normDraftPath(expectedSession.current))) {
                activeSessionFileRef.current = rec.data.sessionFile
                setActiveSessionFile(rec.data.sessionFile)
                activeDraftKeyRef.current = draftKeyFor('', rec.data.sessionFile)
              }
            } else if (rec.command === 'set_model' && rec.data?.id) {
              setCurrentModel({ provider: rec.data.provider || '', id: rec.data.id, contextWindow: Number(rec.data.contextWindow) || undefined })
            } else if (rec.command === 'get_available_models' && Array.isArray(rec.data?.models)) {
              setModels(rec.data.models.map((m: any) => ({ provider: String(m.provider || ''), id: String(m.id || ''), name: m.name, contextWindow: Number(m.contextWindow) || undefined })))
            } else if (rec.command === 'get_available_thinking_levels' && Array.isArray(rec.data?.levels)) {
              setThinkingLevels(rec.data.levels)
            } else if (rec.command === 'get_session_stats' && rec.data) {
              const ctx = rec.data.contextUsage || {}
              const tok = rec.data.tokens || {}
              const rawCost = rec.data.cost && typeof rec.data.cost === 'object' ? rec.data.cost.total : rec.data.cost
              const cost = Number(rawCost || 0)
              // Server fills `costCurrency`/`costEstimated` when pi's catalog has no price
              // (custom/DSH models); keep the currency symbol and mark estimates with ≈.
              const currency = typeof rec.data.costCurrency === 'string' && rec.data.costCurrency ? rec.data.costCurrency : '$'
              const approx = rec.data.costEstimated === true && cost > 0 ? '≈' : ''
              setStats({
                ctxTokens: Number(ctx.tokens || 0),
                ctxWindow: Number(ctx.contextWindow || 0),
                totalTokens: Number(tok.total || tok.totalTokens || 0),
                costDisplay: `${approx}${currency}${cost.toFixed(4)}`,
              })
              // Evaluate context hints only from a valid stats reply for the current view.
              // The reply carries the fresh ctxTokens/ctxWindow pair (unlike message_end
              // usage, which is a single-call replay estimate).
              const ctxTokens = Number(ctx.tokens || 0)
              const ctxWindow = Number(ctx.contextWindow || 0)
              // Bind the hint to the session file confirmed for THIS view at generation
              // time; the dismiss callback reuses this key instead of re-reading state.
              const sessionKey = (view === switching.current ? activeSessionFileRef.current : '') || ''
              // Never evaluate while a turn is streaming (e.g. a queued task auto-started
              // right after settle): a stale reply must not resurrect a dismissed hint.
              if (Number.isFinite(ctxTokens) && Number.isFinite(ctxWindow) &&
                  ctxTokens >= 0 && ctxWindow > 0 && !streamingRef.current &&
                  !lastCompactions.some(job => job.status === 'running' && normDraftPath(job.sessionFile) === normDraftPath(sessionKey))) {
                const ratio = ctxTokens / ctxWindow
                const seen = (variant: string) => hintDismissedRef.current.has(`${sessionKey}::${variant}`)
                let next: (ContextHint & { sessionKey: string }) | null = null
                if (ratio >= CONTEXT_HINT_THRESHOLDS.compact && !seen('compact')) {
                  next = { variant: 'compact', ratio, tokens: ctxTokens, sessionKey }
                } else if ((ctxTokens >= CONTEXT_HINT_THRESHOLDS.newSessionTokens ||
                            ratio >= CONTEXT_HINT_THRESHOLDS.newSession) && !seen('new-session')) {
                  next = { variant: 'new-session', ratio, tokens: ctxTokens, sessionKey }
                }
                setContextHint(next)
              }
            }
            return
          }

          if (et === 'response' && !rec.success) {
            if (rec.command === 'abort') setStopping(false)
            if (rec.command === 'get_available_thinking_levels') { setThinkingLevels([]); return }
            if (rec.command === 'set_model' || rec.command === 'set_thinking_level') { showToast(tr('该模型或思考级别当前不可用。')); return }
            if (rec.command === 'compact') return  // The session-scoped job carries the failure.
            setMessages(prev => [...prev, { id: crypto.randomUUID(), role: 'notice', text: String(rec.error || 'Pi 请求失败') }])
            return
          }
          if (et === 'agent_start') {
            setStreaming(true)
            setFinishing(false)
            setStopping(false)
            // A queued task may auto-start right after settle; any hint must go away
            // and must not reappear from a stale stats reply while this turn runs.
            setContextHint(null)
          } else if (et === 'agent_end') {
            setFinishing(rec.willRetry !== true)
          } else if (et === 'auto_retry_end' && rec.success === false) {
            setFinishing(true)
          } else if (et === 'message_start' || et === 'message_update' || et === 'tool_execution_start' || et === 'auto_retry_start') {
            // More work can follow a seemingly terminal answer (extensions, retries, etc.).
            setFinishing(false)
          } else if (et === 'message_end' && rec.message?.role === 'assistant') {
            const { usage, stopReason, content } = rec.message
            if (usage) {
              const msgCtx = Number(usage.input || 0) + Number(usage.output || 0) + Number(usage.cacheRead || 0) + Number(usage.cacheWrite || 0)
              if (msgCtx > 0) setStats(prev => ({ ...prev, ctxTokens: msgCtx }))
            }
            const parts = assistantParts(content)
            if (!rec.message.pixGuidedInterim && stopReason !== 'aborted' && assistantError(rec.message) === undefined && !isIntermediate(stopReason, parts) &&
              parts.some(part => part.kind === 'text' && part.text.trim())) setFinishing(true)
          }
          setMessages(prev => view === switching.current ? liveMessages(prev, rec) : prev)
          if (et === 'agent_settled') {
            setStreaming(false)
            setFinishing(false)
            setStopping(false)
            void loadHistoryTail(view, activeSessionFileRef.current)
            refreshProjects().catch(() => {})
          }
          }
        }

        const probeAndRecoverWs = (force = false) => {
          if (!alive) return
          const now = Date.now()
          if (!force && now - lastProbeAt < 1200) return
          lastProbeAt = now
          const ws = wsRef.current
          if (!ws || ws.readyState === WebSocket.CLOSED || ws.readyState === WebSocket.CLOSING) {
            openSocket(true)
            return
          }
          if (ws.readyState === WebSocket.CONNECTING) {
            if (now - connectingSince > 12000) openSocket(true)
            return
          }
          // Socket claims OPEN: verify end-to-end liveness (catches post-sleep half-open sockets)
          if (pingTimer !== null) return
          try {
            ws.send(JSON.stringify({ type: 'ping', ts: now }))
          } catch {
            openSocket(true)
            return
          }
          // The server answers pings from a dedicated reader, so a slow connect no longer
          // forces a reconnect (which used to detach a live session mid-turn).
          pingTimer = window.setTimeout(() => {
            pingTimer = null
            if (alive && wsRef.current === ws) {
              openSocket(true)
            }
          }, 8000)
        }

        recoverWsRef.current = () => probeAndRecoverWs(true)
        const onVisible = () => { if (document.visibilityState === 'visible') { probeAndRecoverWs(false); void reconcileRuntimePlugins() } }
        const onWakeEvent = () => probeAndRecoverWs(false)
        document.addEventListener('visibilitychange', onVisible)
        window.addEventListener('focus', onWakeEvent)
        window.addEventListener('online', onWakeEvent)
        const stuckWatchdog = window.setInterval(() => {
          if (!alive || document.visibilityState !== 'visible') return
          if (connPhaseRef.current === 'connecting' || connPhaseRef.current === 'offline') {
            probeAndRecoverWs(false)
          }
        }, 8000)
        ;(window as any).__pixWsCleanup = () => {
          clearTimers()
          window.clearInterval(stuckWatchdog)
          document.removeEventListener('visibilitychange', onVisible)
          window.removeEventListener('focus', onWakeEvent)
          window.removeEventListener('online', onWakeEvent)
          recoverWsRef.current = null
        }

        openSocket(false)

        window.pixDesktop?.notifyReady?.()
        if (switching.current !== 0) return
        pendingConnection.current = { view: 0, project: initPath, sessionFile: firstSess, startEmpty: !firstSess }
        flushConnection()
        if (firstSess) void loadHistoryTail(0, firstSess)
      } catch (err: any) {
        if (alive) showToast(`初始化失败: ${err.message}`)
      }
    })()

    return () => {
      alive = false
      if (piTimer !== null) window.clearTimeout(piTimer)
      ;(window as any).__pixWsCleanup?.()
      wsRef.current?.close()
      wsRef.current = null
    }
  }, [openRightTab, refreshProjects, showToast, restoreDraftFor, flushConnection, wsSend, loadHistoryTail])

  useEffect(() => {
    if (!activeProject || activeProject === '__projectless__') {
      setGitBranch('')
      return
    }
    let alive = true
    apiGet<{ is_git: boolean; branch: string }>(
      `/api/project/git?path=${encodeURIComponent(activeProject)}`
    )
      .then(res => { if (alive && conversationKey === switching.current) setGitBranch(res.is_git ? res.branch || '' : '') })
      .catch(() => { if (alive && conversationKey === switching.current) setGitBranch('') })
    return () => { alive = false }
  }, [activeProject, conversationKey])

  // The Git window (a separate BrowserWindow) announces commits/pushes/branch switches;
  // refresh the project list and the composer's branch label without a reload.
  useEffect(() => {
    if (typeof BroadcastChannel === 'undefined') return
    const channel = new BroadcastChannel('pix-git')
    const onMessage = () => {
      void refreshProjects().catch(() => {})
      if (activeProject && activeProject !== '__projectless__') {
        void apiGet<{ is_git: boolean; branch: string }>(
          `/api/project/git?path=${encodeURIComponent(activeProject)}`
        )
          .then(res => setGitBranch(res.is_git ? res.branch || '' : ''))
          .catch(() => {})
      }
    }
    channel.addEventListener('message', onMessage)
    return () => channel.close()
  }, [activeProject, refreshProjects])

  const loadEarlierMessages = useCallback(async () => {
    const view = switching.current
    const file = activeSessionFileRef.current
    const before = historyCursor.current.before
    if (!file || !before || earlierLoad.current) return
    earlierLoad.current = true
    const current = () => view === switching.current && normDraftPath(file) === normDraftPath(activeSessionFileRef.current)
    setLoadingEarlier(true)
    try {
      const page = await fetchHistoryPage(file, before)
      if (!current()) return
      if (page.invalid_cursor) {
        historyCursor.current = { before: '', paged: false }
        void loadHistoryTail(view, file)
        return
      }
      const earlier = normalizeHistoryMessages(page.messages || [])
      setMessages(prev => current() ? prependHistoryPage(prev, earlier) : prev)
      historyCursor.current = { before: nextHistoryCursor(page), paged: true }
      setHistoryMore(Boolean(historyCursor.current.before))
    } catch {
      if (current()) showToast(tr('更早的对话加载失败，请重试。', 'Could not load earlier messages. Try again.'))
    } finally {
      if (current()) { earlierLoad.current = false; setLoadingEarlier(false) }
    }
  }, [loadHistoryTail, showToast])

  const mergeAttachments = useCallback((incoming: AttachedFile[], warnings: string[] = []) => {
    for (const w of warnings) showToast(w)
    if (!incoming.length) return
    setAttachments(prev => {
      const seen = new Set(prev.map(a => a.path.toLowerCase()))
      const next = [...prev]
      for (const item of incoming) {
        const key = item.path.toLowerCase()
        if (seen.has(key)) continue
        if (next.length >= MAX_ATTACHMENTS) {
          showToast(tr('附件数量已达上限', 'Maximum attachments reached') + ' (' + MAX_ATTACHMENTS + ')')
          break
        }
        seen.add(key)
        next.push(item)
      }
      return next
    })
  }, [showToast])

  const handleAttachPaths = useCallback((paths: string[]) => {
    if (!paths.length || conversationKey !== switching.current) return
    void inspectLocalFiles(paths, currentModel)
      .then(res => { if (conversationKey === switching.current) mergeAttachments(res.items, res.warnings) })
      .catch(err => { if (conversationKey === switching.current) showToast(err instanceof Error ? err.message : String(err)) })
  }, [conversationKey, currentModel, mergeAttachments, showToast])

  const handleAttachFiles = useCallback((files: File[]) => {
    if (!files.length || conversationKey !== switching.current) return
    void Promise.allSettled(files.slice(0, MAX_ATTACHMENTS).map(file => uploadBrowserFile(file, currentModel)))
      .then(results => {
        if (conversationKey !== switching.current) return
        const ok: AttachedFile[] = []
        const warns: string[] = []
        for (const r of results) {
          if (r.status === 'fulfilled') ok.push(r.value)
          else warns.push(r.reason instanceof Error ? r.reason.message : String(r.reason))
        }
        mergeAttachments(ok, warns)
      })
  }, [conversationKey, currentModel, mergeAttachments])

  const sendPrompt = useCallback(
    (explicitText?: string) => {
      const text = (explicitText ?? draft).trim()
      const selected = explicitText === undefined ? screenshots : []
      const selectedFiles = explicitText === undefined ? attachments : []
      if (conversationKey !== switching.current || pendingQueue.current || (!text && !selected.length && !selectedFiles.length)) return
      if (!connected || wsRef.current?.readyState !== WebSocket.OPEN) { showToast('Pi 尚未连接，消息未发送'); return }
      if (compacting) { showToast(tr('上下文压缩中，请稍后发送。', 'Context compaction is running. Try sending again after it finishes.')); return }
      if ((selected.length || selectedFiles.length) && pendingScreenshot.current) return
      if ((selected.length || selectedFiles.length) && /^\/remember(?:\s|$)/i.test(text)) {
        showToast(tr('请先移除截图，再执行记忆命令。'))
        return
      }
      const id = crypto.randomUUID()
      const fileLines = selectedFiles.filter(f => !f.is_image).map(f => '📎 ' + f.name)
      const displayText = [text, ...fileLines].filter(Boolean).join('\n')
      const previews = [
        ...selected.map(image => image.data),
        ...selectedFiles.filter(f => f.is_image && f.preview_url).map(f => f.preview_url!),
      ]
      const message: ChatMessage = {
        id, role: 'user', text: displayText, at: Date.now(), steering: streamingRef.current,
        imagePreviews: previews.length ? previews : undefined,
      }
      if (explicitText === undefined) {
        setDraft('')
        setScreenshots([])
        setAttachments([])
        if (activeDraftKeyRef.current) persistDraftNow(activeDraftKeyRef.current, '', [], [])
      }
      if (selected.length || selectedFiles.length) {
        pendingScreenshot.current = { id, text, screenshots: selected, attachments: selectedFiles }
      } else {
        const pending = pendingTextPrompts.current
        pending.set(id, text)
        if (pending.size > 16) pending.delete(pending.keys().next().value!)
      }
      setMessages(prev => [...prev, message])
      wsSend({
        type: 'prompt',
        text,
        ...(selected.length ? { images: toPromptImages(selected) } : {}),
        ...(selectedFiles.length ? { attachments: selectedFiles.map(f => f.path) } : {}),
        client_id: id,
      })
    },
    [connected, compacting, conversationKey, draft, screenshots, attachments, wsSend, showToast]
  )

  async function toggleTheme() {
    const next = theme === 'dark' ? 'light' : 'dark'
    try { setTheme((await apiPost<{ theme: 'dark' | 'light' }>('/api/settings', { theme: next })).theme) }
    catch { showToast(tr('无法保存主题，请重试。')) }
  }

  async function cycleCodemode() {
    const order: ('off' | 'on' | 'only')[] = ['off', 'on', 'only']
    const next = order[(order.indexOf(codemode) + 1) % order.length]
    setCodemode(next)
    await apiPost('/api/settings', { codemode: next }).catch(() => {})
    showToast(`PTC (codemode) 已切换为 ${next}（新对话生效）`)
  }

  const currentProjectObj = useMemo(
    () => projects.find((p) => p.path === activeProject),
    [projects, activeProject]
  )
  const currentSessionObj = useMemo(
    () => currentProjectObj?.sessions.find((s) => s.file === activeSessionFile),
    [currentProjectObj, activeSessionFile]
  )

  // Client Compatibility SDK: plugins read the selected chat by id and send through the composer.
  const sessionBridgeListeners = useRef(new Set<() => void>()).current
  const sessionBridgeRef = useRef({ project: activeProject, title: '', streaming, model: currentModel?.id, provider: currentModel?.provider })
  sessionBridgeRef.current = { project: activeProject,
    title: currentProjectObj?.sessions?.find(s => s.file === activeSessionFileRef.current)?.title || '',
    streaming, model: currentModel?.id, provider: currentModel?.provider }
  useEffect(() => {
    bindDshHost({
      readSession: () => ({ ...sessionBridgeRef.current, sessionFile: activeSessionFileRef.current }),
      subscribeSession: listener => { sessionBridgeListeners.add(listener); return () => { sessionBridgeListeners.delete(listener) } },
      sendPrompt: text => { setPage('chat'); sendPrompt(text) },
      fillDraft: text => { setPage('chat'); setDraft(prev => prev ? prev + text : text.replace(/^\n+/, '')) },
    })
  }, [sessionBridgeListeners, sendPrompt])
  useEffect(() => { publishDshSession() }, [activeSessionFile, activeProject, streaming, currentModel, messages])

  const slotProps = useMemo(
    () => ({
      session: {
        project: activeProject,
        projectName: currentProjectObj?.name || '通用对话',
        sessionFile: activeSessionFile,
        model: currentModel?.id || '',
        provider: currentModel?.provider || '',
        ctxTokens: stats.ctxTokens,
        ctxWindow: stats.ctxWindow,
        totalTokens: stats.totalTokens,
        costDisplay: stats.costDisplay,
        streaming,
        messages: messages.map(message => {
          if ((message.role !== 'user' && message.role !== 'notice') || !message.imagePreviews) return message
          const { imagePreviews: _images, ...text } = message
          return text
        }),
      },
      workspace: { projects, activeProject },
      remote: {
        fillComposer: (text: string) => {
          setPage('chat')
          setDraft(text)
        },
        sendPrompt: (text: string) => {
          setPage('chat')
          sendPrompt(text)
        },
        sendCommand: async (cmd: string) => {
          wsSend({ type: cmd })
        },
        refreshSession: async () => {
          wsSend({ type: 'get_stats' })
        },
      },
    }),
    [activeProject, activeSessionFile, currentModel, currentProjectObj, messages, projects, sendPrompt, stats, streaming, wsSend]
  )

  async function showInfo(cmd: string) {
    const n = ++infoRequest.current
    const title = cmd === 'workers' ? 'SuperAgent · 最近 Worker 记录（只读）' : cmd === 'scheduled' ? '定时任务 · 已保存的计划' : cmd === 'skills' ? '拓展中心 · 已安装技能' : '检查 Pi CLI 更新'
    setInfo({title, body:'正在读取'})
    let body = ''
    try {
      if (cmd === 'scheduled' || cmd === 'workers') {
        const r = await apiGet<{tasks:{name:string;status:string}[]}>(cmd === 'scheduled' ? '/api/scheduled' : '/api/workers/history')
        body = r.tasks.map(x => `${x.name} · ${x.status}`).join('\n') || '暂无本地记录。'
      } else {
        const r = await apiGet<{skills:{name:string;desc:string}[]}>('/api/skills')
        body = r.skills.map(x => `${x.name}　${x.desc || ''}`).join('\n') || '尚未安装个人技能。'
      }
    } catch { body = '读取失败，请检查本地服务。' }
    if (n === infoRequest.current) setInfo({title, body})
  }

  useEffect(() => {
    if (!connected) return
    const update = () => {
      if (conversationKey !== switching.current) return
      wsSend({ type: 'view', visible: page === 'chat' && document.visibilityState === 'visible' && document.hasFocus() })
    }
    update()
    window.addEventListener('focus', update)
    window.addEventListener('blur', update)
    document.addEventListener('visibilitychange', update)
    return () => {
      window.removeEventListener('focus', update)
      window.removeEventListener('blur', update)
      document.removeEventListener('visibilitychange', update)
    }
  }, [connected, page, wsSend, conversationKey, activeSessionFile])

  async function savePixSettings(patch: { skills_mode: string }) {
    const state = await apiPost<Pick<BootstrapData, 'codemode' | 'skills_mode' | 'mcp_enabled'>>('/api/settings', patch)
    setCodemode(state.codemode)
    setSkillsMode(state.skills_mode)
    setMcpEnabled(state.mcp_enabled)
    showToast(tr('已保存；新对话生效。', 'Saved. Applies to new chats.'))
  }

  async function cycleSkillsMode() {
    const prev = normalizeSkillsMode(skillsMode)
    const next = nextSkillsMode(prev)
    setSkillsMode(next)
    try {
      const state = await apiPost<Pick<BootstrapData, 'codemode' | 'skills_mode' | 'mcp_enabled'>>('/api/settings', { skills_mode: next })
      setCodemode(state.codemode)
      setSkillsMode(state.skills_mode)
      setMcpEnabled(state.mcp_enabled)
      const label = state.skills_mode === 'auto'
        ? tr('自动启用', 'Auto')
        : state.skills_mode === 'ask'
          ? tr('自选', 'Ask')
          : tr('已关闭', 'Off')
      showToast(tr(`Skills 已切换为「${label}」，下次连接时生效；当前对话保持不变`, `Skills set to ${label} (applies on next connection)`))
    } catch {
      setSkillsMode(prev)
      showToast(tr('保存技能设置失败', 'Failed to save skills setting'))
    }
  }

  function openSettings(s: typeof section) { setSection(s); setPage('settings') }
  async function addProject(path: string) {
    const res = await apiPost<{ projects: ProjectInfo[] }>('/api/projects', { path })
    setProjects(res.projects || [])
    await connectSession(path, '', true)
    showToast(tr('已打开工程目录'))
  }

  function updateAdvanced(state: AdvancedSettings) {
    setCodemode(state.codemode)
    setMcpEnabled(state.mcp_enabled)
    setSuperagentEnabled(state.superagent_enabled)
  }

  async function renameSessionFile(file: string, curTitle: string) {
    const next = window.prompt(tr('输入新的对话名称：', 'Enter a new chat title:'), curTitle)
    if (!next || !next.trim()) return
    try {
      await apiPost('/api/session/rename', { file, title: next.trim() })
      await refreshProjects()
      showToast(tr('已重命名对话。', 'Chat renamed.'))
    } catch { showToast(tr('重命名失败。', 'Rename failed.')) }
  }

  async function forkSessionFile(file: string, entryId?: string) {
    if (!file) { showToast(tr('当前会话尚未保存，发送一条消息后再分叉。', 'Save at least one turn before forking.')); return }
    if (forkPending.current) return
    const view = switching.current
    const project = projects.find(p => p.sessions?.some(s => normDraftPath(s.file) === normDraftPath(file)))?.path || activeProject
    forkPending.current = true
    setForking(true)
    try {
      const res = await apiPost<{ file: string; text?: string; attachments?: string[]; omitted_images?: number }>(
        '/api/session/fork', { file, ...(entryId ? { entry_id: entryId } : {}) })
      if (!res.file) throw new Error(tr('分叉失败。', 'Fork failed.'))
      const paths = Array.isArray(res.attachments) ? res.attachments.slice(0, MAX_ATTACHMENTS) : []
      const inspected = paths.length ? await inspectLocalFiles(paths, null).catch(() => ({ items: [], warnings: [] })) : { items: [], warnings: [] }
      const saved = new Set(inspected.items.map(item => normDraftPath(item.path)))
      const missing = paths.filter(path => !saved.has(normDraftPath(path)))
      const text = [res.text || '', ...missing.map(path => `📎 ${path}`)].filter(Boolean).join('\n')
      if (text || inspected.items.length) {
        // Do not clear the active chat's pending draft-save timer to stage a different chat.
        const key = draftKeyFor(project, res.file)
        draftsCacheRef.current[key] = { text, attachments: inspected.items, screenshots: [] }
        void apiPost('/api/drafts', { key, text, attachments: inspected.items }).catch(() => {})
      }
      void refreshProjects().catch(() => {})
      if (view !== switching.current) return
      await connectSession(project, res.file, false, true)
      const skipped = (res.omitted_images || 0) + missing.length
      showToast(skipped ? tr('已打开新对话；部分附件无法恢复。', 'New chat opened; some attachments could not be restored.')
        : entryId ? tr('已从该消息分叉。', 'Forked from this message.') : tr('已复制整个对话。', 'Cloned the whole chat.'))
    } catch (err) {
      if (view === switching.current) showToast(err instanceof Error ? err.message : tr('分叉失败。', 'Fork failed.'))
    } finally {
      forkPending.current = false
      setForking(false)
    }
  }

  async function exportSessionFile(file: string) {
    if (!file) { showToast(tr('当前会话为空，暂无可导出内容。', 'Nothing to export yet.')); return }
    try {
      const res = await apiPost<{ ok: boolean; filename: string; markdown: string }>('/api/session/export', { file })
      const blob = new Blob([res.markdown || ''], { type: 'text/markdown;charset=utf-8' })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = res.filename || 'chat.md'
      a.click()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
      showToast(tr(`已导出 ${res.filename}`, `Exported ${res.filename}`))
    } catch { showToast(tr('导出失败。', 'Export failed.')) }
  }

  async function chatsChanged(action: string, files: string[], removedProject?: string) {
    const permanent = action === 'purgeProject' || action === 'purge'
    const affected = new Set(files.map(normDraftPath).filter(Boolean))
    const removed = normDraftPath(removedProject || '')
    const project = activeProjectRef.current
    const lostProject = !!removed && normDraftPath(project) === removed
    const lostChat = (permanent || action === 'archive' || action === 'trash')
      && affected.has(normDraftPath(activeSessionFileRef.current))

    // Discard only purged file drafts. A project's unsent new-chat draft is
    // independent. Never re-save a purged draft from connectSession or pagehide.
    if (permanent) {
      for (const key of affected) delete draftsCacheRef.current[key]
      if (affected.has(activeDraftKeyRef.current)) {
        if (draftTimerRef.current) window.clearTimeout(draftTimerRef.current)
        draftTimerRef.current = null
        activeDraftKeyRef.current = ''
      }
    }
    if (permanent || action === 'trash' || action === 'archive') {
      setCompletions(prev => prev.filter(card => !affected.has(normDraftPath(card.sessionFile))
        && (!removed || normDraftPath(card.project) !== removed)))
    }
    // Read the live selection and switch before waiting for the sidebar refresh.
    if (lostProject || lostChat) await connectSession(lostProject ? '__projectless__' : project, '', true)
    await refreshProjects()
  }

  async function updateSessionFlag(file: string, action: SessionFlagAction) {
    try {
      const result = await setSessionFlag(file, action)
      if (!result.ok || result.skipped || !result.files.length) {
        showToast(tr('未能更新标记，请刷新后重试。', 'Could not update chat. Refresh and retry.'))
      }
      await refreshProjects()
    } catch (err) {
      showToast(`${tr('更新标记失败', 'Could not update chat')}: ${err instanceof Error ? err.message : String(err)}`)
    }
  }

  async function archiveSessionFile(file: string, archived = true) {
    if (!file) return
    try {
      await apiPost('/api/session/archive', { file, archived })
      await chatsChanged(archived ? 'archive' : 'unarchive', [file])
      showToast(archived ? tr('已归档对话。', 'Chat archived.') : tr('已取消归档。', 'Chat unarchived.'))
    } catch { showToast(tr('归档操作失败。', 'Archive action failed.')) }
  }

  async function deleteSessionFile(file: string) {
    if (!file) return false
    const finish = await confirmRemoval('chat', file)
    if (!finish) return false
    try {
      // Move off the doomed draft before the first network wait. A late refresh
      // must never switch away from another chat or overwrite new input.
      if (normDraftPath(file) === normDraftPath(activeSessionFileRef.current)) {
        await connectSession(activeProjectRef.current, '', true)
      }
      const result = await apiDelete<{ ok: boolean }>(`/api/session?file=${encodeURIComponent(file)}`)
      if (!result.ok) throw new Error(tr('无法移动该对话', 'Could not move this chat'))
      await chatsChanged('trash', [file]).then(
        () => showToast(tr('对话已移入回收站。', 'Chat moved to trash.')),
        () => showToast(tr('已移入回收站，但列表刷新失败。', 'Moved to trash, but refresh failed.')),
      )
      return true
    } catch (err) {
      showToast(`${tr('移入回收站失败', 'Move to trash failed')}: ${err instanceof Error ? err.message : String(err)}`)
      return false
    } finally { finish() }
  }

  async function removeProjectFromList(path: string) {
    const project = projects.find(p => p.path === path)
    const name = project?.name || path
    const zh = `从工程列表移除「${name}」？\n保留所有对话和工程文件。`
    const en = `Remove "${name}" from the project list?\nAll chats and project files will be kept.`
    if (!window.confirm(tr(zh, en))) return
    try {
      const res = await apiPost<{ ok: boolean; projects: ProjectInfo[] }>('/api/projects/remove', { path })
      setProjects(res.projects || [])
      await chatsChanged('removeProject', [], path).then(
        () => showToast(tr('已从列表移除，保留所有对话和文件。', 'Removed from list. All chats and files kept.')),
        () => showToast(tr('已从列表移除，但刷新失败。', 'Removed from list, but refresh failed.')),
      )
    } catch (err) {
      showToast(`${tr('移除失败', 'Remove failed')}: ${err instanceof Error ? err.message : String(err)}`)
    }
  }

  async function handleSlashCommand(rawCmd: string, arg: string): Promise<boolean> {
    const cmd = rawCmd.toLowerCase().trim()
    if (cmd === 'new' || cmd === 'clear') { void connectSession(activeProject, '', true); return true }
    if (cmd === 'quit' || cmd === 'exit') { window.pixDesktop?.quit?.(); return true }
    if (cmd === 'login') { openSettings('auth'); return true }
    if (cmd === 'providers' || cmd === 'endpoints') { openSettings('auth'); return true }
    if (cmd === 'models') { setPanel('models'); return true }
    if (cmd === 'pricing') { setPanel('pricing'); return true }
    if (cmd === 'skills') { setPanel('skills'); return true }
    if (cmd === 'mcp') { setPanel('mcp-tools'); return true }
    if (cmd === 'ssh' || cmd === 'remote' || cmd === 'remote-ssh') { setSshInitialSpec(arg ? `ssh ${arg.replace(/^ssh\s+/i, '')}` : ''); setPanel('remote-ssh'); return true }
    if (cmd === 'market' || cmd === 'plugin-market' || cmd === 'plugins' || cmd === 'dsh-context') { setPage('market'); return true }
    if (cmd === 'schedule' || cmd === 'scheduled' || cmd === 'automations') { setPage(prev => prev === 'scheduled' ? 'chat' : 'scheduled'); return true }
    if (cmd === 'sync-codex' || cmd === 'codex-sync') { setPanel('codex-sync'); return true }
    if (cmd === 'changelog') { setPanel('changelog'); return true }
    if (cmd === 'wizard' || cmd === 'setup') { setPanel('wizard'); return true }
    if (cmd === 'archived') { setPanel('archived'); return true }
    if (cmd === 'side-chat' || cmd === 'sidechat') { setSideChatOpen(v => !v); return true }
    if (cmd === 'archive') { if (activeSessionFile) await archiveSessionFile(activeSessionFile, true); return true }
    if (cmd === 'unarchive') { if (activeSessionFile) await archiveSessionFile(activeSessionFile, false); return true }
    if (cmd === 'fork') {
      if (activeSessionFile) setForkPicker(true)
      else showToast(tr('会话保存后才能按消息分叉。', 'Save the chat before forking from a message.'))
      return true
    }
    if (cmd === 'clone') { await forkSessionFile(activeSessionFile); return true }
    if (cmd === 'export') { await exportSessionFile(activeSessionFile); return true }
    if (cmd === 'compact') {
      requestCompaction()
      return true
    }
    if (cmd === 'name' && arg) {
      if (activeSessionFile) {
        await apiPost('/api/session/rename', { file: activeSessionFile, title: arg }).catch(() => {})
        await refreshProjects()
        showToast(tr('已重命名对话。', 'Chat renamed.'))
      }
      return true
    }
    if (cmd === 'copy') {
      const lastText = [...messages]
        .reverse()
        .map(m => m.role === 'assistant' && !m.intermediate
          ? m.parts.map(p => (p.kind === 'text' ? p.text : '')).filter(Boolean).join('\n').trim()
          : '')
        .find(Boolean)
      if (lastText) {
        await (window.pixDesktop?.writeClipboardText ? window.pixDesktop.writeClipboardText(lastText) : navigator.clipboard.writeText(lastText)).catch(() => {})
        showToast(tr('已复制最后一条回复。', 'Copied last reply.'))
      }
      return true
    }
    if (cmd === 'theme') {
      if (arg === 'dark' || arg === 'light') setTheme(arg)
      else await toggleTheme()
      return true
    }
    if (cmd === 'lang') {
      await toggleLanguage().catch(() => {})
      return true
    }
    if (cmd === 'model' && !arg) { openCommand('model-select'); return true }
    if (cmd === 'resume') { setFocusSearchKey(k => k + 1); return true }
    if (cmd === 'hotkeys' || cmd === 'shortcuts') {
      setInfo({
        title: tr('快捷键列表', 'Keyboard Shortcuts'),
        body: [
          'Ctrl+N  新建无工程对话',
          'Ctrl+O  打开工程目录',
          'Ctrl+M  选择模型与思考级别',
          'Ctrl+F  对话内查找 (F3 / Shift+F3)',
          'Ctrl+K  聚焦侧栏搜索',
          'Ctrl+B  显示 / 隐藏侧边栏',
          'Ctrl+L  登录与 API 密钥',
          'Ctrl+Alt+S  截屏并插入草稿',
          'Ctrl+Shift+T  切换深 / 浅主题',
          'Ctrl+Shift+L  切换中 / 英文',
          'Ctrl+Shift+H  Pix 更新日志',
        ].join('\n'),
      })
      return true
    }
    if (cmd === 'help' || cmd === 'commands' || cmd === '?') {
      setInfo({
        title: tr('斜杠命令帮助', 'Slash Commands'),
        body: tr(
          '在输入框键入 / 即可弹出命令与技能补全：\n/new  /compact  /model  /thinking  /fork  /export  /archive  /archived\n/sync-codex  /side-chat  /changelog  /wizard  /market  /skills  /mcp\n/theme  /lang  /remember <规则>  /hotkeys',
          'Type / in the input box for commands & skills:\n/new  /compact  /model  /thinking  /fork  /export  /archive  /archived\n/sync-codex  /side-chat  /changelog  /wizard  /market  /skills  /mcp\n/theme  /lang  /remember <rule>  /hotkeys',
        ),
      })
      return true
    }
    return false
  }

  function openCommand(cmd: string) {
    if (cmd === 'new') void connectSession('__projectless__', '', true)
    else if (cmd === 'choose-folder') void window.pixDesktop?.chooseFolder?.().then(path => path ? addProject(path) : undefined).catch(e => showToast(e.message))
    else if (cmd === 'quit') window.pixDesktop?.quit?.()
    else if (cmd === 'about') setInfo({ title: tr('关于 Pix-H', 'About Pix-H'), body: `Pix-H V${version} · Electron / React · Pi RPC` })
    else if (cmd === 'workstation') setWorkstation('open')
    else if (cmd === 'migration') setMigrationOpen(true)
    else if (cmd === 'releases') window.open('https://github.com/lorzenmei/pix-h/releases', '_blank', 'noopener,noreferrer')
    else if (cmd === 'reload') window.location.reload()
    else if (cmd === 'focus-search') { setSidebarCollapsed(false); setFocusSearchKey(k => k + 1) }
    else if (cmd === 'toggle-sidebar') setSidebarCollapsed(v => !v)
    else if (cmd === 'side-chat') setSideChatOpen(v => !v)
    else if (cmd === 'auth' || cmd === 'experts') openSettings(cmd)
    else if (cmd === 'market' || cmd === 'memory' || cmd === 'workers') setPage(cmd)
    else if (cmd === 'model-select') {
      setPage('chat')
      void composerPrefs.refresh().catch(() => {})
      requestAnimationFrame(() => setPickerRequest(n => n + 1))
    }
    else if (cmd === 'language') toggleLanguage().catch(e=>showToast(String(e)))
    else if (cmd === 'theme') void toggleTheme()
    else if (cmd === 'ptc') void cycleCodemode()
    else if (cmd === 'pi-update') setPiUpdatePanel({ manual: true })
    else if (isDesktopPanel(cmd)) {
      setPage(prev => prev === 'settings' ? 'chat' : prev)
      setPanel(cmd)
      return
    }
    setPanel(null)
  }
  const stripStatus: StatusIndicator = connPhase === 'connecting' ? 'connecting'
    : connPhase === 'failed' ? 'failed'
      : connPhase === 'offline' ? 'offline'
        : connPhase !== 'ok' || !connected ? 'disconnected'
          : stopping ? 'stopping'
            : compacting ? 'compacting'
              : streaming ? 'running'
                : 'idle'

  return (
    <>
    <DesktopTitleBar onCommand={openCommand} desktop={Boolean(window.pixDesktop)}/>
    <div className="app-shell">
      {workstation !== 'closed' && <WorkstationDialog minimized={workstation === 'minimized'}
        onMinimize={() => setWorkstation('minimized')} onRestore={() => setWorkstation('open')}
        onClose={() => setWorkstation('closed')} />}
      {migrationOpen && <MigrationDialog onClose={() => setMigrationOpen(false)} onToast={showToast}
        exportBusy={migrationDownload.busy} onExport={() => {
          setMigrationOpen(false)
          void migrationDownload.start()
        }}/>}
      {info && <PixDialog title={info.title} onClose={() => { infoRequest.current++; setInfo(null) }}><div className="dialog-body">{info.body}</div></PixDialog>}
      {forkPicker && <PixDialog title={tr('选择分叉消息', 'Choose a message to fork from')} onClose={() => setForkPicker(false)}>
        <div className="dialog-body fork-picker">
          <p>{tr('原对话不会被修改。选用户消息会带入草稿；选助手回复会保留该回复。',
            'The original chat stays unchanged. User messages become a draft; assistant replies are kept.')}</p>
          {messages.slice().reverse().flatMap(message => {
            if ((message.role !== 'user' && message.role !== 'assistant') || !message.checkpointId ||
                (message.role === 'assistant' && message.intermediate)) return []
            const text = message.role === 'assistant' ? message.parts.flatMap(part => part.kind === 'text' ? [part.text] : []).join(' ') : message.text
            const role = message.role === 'user' ? tr('用户', 'User') : tr('助手', 'Assistant')
            return [<button key={message.id} type="button" className="dsw-ghost-sm" disabled={forking}
              onClick={() => void forkSessionFile(activeSessionFile, message.checkpointId)}>
              {role} · {text.trim().slice(0, 130) || tr('无文本', 'No text')}
            </button>]
          })}
          {historyMore && <button type="button" className="dsw-ghost-sm" disabled={loadingEarlier} onClick={() => void loadEarlierMessages()}>
            {tr('加载更早对话', 'Load earlier messages')}
          </button>}
        </div>
      </PixDialog>}
      <Sidebar
        version={version}
        minimal={minimalUi}
        projects={projects} runningFiles={runningFiles}
        activeProject={activeProject}
        activeSessionFile={activeSessionFile}
        page={page}
        theme={theme}
        codemode={codemode}
        taskListView={taskListView}
        collapsed={sidebarCollapsed}
        focusSearchKey={focusSearchKey}
        pluginCount={plugins.filter((p) => p.enabled).length}
        onSelectSession={(proj, sf) => connectSession(proj, sf, false)}
        onNewChat={(proj) => connectSession(proj, '', true)}
        onAddProject={addProject}
        onToggleTaskListView={(next) => {
          setTaskListView(next)
          void apiPost('/api/settings', { task_list_view: next }).catch(() => {})
        }}
        onOpenArchived={() => setPanel('archived')}
        onOpenManager={setManagerRequest}
        onSessionFlag={updateSessionFlag}
        onRenameSession={(file, title) => void renameSessionFile(file, title)}
        onForkSession={file => void forkSessionFile(file)}
        onExportSession={file => void exportSessionFile(file)}
        onArchiveSession={file => void archiveSessionFile(file, true)}
        onUnarchiveSession={file => void archiveSessionFile(file, false)}
        onDeleteSession={file => void deleteSessionFile(file)}
        onRemoveProject={path => void removeProjectFromList(path)}
        archivedSessions={archivedSessions}
        onOpenMarket={() => setPage('market')}
        onOpenMemory={() => setPage('memory')}
        onOpenCredentials={() => openSettings('auth')}
        onScheduled={() => setPage('scheduled')}
        onWorkers={superagentEnabled || blueprintEnabled ? () => setPage('workers') : undefined}
        onSkills={() => setPanel('extensions')}
        onToggleTheme={toggleTheme}
        onCycleCodemode={cycleCodemode}
      />

      <Suspense fallback={null}>
      {typeof page !== 'string' ? <DshMainPanel panel={page}/> : page === 'workers' || page === 'blueprint' ? (
        <WorkerBoard projects={projects} active={activeProject} back={() => setPage('chat')}
          mode={page === 'blueprint' ? 'blueprint' : 'board'} blueprintEnabled={blueprintEnabled}
          initialBatch={page === 'blueprint' ? blueprintBatch : ''}
          sessionFile={activeSessionFile} onSession={(project, file) => {
            if (project === activeProject && normDraftPath(file) === normDraftPath(activeSessionFile)) {
              setPage('chat')
              return
            }
            const target = projects.find(p => p.path === project)?.sessions.find(s => normDraftPath(s.file) === normDraftPath(file))
            if (!target) return showToast(tr('关联对话不存在或已归档', 'Linked chat unavailable or archived'))
            void connectSession(project, target.file, false, true)
          }}/>
      ) : page === 'scheduled' ? (
        <ScheduledTasksPage projects={projects} models={modelOptions} onBack={() => setPage('chat')}
          onOpenSession={(proj, sf) => connectSession(proj || '__projectless__', sf, false)} onToast={showToast}/>
      ) : page === 'market' ? (
        <PluginMarketPage
          request={marketRequest}
          plugins={plugins}
          models={modelOptions}
          onBack={() => setPage('chat')}
          onPluginsChanged={refreshPlugins}
          onOpenRightTab={openRightTab}
          onNativeChanged={(id, enabled) => { if (id === 'pix-blueprint') setBlueprintEnabled(enabled) }}
          onConfigureNative={id => {
            if (id === 'pix-blueprint') { setBlueprintBatch(''); setPage('blueprint') }
            else if (isBridgePlugin(id)) setPanel(id === 'pix-phone-monitor' ? 'phone' : 'feishu')
            else if (id === 'pix-remote-ssh') { setSshInitialSpec(''); setPanel('remote-ssh') }
          }}
          onToast={showToast}
        />
      ) : page === 'memory' ? (
        <MemoryPage
          activeProject={activeProject}
          memoryEnabled={memoryEnabled}
          memoryGlobalDefault={memoryGlobalDefault}
          onMemoryEnabledChange={setMemoryEnabled}
          onMemoryGlobalDefaultChange={setMemoryGlobalDefault}
          onBack={() => setPage('chat')}
          onToast={showToast}
        />
      ) : null}
      {page === 'settings' && (
        <SettingsPage key={section} initial={section}
          models={models} disabledModels={disabledModels} onDisabledChange={setDisabledModels}
          preferences={composerPrefs}
          onBack={() => setPage('chat')}
          onCodex={() => { setPage('chat'); setPanel('codex-sync') }}
          onCatalogChange={(provider, ids) => setModels(previous => {
            if (!ids) return previous.filter(m => m.provider !== provider)
            const known = new Set(previous.filter(m => m.provider === provider).map(m => m.id))
            return [...previous, ...ids.filter(id => !known.has(id)).map(id => ({ provider, id }))]
          })}
          onDelegateExpert={(expert) => {
            setPage('chat')
            setDraft(`委派子代理任务 — 专家: ${expert}\n任务: (请补充具体任务描述)\n要求: 完成后给出结论。`)
          }}
          onToast={showToast}
        />
      )}
      </Suspense>
      {(page === 'chat' || page === 'settings') && (
        <ConversationView
          key={conversationKey}
          conversationKey={conversationKey}
          minimal={minimalUi}
          blueprintProject={blueprintEnabled && currentProjectObj?.kind === 'project' ? currentProjectObj : undefined}
          blueprintSession={activeSessionFile}
          onBlueprintBatch={id => { setBlueprintBatch(id); setPage('blueprint') }}
          project={activeProject}
          projectName={currentProjectObj?.name || '通用对话'}
          gitBranch={gitBranch}
          sessionTitle={currentSessionObj?.title || '新对话'}
          connected={connected}
          streaming={streaming}
          compacting={compacting}
          finishing={finishing}
          messages={messages}
          historyMore={historyMore}
          historyPhase={historyPhase}
          loadingEarlier={loadingEarlier}
          onRetryHistory={() => { setHistoryPhase('loading'); void loadHistoryTail(switching.current, activeSessionFileRef.current) }}
          onLoadEarlier={() => void loadEarlierMessages()}
          onForkFrom={activeSessionFile && !forking ? id => void forkSessionFile(activeSessionFile, id) : undefined}
          draft={draft}
          preferences={chatPreferences}
          screenshots={screenshots}
          attachments={attachments}
          captureEnabled={connected && page === 'chat' && panel === null && !info && !questions.length}
          onCapture={image => setScreenshots(prev => prev.length < MAX_SCREENSHOT_ATTACHMENTS ? [...prev, image] : prev)}
          onRemoveScreenshot={index => setScreenshots(prev => prev.filter((_, i) => i !== index))}
          onAttachPaths={handleAttachPaths}
          onAttachFiles={handleAttachFiles}
          onRemoveAttachment={index => setAttachments(prev => prev.filter((_, i) => i !== index))}
          onCaptureError={showToast}
          modelPicker={{
            models: modelOptions, currentModel, thinkingLevels, thinkingLevel,
            conversationKey, openRequest: pickerRequest,
            defaultModel: composerPrefs.defaultModel, secondaryDefaultModel: composerPrefs.secondaryDefaultModel,
            onSetDefaultModel: model => composerPrefs.save({ slot: 'primary', model }),
            onSetSecondaryDefaultModel: model => composerPrefs.save({ slot: 'secondary', model }),
            boost: connected && boost.supported ? { enabled: boost.enabled, onToggle: enabled => wsSend({ type: 'set_boost', enabled }) } : undefined,
            multimodalDefaults: composerPrefs.multimodalDefaults,
            asrProviders: composerPrefs.asrProviders,
            onVerifyAsr: composerPrefs.verifyAsr,
            onSetMultimodalDefault: (modality, change) => composerPrefs.save('model' in change
              ? { modality, model: change.model } : { modality, thinking: change.thinkingLevel }),
            onSelectModel: (provider, modelId) => {
              if (conversationKey !== switching.current) return
              if (compacting) { showToast(tr('请在上下文压缩完成后切换模型。', 'Wait until context compaction finishes to change models.')); return }
              const payload = { type: 'set_model', provider, modelId }
              if (wsRef.current?.readyState === WebSocket.OPEN && connected) {
                wsSend(payload)
              } else {
                pendingModelCmdRef.current = payload
                recoverWsRef.current?.()
                showToast(tr('正在重连后端，恢复后将自动切换模型', 'Reconnecting, will switch model once connected'))
              }
            },
            onSelectThinking: level => {
              if (conversationKey !== switching.current) return
              if (compacting) { showToast(tr('请在上下文压缩完成后切换思考级别。', 'Wait until context compaction finishes to change the thinking level.')); return }
              const payload = { type: 'set_thinking', level }
              if (wsRef.current?.readyState === WebSocket.OPEN && connected) {
                wsSend(payload)
              } else {
                pendingModelCmdRef.current = payload
                recoverWsRef.current?.()
                showToast(tr('正在重连后端，恢复后将自动切换思考级别', 'Reconnecting, will apply thinking level once connected'))
              }
            },
          }}
          contextRing={{
            usedTokens: stats.ctxTokens,
            contextWindow: resolveContextWindow(
              stats.ctxWindow,
              currentModel?.contextWindow ?? models.find(m => m.provider === currentModel?.provider && m.id === currentModel?.id)?.contextWindow,
              currentModel?.id
            ),
            canCompact,
            onCompact: requestCompaction,
          }}
          advisor={advisor?.settings}
          advisorSessionFile={advisor?.sessionAvailable ? activeSessionFile : ''}
          advisorOverridden={advisor?.overridden ?? false}
          onAdvisorOverride={(enabled: boolean) => changeAdvisor({}, enabled)}
          projects={projects}
          onAdvisorChange={changeAdvisor}
          skillsMode={normalizeSkillsMode(skillsMode)}
          onCycleSkillsMode={() => void cycleSkillsMode()}
          rightOpen={rightOpen}
          sideChatOpen={sideChatOpen}
          slotProps={slotProps}
          onDraftChange={text => { if (conversationKey === switching.current) setDraft(text) }}
          onSlashCommand={handleSlashCommand}
          onOpenMarket={() => setPage('market')} onOpenMemory={() => setPage('memory')}
          memoryEnabled={memoryEnabled}
          onOpenSubagent={(ids) => {
            setSubagentCandidateIds(ids)
            setRightTab(SUBAGENT_TAB_KEY)
            setRightOpen(true)
          }}
          queue={queue}
          onQueue={() => {
            if (!connected || !streaming || (!draft.trim() && !screenshots.length && !attachments.length) || queue.length >= 6) return
            if (pendingQueue.current || conversationKey !== switching.current || wsRef.current?.readyState !== WebSocket.OPEN) return
            const qText = draft
            // Keep the draft (including attachments) until this session accepts the queue entry.
            pendingQueue.current = { text: draft, files: attachments, shots: screenshots }
            const qAtts = attachments.map(f => ({ path: f.path, name: f.name, is_image: f.is_image, mime: f.mime, preview_url: f.preview_url }))
            const qImgs = screenshots.length ? toPromptImages(screenshots) : []
            wsSend({
              type: 'enqueue',
              text: qText,
              ...(qAtts.length ? { attachments: qAtts } : {}),
              ...(qImgs.length ? { images: qImgs } : {}),
            })
          }}
          onRemoveQueued={index => wsSend({ type: 'dequeue', index })}
          onSendQueuedNow={index => wsSend({ type: 'send_queued_now', index })}
          onEditQueued={(index, text) => wsSend({ type: 'edit_queue', index, text })}
          onRecallQueued={index => wsSend({ type: 'recall_queue', index })}
          onSetQueueEditing={active => { if (conversationKey === switching.current) setQueueEditing(active) }}
          onSend={() => sendPrompt()}
          onContinue={() => sendPrompt('请从中断的位置继续完成当前任务，不要重复已完成的步骤。')}
          onAbort={() => {
            if (conversationKey !== switching.current) return
            if (streaming) setStopping(true)
            wsSend({ type: 'abort' })
          }}
          onToggleRight={() => setRightOpen((v) => !v)}
          onToggleSideChat={() => setSideChatOpen((v) => !v)}
          onShelfChanged={() => {
            void refreshProjects()
            if (activeProject && activeProject !== '__projectless__') {
              apiGet<{ is_git: boolean; branch: string }>(`/api/project/git?path=${encodeURIComponent(activeProject)}`)
                .then(res => { if (conversationKey === switching.current) setGitBranch(res.is_git ? res.branch || '' : '') })
                .catch(() => {})
            }
          }}
          onToast={showToast}
        />
      )}

      {sideChatOpen && (
        <Suspense fallback={null}>
          <SideChatPanel
            project={activeProject}
            models={modelOptions}
            initialModel={currentModel}
            initialThinking={thinkingLevel}
            onClose={() => setSideChatOpen(false)}
            onToast={showToast}
          />
        </Suspense>
      )}

      <RightPanel
        open={rightOpen}
        activeTabKey={rightTab}
        slotProps={slotProps}
        subagentCandidateIds={subagentCandidateIds}
        onSelectTab={setRightTab}
        onClose={() => setRightOpen(false)}
        onOpenMarket={() => setPage('market')}
      />

      {/* 简约模式收起底部诊断栏；Pi CLI 有更新时仍显示，避免错过升级。 */}
      {(!minimalUi || piUpdateAvailable) && <StatusStrip connected={connected} busy={streaming} status={stripStatus} version={piVersion}
        piUpdate={piUpdateAvailable}
        bridgeRefreshKey={bridgeRefreshKey}
        onOpenPhone={() => openCommand('phone')}
        onOpenSsh={() => { setSshInitialSpec(''); setPanel('remote-ssh') }}
        onOpenPiUpdate={() => { setPiUpdatePanel({ manual: false }) }}
        onToast={showToast}/>}
      {panel && <PixDialog key={panel} title={tr(panelLabels[panel])} onClose={() => {
        if (panel === 'phone' || panel === 'feishu') setBridgeRefreshKey(k => k + 1)
        setPanel(null)
      }}>
        <Suspense fallback={<p className="dsw-muted">{tr('正在加载', 'Loading')}</p>}>
        {panel === 'desktop-settings' && <SettingsMenu open={openCommand} showWorkers={superagentEnabled || blueprintEnabled}/>}
        {panel === 'advanced' && (
          <AdvancedMenu
            sessionFile={activeSessionFile}
            constitutionEnabled={constitutionEnabled}
            onConstitutionChanged={setConstitutionEnabled}
            pluginOfferEnabled={pluginOfferEnabled}
            onPluginOfferChanged={setPluginOfferEnabled}
            minimalUi={minimalUi}
            onMinimalUiChanged={setMinimalUi}
            onToast={showToast}
            onSettingsChanged={updateAdvanced}
          />
        )}
        {panel === 'neural-flow' && <NeuralFlowPanel project={activeProject}/>}
        {(panel === 'extensions' || panel === 'skills') && <ExtensionCenter initialTab={panel === 'skills' ? 'skills' : 'mcp'}/>}
        {panel === 'chat-preferences' && <ConversationPreferences values={chatPreferences} onChange={setChatPreferences}/>}
        {(panel === 'engine' || panel === 'mcp-tools') && <EnginePreferences initialTab={panel === 'mcp-tools' ? 'mcp' : 'preferences'}
          skillsMode={skillsMode} mcpEnabled={mcpEnabled} onSettingsChanged={savePixSettings} onToast={showToast}/>}
        {(panel === 'phone' || panel === 'feishu') && <BridgeSettings plugin={panel === 'phone' ? 'pix-phone-monitor' : 'pix-feishu-bridge'} onClose={() => { setBridgeRefreshKey(k => k + 1); setPanel(null) }}/>}
        {panel === 'remote-ssh' && <RemoteSshPanel
          activeProject={activeProject}
          projects={projects}
          initialSpec={sshInitialSpec}
          onSendToAi={prompt => {
            setPanel(null)
            setPage('chat')
            setDraft(prompt)
            showToast(tr('✓ 已填入当前 AI 对话框，可直接发送指挥远程开发', 'Inserted into chat composer'))
          }}
          onChanged={() => setBridgeRefreshKey(k => k + 1)}
          onToast={showToast}
        />}
        {(panel === 'models' || panel === 'pricing') && <ModelSettings section={panel} models={models}
          currentModel={currentModel} onDisabledModelsChanged={values => {
            setDisabledModels(values); void composerPrefs.refresh().catch(() => {})
          }}/>}
        {panel === 'archived' && <ArchivedSessionsDialog
          onOpenSession={(project, file) => { setPanel(null); void connectSession(project, file, false, true) }}
          onChanged={() => void refreshProjects().catch(() => showToast(tr('列表刷新失败。', 'Failed to refresh chats.')))}
          onTrash={deleteSessionFile}
          onToast={showToast}
        />}
        {panel === 'codex-sync' && <CodexSyncDialog
          onSynced={() => { void refreshProjects(); void composerPrefs.refresh().catch(() => {}) }}
          onToast={showToast}
        />}
        {panel === 'changelog' && <ChangelogDialog />}
        {panel === 'wizard' && <SetupWizardDialog
          onOpenAuth={() => { setPanel(null); openSettings('auth') }}
          onOpenCodexSync={() => setPanel('codex-sync')}
          onDone={() => setPanel(null)}
          onToast={showToast}
        />}
        {panel === 'update-station' && <UpdateStationDialog onToast={showToast} />}
        </Suspense>
      </PixDialog>}
      {managerRequest && <Suspense fallback={null}>
        <ChatManager
          request={managerRequest}
          onClose={() => setManagerRequest(null)}
          onChanged={chatsChanged}
          onOpen={(project, file) => {
            setManagerRequest(null)
            void connectSession(project || '__projectless__', file, false, true)
          }}
        />
      </Suspense>}
      {piUpdatePanel && (
        <Suspense fallback={null}>
          <PiUpdateDialog
            onClose={() => setPiUpdatePanel(null)}
            onToast={showToast}
            onUpdated={version => {
              setPiVersion(version)
              setPiUpdateAvailable('')
              piUpdateNotified.current = ''
              // The backend now refreshes the idle Pi process on the existing socket.
              showToast(tr('Pi CLI 已切换到 {v}', 'Pi CLI switched to {v}').replace('{v}', version))
            }}
            onDismissed={() => setPiUpdateAvailable('')}
          />
        </Suspense>
      )}
      {questions[0] && <InteractionDialog key={questions[0].id} question={questions[0]} answer={answer=>{ wsSend({type:'ui_answer',id:questions[0].id,...answer}); setQuestions(q=>q.slice(1)) }}/>}
      <TaskCompletionCards cards={completions} onDismiss={dismissCompletion} onView={openCompletion}>
        <ContextCompactionCards jobs={compactions.map(job => ({ ...job, title: job.title ||
          projects.find(p => p.path === job.project)?.sessions?.find(s => normDraftPath(s.file) === normDraftPath(job.sessionFile))?.title || '' }))}
          isCurrent={job => page === 'chat' && normDraftPath(job.sessionFile) === compactKey}
          onView={openCompletion} onRetry={requestCompaction} onCancel={cancelCompaction} canRetry={canCompact} />
        {contextHint && (
          <ContextHintCard
            hint={contextHint}
            busy={streaming || compacting || !connected}
            onDismiss={() => {
              hintDismissedRef.current.add(`${contextHint.sessionKey}::${contextHint.variant}`)
              setContextHint(null)
            }}
            onCompact={canCompact ? requestCompaction : undefined}
            onNewSession={() => { void connectSession(activeProject, '', true) }}
          />
        )}
      </TaskCompletionCards>
      {migrationDownload.state && <MigrationDownload state={migrationDownload.state} onDismiss={migrationDownload.dismiss}
        onReveal={async () => {
          const revealed = await window.pixDesktop?.revealMigrationDownload?.().catch(() => false)
          if (!revealed) showToast(tr('无法在文件夹中显示迁移包，请检查保存位置', 'Unable to show the package. Check the saved location.'))
        }}/>}
      <Slot name="shell.overlay" props={slotProps} />
      {toastMsg && <div className="toast">{toastMsg}</div>}
    </div>
    </>
  )
}
