import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { ArrowDown, ArrowUp, BookOpen, Brain, CalendarClock, GitFork, MessageSquarePlus, PanelRight, Pencil, RotateCcw, Search, Square, X } from 'lucide-react'
import { apiGet, type ChatPreferences, type ProjectInfo } from '../api/client'
import { blueprintCommand, blueprintSlashItem, suggestBlueprint } from './chatBlueprint'
import type { ChatMessage, TextMessage } from '../api/chat'
import { isCancelledError } from '../api/chat'
import { conversationTimeline, formatElapsed, type ChatTurn } from '../api/turns'
import { planStepDone } from '../api/taskPlan'
import { AttachmentBar, type AttachedFile } from './AttachmentBar'
import { BrowserCaptureDialog, captureBrowserDisplayFrame } from './BrowserCaptureDialog'
import { appendFolderPath, insertModePrefix, insertSkillPrefix } from './composerAddData'
import { ComposerAddPopup } from './ComposerAddPopup'
import { ComposerContextMenu } from './ComposerContextMenu'
import { ComposerEditor, type ComposerEditorHandle } from './ComposerEditor'
import { AdvisorMenu } from './AdvisorMenu'
import { ComposerModelPicker, type ComposerModelPickerProps } from './ComposerModelPicker'
import { PixDialog } from './PixDialog'
import { petCommands, runPetCommand, type PetMenu } from '../kernel/dshPetCommands'
import { ContextRing, type ContextRingProps } from './ContextRing'
import { ReplyBody } from './ReplyBody'
import { RepoShelf } from './RepoShelf'
import { SketchDialog } from './SketchDialog'
import { SummaryExportButton } from './SummaryExportButton'
import { TaskPlanChecklist } from './TaskPlanChecklist'
import './TaskPlanChecklist.css'
import { currentSlashContext, filterSlashItems, SlashPopup, type SlashCatalogItem, type SlashContext } from './SlashPopup'
import { TurnChangesCard } from './TurnChangesCard'
import { TurnRail } from './TurnRail'
import { useEarlierHistory } from './useEarlierHistory'
import { turnAnchorId, turnRailEntries } from './turnRailData'
import { WorkSteps } from './WorkSteps'
import {
  isScreenshot,
  MAX_SCREENSHOT_ATTACHMENTS,
  ScreenshotButton,
  ScreenshotDraft,
  type ScreenshotAttachment,
  type ScreenshotBridge,
} from './ScreenshotButton'
import { tr, useLanguage } from '../i18n'
import { Slot } from '../kernel/slots'

const ChatBlueprints = React.lazy(() => import('./ChatBlueprints').then(m => ({ default: m.ChatBlueprints })))

export interface QueuedItem {
  text: string
  attachments?: { path: string; name: string; is_image?: boolean; mime?: string; preview_url?: string }[]
  imageCount?: number
}

export type SkillsMode = 'auto' | 'ask' | 'off'

export function normalizeSkillsMode(mode?: string): SkillsMode {
  return mode === 'ask' || mode === 'off' ? mode : 'auto'
}

export function nextSkillsMode(mode?: string): SkillsMode {
  const cur = normalizeSkillsMode(mode)
  return cur === 'auto' ? 'ask' : cur === 'ask' ? 'off' : 'auto'
}

interface ConversationViewProps {
  conversationKey: number
  blueprintProject?: ProjectInfo
  blueprintSession?: string
  onBlueprintBatch?: (id: string) => void
  project: string
  projectName: string
  gitBranch?: string
  sessionTitle: string
  connected: boolean
  streaming: boolean
  compacting?: boolean
  finishing?: boolean
  messages: ChatMessage[]
  historyMore?: boolean
  historyPhase?: 'ready' | 'loading' | 'failed'
  loadingEarlier?: boolean
  onRetryHistory?: () => void
  onLoadEarlier?: () => void
  onForkFrom?: (entryId: string) => void
  draft: string
  preferences: ChatPreferences
  screenshots: ScreenshotAttachment[]
  attachments?: AttachedFile[]
  captureEnabled: boolean
  onCapture: (image: ScreenshotAttachment) => void
  onRemoveScreenshot: (index: number) => void
  onAttachPaths?: (paths: string[]) => void
  onAttachFiles?: (files: File[]) => void
  onRemoveAttachment?: (index: number) => void
  onCaptureError: (message: string) => void
  modelPicker: ComposerModelPickerProps
  advisor?: import('../api/advisor').AdvisorSettings
  advisorSessionFile?: string
  advisorOverridden?: boolean
  onAdvisorOverride?: (enabled: boolean) => Promise<void>
  projects?: { path: string; name: string }[]
  onAdvisorChange?: (patch: Partial<import('../api/advisor').AdvisorSettings>) => Promise<void>
  contextRing?: ContextRingProps
  skillsMode?: SkillsMode
  onCycleSkillsMode?: () => void
  rightOpen: boolean
  sideChatOpen?: boolean
  slotProps: Record<string, any>
  onDraftChange: (v: string) => void
  onSend: () => void
  /** Resume a turn that was interrupted by an aborted request. */
  onContinue?: () => void
  onSlashCommand?: (command: string, arg: string) => boolean | Promise<boolean>
  onOpenMemory: () => void
  /** 工程记忆是否启用；启用时图标显示为绿色 */
  memoryEnabled?: boolean
  onOpenSkills?: () => void
  onOpenMarket: () => void
  onOpenSubagent?: (candidateIds: string[]) => void
  queue: QueuedItem[]
  onQueue: () => void
  onRemoveQueued: (index: number) => void
  onSendQueuedNow?: (index: number) => void
  onEditQueued?: (index: number, text: string) => void
  onRecallQueued?: (index: number) => void
  onSetQueueEditing?: (active: boolean) => void
  onAbort: () => void
  onToggleRight: () => void
  onToggleSideChat?: () => void
  onShelfChanged?: () => void
  onToast?: (msg: string) => void
  /** 简约模式：省略装饰性图标与工具，只保留标题、模型选择、输入框与发送。 */
  minimal?: boolean
}

export function ConversationView(props: ConversationViewProps) {
  const minimal = Boolean(props.minimal)
  const scrollRef = useRef<HTMLDivElement | null>(null)
  const chatInnerRef = useRef<HTMLDivElement | null>(null)
  const composerCardRef = useRef<HTMLDivElement | null>(null)
  const inputRef = useRef<ComposerEditorHandle | null>(null)
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const dragDepth = useRef(0)
  const captureScope = useRef(0)
  const capturePending = useRef(false)
  const [draggingFiles, setDraggingFiles] = useState(false)
  const [previewImage, setPreviewImage] = useState<string | null>(null)
  const [sketchOpen, setSketchOpen] = useState(false)
  const [folderDialogOpen, setFolderDialogOpen] = useState(false)
  const [folderDraftPath, setFolderDraftPath] = useState('')
  const [browserShot, setBrowserShot] = useState<Awaited<ReturnType<typeof captureBrowserDisplayFrame>>>(null)
  const [ctxMenu, setCtxMenu] = useState<{ x: number; y: number; start: number; end: number } | null>(null)
  const [editingQueue, setEditingQueue] = useState<{ index: number; text: string } | null>(null)
  const [queueMenu, setQueueMenu] = useState<{ index: number; x: number; y: number } | null>(null)
  const [planning, setPlanning] = useState<{ goal: string; source: string; file: string }>()
  const [hideHint, setHideHint] = useState(false)
  const [slashCatalog, setSlashCatalog] = useState<SlashCatalogItem[]>([])
  const petRows = React.useSyncExternalStore(petCommands.subscribe, petCommands.getSnapshot)
  const [petMenu, setPetMenu] = useState<PetMenu>()
  const petBusy = useRef(false)
  const [slashCtx, setSlashCtx] = useState<SlashContext | null>(null)
  const [slashIdx, setSlashIdx] = useState(0)
  const [slashDismissed, setSlashDismissed] = useState(false)
  const [findOpen, setFindOpen] = useState(false)
  const [findQuery, setFindQuery] = useState('')
  const [findCursor, setFindCursor] = useState(0)
  const [showScrollBottom, setShowScrollBottom] = useState(false)
  const findInputRef = useRef<HTMLInputElement | null>(null)
  const scrollToBottomRef = useRef<(() => void) | null>(null)
  const follow = useRef(true)
  const locale = useLanguage()
  const desktopShot = typeof window !== 'undefined'
    ? (window as Window & { pixDesktop?: ScreenshotBridge }).pixDesktop
    : undefined

  useLayoutEffect(() => () => { captureScope.current++ }, [props.conversationKey])

  useEffect(() => {
    let alive = true
    apiGet<{ items: SlashCatalogItem[] }>('/api/slash/catalog')
      .then(res => { if (alive && Array.isArray(res.items)) setSlashCatalog(res.items) })
      .catch(() => {})
    return () => { alive = false }
  }, [locale, props.conversationKey])

  const canPlan = !!(props.blueprintProject && props.blueprintSession && props.onBlueprintBatch)
  const petItems = useMemo(() => petRows.filter(row => !slashCatalog.some(item =>
    item.name === row.name || item.aliases?.includes(row.name))).map(row => ({
    name: row.name, kind: 'dsh-pet', insert: `/${row.name} `, display: `/${row.name}`,
    description: row.label || row.description, icon: row.icon, aliases: [], immediate: row.name !== 'chat',
  })), [petRows, slashCatalog])
  const isPetCommand = petItems.some(item => props.draft.trim().toLowerCase().split(/\s/, 1)[0] === `/${item.name}`)
  const slashMatches = useMemo(() => {
    const catalog = canPlan ? [...slashCatalog.filter(it => it.name !== 'blueprint'), blueprintSlashItem()] : slashCatalog
    // The unfiltered popup is capped at 14. Keep its original first selection.
    const items = petItems.length ? [...catalog.slice(0, 10), ...petItems, ...catalog.slice(10)] : catalog
    return slashDismissed ? [] : filterSlashItems(items, slashCtx)
  }, [slashCatalog, slashCtx, slashDismissed, canPlan, locale, petItems])

  useEffect(() => { if (!petRows.length) setPetMenu(undefined) }, [petRows])

  async function petAction(name: string, arg: string, choose?: () => Promise<void>) {
    if (petBusy.current) return
    if (props.screenshots.length || props.attachments?.length) {
      props.onToast?.(tr('请先移除附件再使用桌宠命令。', 'Remove attachments before using pet commands.'))
      return
    }
    const source = props.draft
    const scope = captureScope.current
    petBusy.current = true
    setSlashCtx(null)
    setSlashDismissed(true)
    try {
      const menu = choose ? await choose() : await runPetCommand(name, arg)
      if (scope !== captureScope.current || inputRef.current?.value !== source) return
      if (menu) { setPetMenu(menu); return }
      setPetMenu(undefined)
      props.onDraftChange('')
      requestAnimationFrame(() => inputRef.current?.focus())
    } catch (error) {
      setPetMenu(undefined)
      props.onToast?.(error instanceof Error ? error.message : String(error))
    } finally { petBusy.current = false }
  }

  function planFromChat(proposedGoal = '') {
    setSlashCtx(null)
    if (!canPlan) {
      props.onToast?.(tr('请启用蓝图，并在已登记工程的已保存对话中使用。', 'Enable Blueprint and use a saved chat in a registered project.'))
      return
    }
    if (props.screenshots.length || props.attachments?.length) {
      props.onToast?.(tr('蓝图仅使用文本，请先处理输入框中的附件。', 'Blueprint uses text only. Handle attachments first.'))
      return
    }
    const source = inputRef.current?.value ?? props.draft
    const text = source.trim()
    const command = blueprintCommand.exec(text)
    setPlanning({ goal: proposedGoal || (command ? command[1]?.trim() || '' : text), source, file: props.blueprintSession! })
  }
  const isBlueprint = blueprintCommand.test(props.draft.trim()) && !inputRef.current?.hasPathAt(props.draft.indexOf('/'))

  useEffect(() => {
    setSlashIdx(0)
  }, [slashCtx?.token, slashCtx?.skillsOnly, slashMatches.length])

  function syncSlash(nextText: string, pos?: number) {
    const el = inputRef.current
    const cursor = pos ?? el?.selectionStart ?? nextText.length
    setSlashDismissed(false)
    setSlashCtx(el?.hasPathAt(cursor) ? null : currentSlashContext(nextText, cursor))
  }

  function acceptSlashItem(item: SlashCatalogItem, viaEnter: boolean, tab = false) {
    const ctx = slashCtx ?? currentSlashContext(props.draft, inputRef.current?.selectionStart ?? props.draft.length)
    const full = props.draft
    const insertStr = item.insert || `/${item.name} `
    if (item.kind === 'dsh-pet' && !tab && ctx && !full.slice(0, ctx.start).trim() && !full.slice(ctx.end).trim() &&
        (item.immediate || (viaEnter && ctx.token.toLowerCase() === item.name))) {
      void petAction(item.name, '')
      return
    }
    if (ctx && viaEnter && !ctx.skillsOnly && item.immediate && (item.name !== 'blueprint' || blueprintCommand.test(full.trim())) &&
        !full.slice(0, ctx.start).trim() && !full.slice(ctx.end).trim()) {
      if (item.name === 'blueprint') { planFromChat(); return }
      setSlashCtx(null)
      props.onDraftChange('')
      void props.onSlashCommand?.(item.name, '')
      return
    }
    const next = ctx ? full.slice(0, ctx.start) + insertStr + full.slice(ctx.end) : insertStr
    const caret = (ctx ? ctx.start : 0) + insertStr.length
    setSlashCtx(null)
    setSlashDismissed(true)
    props.onDraftChange(next)
    window.requestAnimationFrame(() => {
      const el = inputRef.current
      if (!el) return
      el.focus()
      el.setSelectionRange(caret, caret)
    })
  }

  async function writeTextToClipboard(text: string) {
    if (!text) return
    try {
      if (window.pixDesktop?.writeClipboardText) {
        await window.pixDesktop.writeClipboardText(text)
        return
      }
      await navigator.clipboard.writeText(text)
    } catch { /* ignore clipboard errors */ }
  }

  async function pasteFromContextMenu(plainOnly: boolean, start: number, end: number) {
    const scope = captureScope.current
    if (!plainOnly && window.pixDesktop?.readClipboard) {
      try {
        const clip = await window.pixDesktop.readClipboard()
        if (scope !== captureScope.current) return
        if (clip?.kind === 'files' && clip.paths.length) {
          props.onAttachPaths?.(clip.paths)
          return
        }
        if (clip?.kind === 'image' && clip.data) {
          props.onCapture({ mimeType: 'image/png', data: clip.data, width: clip.width, height: clip.height })
          return
        }
      } catch { /* fall through to text paste */ }
    }
    try {
      const text = window.pixDesktop?.readClipboardText
        ? await window.pixDesktop.readClipboardText()
        : await navigator.clipboard.readText()
      if (text && scope === captureScope.current) inputRef.current?.replaceText(text, !plainOnly, start, end)
    } catch {
      if (scope !== captureScope.current) return
      inputRef.current?.focus()
      try { document.execCommand('paste') } catch { /* ignore */ }
    }
  }

  function focusInputAtEnd() {
    window.requestAnimationFrame(() => {
      const el = inputRef.current
      if (!el) return
      el.focus()
      const len = el.value.length
      el.setSelectionRange(len, len)
    })
  }

  function applyDraftUpdate(next: string) {
    props.onDraftChange(next)
    focusInputAtEnd()
  }

  async function triggerMenuScreenshot() {
    if (props.screenshots.length >= MAX_SCREENSHOT_ATTACHMENTS) return
    if (desktopShot?.captureScreenshot) {
      if (!props.captureEnabled || capturePending.current) return
      const startedIn = captureScope.current
      capturePending.current = true
      const fail = () => props.onCaptureError(tr('无法截取屏幕，请重试。', 'Could not capture the screen. Please try again.'))
      try {
        const result = await desktopShot.captureScreenshot(locale, document.documentElement.dataset.theme)
        if (captureScope.current !== startedIn || result === null) return
        if (isScreenshot(result)) props.onCapture(result)
        else fail()
      } catch {
        if (captureScope.current === startedIn) fail()
      } finally {
        capturePending.current = false
      }
      return
    }
    try {
      const frame = await captureBrowserDisplayFrame()
      if (frame) setBrowserShot(frame)
      else props.onCaptureError(tr('当前环境不支持屏幕截图', 'Screen capture is unavailable in this environment'))
    } catch {
      /* user canceled display share prompt */
    }
  }

  async function triggerAttachFolder() {
    if (window.pixDesktop?.chooseFolder) {
      try {
        const picked = await window.pixDesktop.chooseFolder()
        if (picked) applyDraftUpdate(appendFolderPath(props.draft, picked))
      } catch { /* ignore canceled dialog */ }
      return
    }
    setFolderDraftPath('')
    setFolderDialogOpen(true)
  }

  function handleDropFiles(fileList: FileList | File[] | null) {
    if (!fileList || !fileList.length) return
    const all = Array.from(fileList)
    const nativePaths: string[] = []
    const browserFiles: File[] = []
    for (const file of all) {
      const localPath = window.pixDesktop?.getPathForFile?.(file) || ''
      if (localPath) nativePaths.push(localPath)
      else browserFiles.push(file)
    }
    if (nativePaths.length) props.onAttachPaths?.(nativePaths)
    if (browserFiles.length) props.onAttachFiles?.(browserFiles)
  }

  function handlePasteAttachments(clipboard: DataTransfer) {
    const files = Array.from(clipboard.files)
    if (!files.length) {
      for (const item of Array.from(clipboard.items)) {
        if (item.kind !== 'file') continue
        const file = item.getAsFile()
        if (file) files.push(file)
      }
    }
    if (files.length) {
      handleDropFiles(files)
      return true
    }
    if (clipboard.getData('text/plain') || !window.pixDesktop?.readClipboard) return false
    const scope = captureScope.current
    void window.pixDesktop.readClipboard().then(clip => {
      if (!clip || scope !== captureScope.current) return
      if (clip.kind === 'files' && clip.paths.length) props.onAttachPaths?.(clip.paths)
      else if (clip.kind === 'image' && clip.data) {
        props.onCapture({ mimeType: 'image/png', data: clip.data, width: clip.width, height: clip.height })
      }
    }).catch(() => {})
    return true
  }

  async function openFilePicker() {
    if (window.pixDesktop?.chooseFiles) {
      try {
        const picked = await window.pixDesktop.chooseFiles()
        if (picked?.length) props.onAttachPaths?.(picked)
      } catch { /* ignore canceled dialog */ }
      return
    }
    fileInputRef.current?.click()
  }

  async function submitOrSlash() {
    if (isBlueprint) { planFromChat(); return }
    const trimmed = props.draft.trim()
    if (trimmed.startsWith('/') && !inputRef.current?.hasPathAt(props.draft.indexOf(trimmed))) {
      const m = /^\/([A-Za-z0-9_.:-]+)(?:\s+([\s\S]*))?$/.exec(trimmed)
      if (m && petItems.some(item => item.name === m[1].toLowerCase())) {
        await petAction(m[1].toLowerCase(), (m[2] || '').trim())
        return
      }
      if (m && props.onSlashCommand && !props.screenshots.length && !props.attachments?.length) {
        const handled = await props.onSlashCommand(m[1], (m[2] || '').trim())
        if (handled) {
          setSlashCtx(null)
          props.onDraftChange('')
          return
        }
      }
    }
    props.onSend()
  }

  function handleKeyDown(e: KeyboardEvent, composing: boolean) {
    if (slashMatches.length > 0 && !composing) {
      if (e.key === 'ArrowUp') {
        e.preventDefault()
        setSlashIdx(i => (i - 1 + slashMatches.length) % slashMatches.length)
        return
      }
      if (e.key === 'ArrowDown') {
        e.preventDefault()
        setSlashIdx(i => (i + 1) % slashMatches.length)
        return
      }
      if (e.key === 'Tab') {
        e.preventDefault()
        acceptSlashItem(slashMatches[Math.max(0, Math.min(slashIdx, slashMatches.length - 1))], false, true)
        return
      }
      if (e.key === 'Escape') {
        e.preventDefault()
        setSlashDismissed(true)
        return
      }
      if (e.key === 'Enter' && !e.shiftKey) {
        const picked = slashMatches[Math.max(0, Math.min(slashIdx, slashMatches.length - 1))]
        if (picked) {
          e.preventDefault()
          acceptSlashItem(picked, true)
          return
        }
      }
    }
    if (e.key !== 'Enter' || e.shiftKey || composing) return
    // Pix: only LEFT Ctrl+Enter is the alternate action (right Ctrl falls through to newline).
    const leftCtrl = e.ctrlKey && !e.metaKey && !e.altKey && e.location !== 2
    const alternate = leftCtrl || (e.metaKey && !e.ctrlKey)
    e.preventDefault()
    const queue = props.streaming && (props.preferences.enter_queues_while_running !== alternate)
    if (queue && !isBlueprint && !isPetCommand) props.onQueue()
    else void submitOrSlash()
  }

  const timeline = useMemo(() => conversationTimeline(props.messages), [props.messages])
  const activeTurn = props.streaming ? timeline.filter(item => item.kind === 'turn').at(-1)?.id : undefined
  const planTurn = timeline.filter((item): item is ChatTurn => item.kind === 'turn' && !!(item.plan || item.guided)).at(-1)
  const planBusy = planTurn !== undefined && planTurn.id === activeTurn
  const unfinished = timeline.at(-1) === planTurn ? (planTurn?.plan?.filter(step => !planStepDone(step)) ?? []) : []
  const planHint = unfinished.length > 0 && (planTurn?.suggestBlueprint ?? unfinished.length >= 3)
  const offerBlueprint = canPlan && !hideHint && !props.streaming && !planning &&
    (props.draft.trim() ? suggestBlueprint(props.draft) : planHint)
  const railEntries = useMemo(() => turnRailEntries(timeline, activeTurn), [timeline, activeTurn])
  const attachedFiles = props.attachments || []
  const hasMedia = props.screenshots.length > 0 || attachedFiles.length > 0

  const matchedIds = useMemo(() => {
    const q = findQuery.trim().toLowerCase()
    if (!q) return [] as string[]
    return timeline
      .filter(item => {
        if (item.kind === 'notice') return item.text.toLowerCase().includes(q)
        const parts = [
          item.user?.text || '',
          item.reply || '',
          ...(item.steps || []).map(s => s.part.kind === 'tool' ? `${s.part.name} ${s.part.output}` : `${s.part.title || ''} ${s.part.text}`),
        ]
        return parts.some(p => p.toLowerCase().includes(q))
      })
      .map(item => item.id)
  }, [timeline, findQuery])

  const { loadEarlier, onScroll } = useEarlierHistory(scrollRef, follow, props.conversationKey, timeline[0]?.id,
    !!props.historyMore, !!props.loadingEarlier, props.onLoadEarlier)

  const userBubble = (message: TextMessage) => <div className="msg-user" key={message.id}>
    {message.text}{!!message.imagePreviews?.length && <div className="sent-screenshots">
      {message.imagePreviews.map((data, index) => {
        const src = data.startsWith('data:') ? data : 'data:image/png;base64,' + data
        return <img key={index} src={src} alt={tr('截图附件', 'Screenshot attachment')}
          title={tr('点击查看原图', 'Click to preview full image')} loading="lazy"
          onClick={() => setPreviewImage(src)}/>
      })}
    </div>}
    {!minimal && message.checkpointId && props.onForkFrom && <div className="user-bubble-actions">
      <button type="button" className="dsw-icon-btn reply-fork" title={tr('从此消息分叉', 'Fork from this message')}
        aria-label={tr('从此消息分叉', 'Fork from this message')} onClick={() => props.onForkFrom?.(message.checkpointId!)}>
        <GitFork size={14}/>
      </button>
    </div>}
  </div>

  const activeMatchId = matchedIds.length ? matchedIds[((findCursor % matchedIds.length) + matchedIds.length) % matchedIds.length] : ''
  useEffect(() => {
    if (!activeMatchId) return
    const el = chatInnerRef.current?.querySelector<HTMLElement>(`[data-turn-key="${CSS.escape(activeMatchId)}"]`)
    el?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }, [activeMatchId, findCursor])

  useEffect(() => {
    const onWinKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'f') {
        e.preventDefault()
        setFindOpen(true)
        const sel = window.getSelection()?.toString().trim() || ''
        if (sel && sel.length <= 80) setFindQuery(sel)
        window.requestAnimationFrame(() => { findInputRef.current?.focus(); findInputRef.current?.select() })
      } else if (e.key === 'F3' && findOpen && matchedIds.length > 0) {
        e.preventDefault()
        setFindCursor(c => c + (e.shiftKey ? -1 : 1))
      } else if (e.key === 'Escape' && findOpen) {
        setFindOpen(false)
      }
    }
    window.addEventListener('keydown', onWinKey)
    return () => window.removeEventListener('keydown', onWinKey)
  }, [findOpen, matchedIds.length])

  return (
    <div
      className={draggingFiles ? 'center-pane drop-files-active' : 'center-pane'}
      onDragEnter={e => {
        if (e.dataTransfer?.types?.includes('Files')) {
          e.preventDefault()
          dragDepth.current++
          setDraggingFiles(true)
        }
      }}
      onDragOver={e => {
        if (e.dataTransfer?.types?.includes('Files')) {
          e.preventDefault()
          e.dataTransfer.dropEffect = 'copy'
        }
      }}
      onDragLeave={e => {
        if (e.dataTransfer?.types?.includes('Files')) {
          dragDepth.current = Math.max(0, dragDepth.current - 1)
          if (dragDepth.current === 0) setDraggingFiles(false)
        }
      }}
      onDrop={e => {
        if (e.dataTransfer?.files?.length) {
          e.preventDefault()
          dragDepth.current = 0
          setDraggingFiles(false)
          handleDropFiles(e.dataTransfer.files)
        }
      }}
    >
      <header className="topbar">
        <span className="topbar-title">{props.sessionTitle || '新对话'}</span>

        {!props.connected && (
          <span className="chat-connection-tag dsw-tag">
            连接中
          </span>
        )}
        <div className="topbar-right">
          <Slot name="conversation.session.header.actions" props={props.slotProps} />
          {!minimal && <button
            className="dsw-icon-btn"
            title={tr('查找对话内容 (Ctrl+F)', 'Find in conversation (Ctrl+F)')}
            onClick={() => {
              setFindOpen(v => !v)
              window.requestAnimationFrame(() => findInputRef.current?.focus())
            }}
            style={findOpen ? { color: 'var(--dsw-alias-accent)' } : undefined}
          >
            <Search size={15} />
          </button>}
          {!minimal && props.onToggleSideChat && (
            <button
              className="dsw-icon-btn"
              title={props.sideChatOpen ? tr('关闭侧边临时对话', 'Close side chat') : tr('打开侧边临时对话', 'Open ephemeral side chat')}
              onClick={props.onToggleSideChat}
              style={props.sideChatOpen ? { color: 'var(--dsw-alias-accent)' } : undefined}
            >
              <MessageSquarePlus size={15} />
            </button>
          )}
          {!minimal && <button
            className="dsw-icon-btn"
            title={props.rightOpen ? '收起右侧插件栏' : '展开右侧插件栏'}
            onClick={props.onToggleRight}
            style={props.rightOpen ? { color: 'var(--dsw-alias-accent)' } : undefined}
          >
            <PanelRight size={16} />
          </button>}
        </div>
      </header>
      {findOpen && (
        <div className="pix-find-bar" role="search" aria-label={tr('对话内查找', 'Find in chat')}>
          <Search size={13} />
          <input
            ref={findInputRef}
            className="dsw-input"
            placeholder={tr('查找对话内容 (Enter 下一个 · Esc 关闭)', 'Find in chat (Enter next · Esc close)')}
            value={findQuery}
            onChange={e => { setFindQuery(e.target.value); setFindCursor(0) }}
            onKeyDown={e => {
              if (e.key === 'Enter' && matchedIds.length > 0) {
                e.preventDefault()
                setFindCursor(c => c + (e.shiftKey ? -1 : 1))
              } else if (e.key === 'Escape') {
                setFindOpen(false)
              }
            }}
          />
          <span className="dsw-muted">
            {findQuery.trim()
              ? (matchedIds.length ? `${(((findCursor % matchedIds.length) + matchedIds.length) % matchedIds.length) + 1}/${matchedIds.length}` : '0/0')
              : ''}
          </span>
          <button type="button" className="dsw-icon-btn" disabled={!matchedIds.length} onClick={() => setFindCursor(c => c - 1)} title={tr('上一个 (Shift+F3)', 'Previous')}>
            <ArrowUp size={13} />
          </button>
          <button type="button" className="dsw-icon-btn" disabled={!matchedIds.length} onClick={() => setFindCursor(c => c + 1)} title={tr('下一个 (F3)', 'Next')}>
            <ArrowDown size={13} />
          </button>
          <button type="button" className="dsw-icon-btn" onClick={() => setFindOpen(false)} title={tr('关闭', 'Close')}>
            <X size={13} />
          </button>
        </div>
      )}

      <div className="conversation-canvas">
        <TurnRail
          key={props.conversationKey}
          entries={railEntries}
          viewport={scrollRef}
          content={chatInnerRef}
          follow={follow}
          locale={locale}
          scrollToBottomRef={scrollToBottomRef}
          onScrollBottomChange={setShowScrollBottom}
        />
        <div className="chat-scroll" ref={scrollRef} onScroll={onScroll} tabIndex={0} role="region" aria-label={tr('对话内容', 'Conversation')}>
          <div className="chat-inner" key={props.conversationKey} ref={chatInnerRef}>
            {props.historyMore && (
              <button type="button" className="dsw-ghost-sm chat-load-earlier" disabled={props.loadingEarlier}
                onClick={loadEarlier}>
                {props.loadingEarlier ? tr('正在加载更早对话', 'Loading earlier messages') : tr('↑ 加载更早对话', '↑ Load earlier messages')}
              </button>
            )}
            {props.historyPhase === 'failed' && <button type="button" className="dsw-ghost-sm chat-load-earlier" onClick={props.onRetryHistory}>
              {tr('历史记录加载失败，点击重试', 'History failed to load. Retry')}
            </button>}
            {props.messages.length === 0 && props.historyPhase === 'loading' ? (
              <div className="chat-notice dsw-muted" role="status">{tr('正在加载最近对话', 'Loading recent messages')}</div>
            ) : props.messages.length === 0 && props.historyPhase !== 'failed' ? (
              <div className="empty-hero">
                <h2>{tr("有什么需要一起完成？","What shall we work on?")}</h2>
                <p>
                  {tr('在 {project} 开始一个新任务。','Start a new task in {project}.').replace('{project}',props.projectName)}
                </p>
                <div className="hero-chips">
                  {[
                    '帮我梳理这个项目的整体架构和关键入口',
                    '检查当前分支最近的 git 改动有没有潜在 bug',
                    '分析当前项目可以优化的性能瓶颈',
                  ].map((sample) => (
                    <button
                      key={sample}
                      className="dsw-pill-btn"
                      onClick={() => {
                        props.onDraftChange(sample)
                        inputRef.current?.focus()
                      }}
                    >
                      {sample}
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              timeline.map(item => {
                const matched = Boolean(findOpen && findQuery.trim() && item.id === activeMatchId)
                if (item.kind === 'notice' && item.compaction) return (
                  <details className="chat-notice chat-compaction dsw-muted" key={item.id} data-turn-key={item.id}>
                    <summary>{item.text.replace(/^Context compacted/, tr('上下文已压缩', 'Context compacted'))}
                      {item.compaction.elapsedMs !== undefined && ' · ' + formatElapsed(item.compaction.elapsedMs)}
                    </summary>
                    <div>{item.compaction.summary}</div>
                  </details>
                )
                if (item.kind === 'notice') return <div key={item.id} data-turn-key={item.id}
                  className={`${item.text.startsWith('顾问 · ') ? 'chat-notice advisor-notice' : 'chat-notice dsw-muted'}${matched ? ' pix-find-match' : ''}`}>{item.text}</div>
                const busy = item.id === activeTurn
                const replySummary = !item.plan && !item.guided && !item.advisorUsage?.length && item.steps.length === 0
                return <article key={item.id} data-turn-key={item.id} className={matched ? 'chat-turn pix-find-match' : 'chat-turn'} id={item.user ? turnAnchorId(item.id) : undefined}>
                  {item.user && userBubble(item.user)}
                  {item.steers?.map(userBubble)}
                  {(item.hasAssistant || busy || item.changeIds.length > 0 || !!item.advisorUsage?.length) && <div className="msg-assistant">
                    <WorkSteps turn={item} busy={busy} finishing={busy && props.finishing} follow={follow.current} expandByDefault={props.preferences.thinking_expanded} onOpenSubagent={props.onOpenSubagent}/>
                    {item.reply && <ReplyBody text={item.reply} project={props.project} busy={busy} endedAt={item.endedAt}
                      summaryTurn={replySummary ? item : undefined} totalTokens={replySummary ? item.usage?.total : undefined}
                      onFork={!minimal && item.replyCheckpoint && props.onForkFrom ? () => props.onForkFrom?.(item.replyCheckpoint!) : undefined} onToast={props.onToast}/>}
                    {item.changeIds.length > 0 && <TurnChangesCard changeIds={item.changeIds} sessionBusy={props.streaming} onToast={props.onToast}/>}
                    {!busy && item.error !== undefined && (isCancelledError(item.error)
                      ? <div className="chat-error chat-error-soft" role="status">
                          <span>{tr('本轮已中断（可继续）', 'This turn was interrupted (resumable)')}</span>
                          {props.onContinue && (
                            <button type="button" className="chat-error-continue" onClick={props.onContinue}>
                              {tr('继续', 'Continue')}
                            </button>
                          )}
                        </div>
                      : <div className="chat-error" role="status">
                          {tr('请求失败', 'Request failed')}: {item.error || tr('未提供错误详情', 'No error details provided')}
                        </div>)}
                  </div>}
                </article>
              })
            )}
            {props.blueprintProject && props.blueprintSession && props.onBlueprintBatch && <React.Suspense fallback={null}>
              <ChatBlueprints key={props.blueprintSession} project={props.blueprintProject} sessionFile={props.blueprintSession}
                goal={planning?.file === props.blueprintSession ? planning.goal : undefined}
                close={created => {
                  if (created && planning?.source === props.draft) props.onDraftChange('')
                  if (created) setHideHint(true)
                  setPlanning(undefined)
                }} openBatch={props.onBlueprintBatch} toast={props.onToast}/>
            </React.Suspense>}
          </div>
        </div>
        <button
          type="button"
          className={showScrollBottom ? 'scroll-bottom-btn visible' : 'scroll-bottom-btn'}
          aria-hidden={!showScrollBottom}
          tabIndex={showScrollBottom ? 0 : -1}
          title={tr('回到底部', 'Scroll to bottom')}
          aria-label={tr('回到底部', 'Scroll to bottom')}
          onClick={() => scrollToBottomRef.current?.()}
        >
          <ArrowDown size={16} aria-hidden="true" />
        </button>
      </div>

      <div className="composer-wrap">
        <RepoShelf
          project={props.project}
          projectName={props.projectName}
          fallbackBranch={props.gitBranch}
          busy={props.streaming}
          onShelfChanged={props.onShelfChanged}
          onToast={props.onToast}
        />
        {offerBlueprint && !hasMedia && <div className="chat-bp-hint">
          <button className="dsw-ghost-sm" type="button" onClick={() => planFromChat(props.draft.trim() ? '' :
            tr('规划以下未完成的步骤：', 'Plan these remaining steps:') + '\n' + unfinished.map(step => '- ' + step.title).join('\n'))}>
            {!props.draft.trim() && planHint
            ? tr('AI 计划还有 {n} 步未完成，转为蓝图？', '{n} steps remaining in the AI plan. Draft a Blueprint?').replace('{n}', String(unfinished.length))
            : tr('这项任务有多个步骤，先生成蓝图？', 'Multiple steps — draft a Blueprint?')}</button>
          <button className="dsw-icon-btn" type="button" aria-label={tr('本次对话不再提示', 'Dismiss for this chat')} onClick={() => setHideHint(true)}><X size={12}/></button>
        </div>}
        {planTurn?.plan && (planBusy || !planTurn.guided && planTurn.plan.some(step => !planStepDone(step))) &&
          <TaskPlanChecklist key={`${props.conversationKey}:${planTurn.id}`} plan={planTurn.plan} sticky busy={planBusy} />}
        <div ref={composerCardRef} className={draggingFiles ? 'composer-card composer-drop-target' : 'composer-card'}>
          {petMenu && <PixDialog title={tr('选择桌宠', 'Select a pet')} onClose={() => setPetMenu(undefined)}>
            <div className="dsw-plugin-stack pix-pet-options">
              {petMenu.options.map((option, index) => <button key={option.id} type="button" autoFocus={index === 0}
                className="dsw-btn-secondary" onClick={() => void petAction('pet', '', () => petMenu.select(option))}>
                <span>{option.label}</span><small className="dsw-muted">{option.detail}</small>
              </button>)}
            </div>
          </PixDialog>}
          <SlashPopup
            items={slashMatches}
            activeIndex={slashIdx}
            onHover={setSlashIdx}
            onAccept={acceptSlashItem}
          />
          {draggingFiles && <div className="composer-drop-banner">{tr('释放文件以添加到输入框', 'Drop files to attach')}</div>}
          {props.queue.length > 0 && (
            <div className="queue-list" aria-label={tr('排期队列', 'Queued tasks')}>
              {props.queue.map((q, i) => {
                const rawText = q.text.trim() || tr('（附件）', '(Attachment)')
                const preview = rawText.replace(/\s+/g, ' ')
                const mediaCount = (q.attachments?.length || 0) + (q.imageCount || 0)
                const tip = [
                  rawText,
                  ...(q.attachments || []).map(a => a.path),
                  ...(q.imageCount ? [`[${tr('截图附件', 'Screenshot')}: ${q.imageCount}]`] : []),
                ].join('\n')
                return (
                  <div
                    key={i}
                    className="queue-chip"
                    title={tip}
                    onContextMenu={e => {
                      e.preventDefault()
                      setQueueMenu({ index: i, x: e.clientX, y: e.clientY })
                    }}
                  >
                    <CalendarClock size={13} style={{ flex: 'none', color: 'var(--dsw-alias-accent)' }} aria-hidden="true" />
                    <span className="queue-chip-text">{i + 1}. {preview}</span>
                    {mediaCount > 0 && <span className="queue-chip-badge">+{mediaCount}</span>}
                    {props.onSendQueuedNow && (
                      <button
                        type="button"
                        className="queue-steer-btn"
                        title={tr('立即作为追问发送 (Steer)', 'Send now as follow-up (Steer)')}
                        onClick={() => props.onSendQueuedNow?.(i)}
                      >
                        <ArrowUp size={11} aria-hidden="true" />
                        <span>{tr('立即发送', 'Send now')}</span>
                      </button>
                    )}
                    {props.onEditQueued && (
                      <button
                        type="button"
                        className="queue-icon-btn"
                        title={tr('修改排期内容', 'Edit queued task')}
                        aria-label={tr('修改排期内容', 'Edit queued task')}
                        onClick={() => {
                          props.onSetQueueEditing?.(true)
                          setEditingQueue({ index: i, text: q.text })
                        }}
                      >
                        <Pencil size={12} aria-hidden="true" />
                      </button>
                    )}
                    {props.onRecallQueued && (
                      <button
                        type="button"
                        className="queue-icon-btn"
                        title={tr('撤回到输入框', 'Recall to input box')}
                        aria-label={tr('撤回到输入框', 'Recall to input box')}
                        onClick={() => props.onRecallQueued?.(i)}
                      >
                        <RotateCcw size={12} aria-hidden="true" />
                      </button>
                    )}
                    <button
                      type="button"
                      className="queue-icon-btn"
                      title={tr('移除排期任务', 'Remove queued task')}
                      aria-label={tr('移除排期任务', 'Remove queued task')}
                      onClick={() => props.onRemoveQueued(i)}
                    >
                      <X size={12} aria-hidden="true" />
                    </button>
                  </div>
                )
              })}
            </div>
          )}
          {props.onRemoveAttachment && <AttachmentBar files={attachedFiles} onRemove={props.onRemoveAttachment}/>}
          <ScreenshotDraft screenshots={props.screenshots} onRemove={props.onRemoveScreenshot}/>
          <input ref={fileInputRef} type="file" multiple hidden onChange={e => { handleDropFiles(e.target.files); e.target.value = '' }}/>
          <ComposerEditor
            key={props.conversationKey}
            editorRef={inputRef}
            label={tr('消息输入框', 'Message input')}
            placeholder={props.compacting ? tr('上下文压缩中 · 可以继续写草稿', 'Compacting context · You can keep drafting') : props.streaming
              ? (props.preferences.enter_queues_while_running
                ? tr("运行中 · Enter 加入队列 · 左 Ctrl+Enter 直接发送 · Shift+Enter 换行", "Running · Enter queues · Left Ctrl+Enter sends now · Shift+Enter newline")
                : tr("运行中 · Enter 直接发送中途追问 · 左 Ctrl+Enter 加入队列 · Shift+Enter 换行", "Running · Enter sends a follow-up · Left Ctrl+Enter queues · Shift+Enter newline"))
              : tr("输入任务或 / 调用技能与命令，Enter 发送，Shift+Enter 换行","Enter to send or type / for commands & skills, Shift+Enter for newline")}
            value={props.draft}
            spellCheck={props.preferences.spellcheck_enabled}
            onChange={props.onDraftChange}
            onSelection={syncSlash}
            onKeyDown={handleKeyDown}
            onContextMenu={(e, start, end) => {
              e.preventDefault()
              setCtxMenu({ x: e.clientX, y: e.clientY, start, end })
            }}
            onPasteAttachments={handlePasteAttachments}
          />
          <div className="composer-bar">
            <ComposerAddPopup
              anchorRef={composerCardRef}
              currentModel={props.modelPicker.currentModel}
              nativeScreenshotSupported={Boolean(desktopShot?.captureScreenshot)}
              screenshotDisabled={
                props.screenshots.length >= MAX_SCREENSHOT_ATTACHMENTS ||
                (Boolean(desktopShot?.captureScreenshot) && !props.captureEnabled)
              }
              onAttachFiles={() => void openFilePicker()}
              onScreenshot={() => void triggerMenuScreenshot()}
              onSketch={() => setSketchOpen(true)}
              onAttachFolder={() => void triggerAttachFolder()}
              onInsertGoal={() => applyDraftUpdate(insertModePrefix(props.draft, 'goal'))}
              onInsertPlan={() => applyDraftUpdate(insertModePrefix(props.draft, 'plan'))}
              onBlueprint={canPlan ? planFromChat : undefined}
              onInsertSkill={skillName => applyDraftUpdate(insertSkillPrefix(props.draft, skillName))}
              onFocusComposer={() => inputRef.current?.focus()}
            />
            {!minimal && <ScreenshotButton captureKey={props.conversationKey}
              disabled={!props.captureEnabled || props.screenshots.length >= MAX_SCREENSHOT_ATTACHMENTS}
              onCapture={props.onCapture} onError={props.onCaptureError}/>}
            {!minimal && <SummaryExportButton key={props.conversationKey} timeline={timeline} activeTurn={activeTurn}
              historyPhase={props.historyPhase} onRetryHistory={props.onRetryHistory} loadingEarlier={props.loadingEarlier}
              onLoadEarlier={props.historyMore ? loadEarlier : undefined} onToast={props.onToast} />}
            <div style={{flex:1}}/>
            {!minimal && (() => {
              const sm = normalizeSkillsMode(props.skillsMode)
              const tip = sm === 'auto'
                ? tr('Skills 自动启用：任务将自动加载匹配的技能。点击切换为「自选」', 'Skills Auto: automatically loads matching skills. Click to switch to Ask.')
                : sm === 'ask'
                  ? tr('Skills 自选：模型想加载技能时会先询问你（省 token 且可控）。点击切换为「关闭」', 'Skills Ask: confirms before loading a skill. Click to switch to Off.')
                  : tr('Skills 已关闭：不注入技能索引，最省 token。点击切换为「自动启用」', 'Skills Off: skills disabled to save tokens. Click to switch to Auto.')
              return (
                <button
                  type="button"
                  className={`dsw-icon-btn skills-mode-btn skills-mode-${sm}`}
                  data-skills-mode={sm}
                  title={tip}
                  aria-label={tip}
                  onClick={() => props.onCycleSkillsMode?.()}
                >
                  <BookOpen size={15} aria-hidden="true" />
                </button>
              )
            })()}
            {!minimal && props.advisor && props.onAdvisorChange && props.onAdvisorOverride && <AdvisorMenu
              settings={props.advisor}
              sessionFile={props.advisorSessionFile || ''}
              overridden={props.advisorOverridden ?? false}
              onOverride={props.onAdvisorOverride}
              models={props.modelPicker.models}
              currentModel={props.modelPicker.currentModel}
              projects={props.projects || []}
              project={props.project}
              onChange={props.onAdvisorChange}
            />}
            {!minimal && props.contextRing && <ContextRing {...props.contextRing}/>}
            <ComposerModelPicker {...props.modelPicker}/>

            {!minimal && <button
              className={`dsw-icon-btn${props.memoryEnabled ? ' memory-on' : ''}`}
              title={props.memoryEnabled
                ? tr('工程记忆已启用（点击查看与编辑）', 'Project memory is on (click to review)')
                : tr('工程记忆已关闭（点击开启）', 'Project memory is off (click to enable)')}
              aria-pressed={props.memoryEnabled === true}
              onClick={props.onOpenMemory}
            ><Brain size={15} color={props.memoryEnabled ? 'var(--pix-status-ok)' : undefined}/></button>}

            <Slot name="conversation.input.activity" props={props.slotProps} />

            {props.streaming && !isBlueprint && !isPetCommand && <button className="dsw-icon-btn" title={tr('排期：当前任务完成后发送','Queue after this task')} disabled={(!props.draft.trim() && !hasMedia) || props.queue.length >= 6} onClick={props.onQueue}><CalendarClock size={16}/></button>}
            {(() => {
              // Ported from Pix `_update_send_btn_state`: while a task runs, the accent send
              // button STAYS (sends a steer / queues per the Enter preference); it only turns
              // into Stop when the composer is empty. With text present a separate red Stop
              // button appears so the running task can still be halted.
              const hasInput = Boolean(props.draft.trim()) || hasMedia
              const queuesOnEnter = props.preferences.enter_queues_while_running === true
              if (!props.streaming) {
                return <button
                  className="dsw-btn-primary composer-send-btn"
                  disabled={(!props.connected && !isBlueprint && !isPetCommand) || (props.compacting && !isPetCommand) || !hasInput}
                  onClick={() => void submitOrSlash()}
                  title={isBlueprint ? tr('预览蓝图上下文', 'Preview Blueprint context') : props.compacting ? tr('等待上下文压缩完成', 'Waiting for context compaction') : tr("发送消息 (Enter)", "Send message (Enter)")}
                >
                  <ArrowUp size={15} />
                </button>
              }
              if (!hasInput) {
                return <button
                  className="dsw-btn-primary composer-send-btn"
                  title={tr("停止当前正在运行的生成 (或在输入框输入文字以发送中途追问)", "Stop the running generation (or type in the box to send a mid-task follow-up)")}
                  aria-label={tr("停止生成","Stop generation")}
                  onClick={props.onAbort}
                >
                  <Square size={13} fill="currentColor" aria-hidden="true" />
                </button>
              }
              const sendTitle = queuesOnEnter
                ? tr("加入队列 (Enter) · 左 Ctrl+Enter 直接发送", "Queue (Enter) · Left Ctrl+Enter sends now")
                : tr("发送中途追问 (Enter) · 左 Ctrl+Enter 加入队列", "Send follow-up (Enter) · Left Ctrl+Enter queues")
              return <>
                <button
                  className="dsw-btn-secondary task-stop-button"
                  title={tr("停止生成","Stop generation")}
                  aria-label={tr("停止生成","Stop generation")}
                  onClick={props.onAbort}
                >
                  <Square size={13} fill="currentColor" aria-hidden="true" />
                </button>
                <button
                  className="dsw-btn-primary composer-send-btn"
                  disabled={!props.connected}
                  onClick={() => void submitOrSlash()}
                  title={sendTitle}
                >
                  <ArrowUp size={15} />
                </button>
              </>
            })()}
          </div>
        </div>
      </div>
      {previewImage && <PixDialog title={tr('查看原图', 'Full image preview')} onClose={() => setPreviewImage(null)}>
        <div className="pix-img-lightbox"><img src={previewImage} alt={tr('截图附件', 'Screenshot attachment')}/></div>
      </PixDialog>}
      {sketchOpen && (
        <SketchDialog
          onClose={() => { setSketchOpen(false); focusInputAtEnd() }}
          onAttach={file => props.onAttachFiles?.([file])}
        />
      )}
      {folderDialogOpen && (
        <PixDialog title={tr('选择文件夹作为上下文', 'Select Folder for Context')} onClose={() => setFolderDialogOpen(false)}>
          <form
            className="dsw-plugin-stack"
            onSubmit={e => {
              e.preventDefault()
              if (!folderDraftPath.trim()) return
              applyDraftUpdate(appendFolderPath(props.draft, folderDraftPath))
              setFolderDialogOpen(false)
            }}
          >
            <label htmlFor="pix-attach-folder-input">{tr('目录路径', 'Folder path')}</label>
            <input
              id="pix-attach-folder-input"
              className="dsw-input"
              placeholder={tr('输入要附带的目录路径', 'Enter a folder path to attach as context')}
              value={folderDraftPath}
              onChange={e => setFolderDraftPath(e.target.value)}
              autoFocus
            />
            <div className="dsw-row-gap" style={{ justifyContent: 'flex-end' }}>
              <button type="button" className="dsw-btn-secondary" onClick={() => setFolderDialogOpen(false)}>
                {tr('取消', 'Cancel')}
              </button>
              <button type="submit" className="dsw-btn-primary" disabled={!folderDraftPath.trim()}>
                {tr('添加目录', 'Attach folder')}
              </button>
            </div>
          </form>
        </PixDialog>
      )}
      {browserShot && (
        <BrowserCaptureDialog
          frame={browserShot}
          onClose={() => setBrowserShot(null)}
          onAttach={props.onCapture}
        />
      )}
      {ctxMenu && (
        <ComposerContextMenu
          x={ctxMenu.x}
          y={ctxMenu.y}
          hasSelection={ctxMenu.end > ctxMenu.start}
          hasText={props.draft.length > 0}
          onClose={() => setCtxMenu(null)}
          onUndo={() => inputRef.current?.undo()}
          onRedo={() => inputRef.current?.redo()}
          onCut={() => {
            const sel = props.draft.slice(ctxMenu.start, ctxMenu.end)
            void writeTextToClipboard(sel)
            inputRef.current?.replaceText('', false, ctxMenu.start, ctxMenu.end)
          }}
          onCopy={() => {
            const sel = props.draft.slice(ctxMenu.start, ctxMenu.end)
            void writeTextToClipboard(sel)
            inputRef.current?.focus()
          }}
          onPaste={() => void pasteFromContextMenu(false, ctxMenu.start, ctxMenu.end)}
          onPastePlainText={() => void pasteFromContextMenu(true, ctxMenu.start, ctxMenu.end)}
          onDelete={() => inputRef.current?.replaceText('', false, ctxMenu.start, ctxMenu.end)}
          onSelectAll={() => {
            const el = inputRef.current
            if (!el) return
            el.focus()
            el.select()
          }}
        />
      )}
      {queueMenu && (
        <div
          className="pix-ctx-menu"
          style={{ left: Math.min(queueMenu.x, window.innerWidth - 200), top: Math.min(queueMenu.y, window.innerHeight - 130) }}
          onMouseLeave={() => setQueueMenu(null)}
        >
          {props.onSendQueuedNow && (
            <button type="button" className="pix-ctx-item" onClick={() => { const idx = queueMenu.index; setQueueMenu(null); props.onSendQueuedNow?.(idx) }}>
              <span>{tr('直接发送', 'Send now')}</span>
            </button>
          )}
          {props.onEditQueued && (
            <button type="button" className="pix-ctx-item" onClick={() => { const idx = queueMenu.index; const q = props.queue[idx]; setQueueMenu(null); if (q) { props.onSetQueueEditing?.(true); setEditingQueue({ index: idx, text: q.text }) } }}>
              <span>{tr('修改排期内容', 'Edit queued task')}</span>
            </button>
          )}
          {props.onRecallQueued && (
            <button type="button" className="pix-ctx-item" onClick={() => { const idx = queueMenu.index; setQueueMenu(null); props.onRecallQueued?.(idx) }}>
              <span>{tr('撤回到输入框', 'Recall to input box')}</span>
            </button>
          )}
        </div>
      )}
      {editingQueue && (
        <PixDialog
          title={tr('修改排期内容', 'Edit queued task')}
          onClose={() => { setEditingQueue(null); props.onSetQueueEditing?.(false) }}
        >
          <form
            className="dsw-plugin-stack"
            onSubmit={e => {
              e.preventDefault()
              props.onEditQueued?.(editingQueue.index, editingQueue.text)
              setEditingQueue(null)
              props.onSetQueueEditing?.(false)
            }}
          >
            <label htmlFor="pix-edit-queue">{tr('修改内容（保留队列位置和附件）:', 'Edit message (keeps queue position and attachments):')}</label>
            <textarea
              id="pix-edit-queue"
              className="dsw-textarea"
              rows={6}
              value={editingQueue.text}
              onChange={e => setEditingQueue(prev => prev ? { ...prev, text: e.target.value } : null)}
              autoFocus
            />
            <div className="dsw-row-gap" style={{ justifyContent: 'flex-end' }}>
              <button type="button" className="dsw-btn-secondary" onClick={() => { setEditingQueue(null); props.onSetQueueEditing?.(false) }}>
                {tr('取消', 'Cancel')}
              </button>
              <button type="submit" className="dsw-btn-primary">
                {tr('保存', 'Save')}
              </button>
            </div>
          </form>
        </PixDialog>
      )}
    </div>
  )
}
