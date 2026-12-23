import {
  BarChart3,
  Camera,
  FileSpreadsheet,
  FileText,
  Folder,
  Goal,
  Lightbulb,
  Workflow,
  Monitor,
  Palette,
  Paperclip,
  Pencil,
  Plus,
  Presentation,
  Puzzle,
} from 'lucide-react'
import {
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent,
  type RefObject,
} from 'react'
import { apiGet } from '../api/client'
import { tr, useLanguage } from '../i18n'
import {
  defaultComposerAddContext,
  type ComposerAddContext,
  type ComposerSkillItem,
} from './composerAddData'
import './ComposerAddPopup.css'

export interface ComposerAddPopupProps {
  anchorRef?: RefObject<HTMLElement | null>
  currentModel?: { provider?: string; id?: string } | null
  screenshotDisabled?: boolean
  nativeScreenshotSupported?: boolean
  onAttachFiles: () => void
  onScreenshot: () => void
  onSketch: () => void
  onAttachFolder: () => void
  onInsertGoal: () => void
  onInsertPlan: () => void
  onBlueprint?: () => void
  onInsertSkill: (skillName: string) => void
  onFocusComposer?: () => void
}

function SkillRowIcon({ icon }: { icon: string }) {
  if (icon === 'monitor') return <Monitor size={16} aria-hidden="true" />
  if (icon === 'file-text') return <FileText size={16} aria-hidden="true" />
  if (icon === 'file-spreadsheet') return <FileSpreadsheet size={16} aria-hidden="true" />
  if (icon === 'presentation') return <Presentation size={16} aria-hidden="true" />
  if (icon === 'bar-chart') return <BarChart3 size={16} aria-hidden="true" />
  if (icon === 'palette') return <Palette size={16} aria-hidden="true" />
  return <Puzzle size={16} aria-hidden="true" />
}

export function ComposerAddPopup(props: ComposerAddPopupProps) {
  useLanguage()
  const rootRef = useRef<HTMLDivElement>(null)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const panelRef = useRef<HTMLDivElement>(null)
  const firstItemRef = useRef<HTMLButtonElement>(null)
  const menuId = useId()
  const [open, setOpen] = useState(false)
  const [activeIndex, setActiveIndex] = useState(0)
  const [position, setPosition] = useState<CSSProperties>()
  const [ctx, setCtx] = useState<ComposerAddContext>(() => defaultComposerAddContext())

  useEffect(() => {
    if (!open) return
    let alive = true
    const provider = props.currentModel?.provider || ''
    const model = props.currentModel?.id || ''
    const qs = `?provider=${encodeURIComponent(provider)}&model=${encodeURIComponent(model)}`
    apiGet<ComposerAddContext>(`/api/composer/add-menu${qs}`)
      .then(data => {
        if (alive && data && data.caps) setCtx(data)
      })
      .catch(() => {})
    return () => { alive = false }
  }, [open, props.currentModel?.provider, props.currentModel?.id])

  useLayoutEffect(() => {
    if (!open) return
    function place() {
      const anchor = props.anchorRef?.current ?? triggerRef.current
      const triggerRect = triggerRef.current?.getBoundingClientRect()
      const anchorRect = anchor?.getBoundingClientRect() ?? triggerRect
      if (!anchorRect || !triggerRect) return
      const vw = document.documentElement.clientWidth
      const vh = document.documentElement.clientHeight
      const topRoom = anchorRect.top - 8
      const bottomRoom = vh - anchorRect.bottom - 8
      const placeAbove = topRoom >= 220 || topRoom >= bottomRoom
      const width = Math.min(Math.max(520, anchorRect.width), Math.max(260, vw - 24))
      const left = Math.max(12, Math.min(anchorRect.left, vw - width - 12))
      const maxHeight = Math.max(180, Math.min(350, (placeAbove ? topRoom : bottomRoom) - 8))
      setPosition({
        width,
        left,
        maxHeight,
        ...(placeAbove ? { bottom: vh - anchorRect.top + 8 } : { top: anchorRect.bottom + 8 }),
      })
    }
    place()
    setActiveIndex(0)
    firstItemRef.current?.focus({ preventScroll: true })
    window.addEventListener('resize', place)
    return () => window.removeEventListener('resize', place)
  }, [open, props.anchorRef])

  useEffect(() => {
    if (!open) return
    const onPointerDown = (e: PointerEvent) => {
      if (e.target instanceof Node && !rootRef.current?.contains(e.target)) {
        setOpen(false)
      }
    }
    document.addEventListener('pointerdown', onPointerDown, true)
    return () => document.removeEventListener('pointerdown', onPointerDown, true)
  }, [open])

  const allSkills: ComposerSkillItem[] = useMemo(
    () => [...(ctx.featured_skills || []), ...(ctx.local_skills || [])],
    [ctx.featured_skills, ctx.local_skills],
  )

  const supportsImage = Boolean(ctx.supports_image)
  const capSummary = ctx.cap_summary || 'Vision ✓ · PDF ✓ · Audio ✓ · Video ✓'
  const filesSub = supportsImage
    ? `${tr('当前模型支持', 'Current model supports')}: ${capSummary}`
    : `${tr('支持所有媒体附件', 'All media attachments supported')} (${capSummary} · ${tr('非原生模态由 Subagent 自动分析', 'Non-native modalities analyzed via Subagent')})`
  const screenshotSub = supportsImage
    ? tr('拖拽框选屏幕区域并作为图片附带 (双击整屏)', 'Drag to capture screen region and attach as image (double-click for full screen)')
    : tr('截屏并通过 Vision Subagent 自动提取视觉内容与文字 (双击整屏)', 'Capture screen region & extract via Vision Subagent (double-click for full screen)')
  const sketchSub = supportsImage
    ? tr('打开画板绘制草图并作为图片附带 (Draw a sketch)', 'Draw a sketch')
    : tr('绘制草图并通过 Vision Subagent 自动分析提取 (Draw a sketch)', 'Draw a sketch & analyze via Vision Subagent')

  function closePopup(restoreFocus = false) {
    setOpen(false)
    if (restoreFocus) {
      if (props.onFocusComposer) props.onFocusComposer()
      else triggerRef.current?.focus({ preventScroll: true })
    }
  }

  function handleKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    if (e.nativeEvent.isComposing) return
    if (!open) {
      if (e.target === triggerRef.current && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) {
        e.preventDefault()
        setOpen(true)
      }
      return
    }
    if (e.key === 'Escape') {
      e.preventDefault()
      e.stopPropagation()
      closePopup(true)
      return
    }
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return
    e.preventDefault()
    const buttons = Array.from(panelRef.current?.querySelectorAll<HTMLButtonElement>('.pix-add-item:not(:disabled)') ?? [])
    if (!buttons.length) return
    const curEl = document.activeElement instanceof HTMLButtonElement ? document.activeElement : null
    const cur = curEl ? buttons.indexOf(curEl) : -1
    let next = 0
    if (e.key === 'Home') next = 0
    else if (e.key === 'End') next = buttons.length - 1
    else if (e.key === 'ArrowDown') next = cur < 0 ? 0 : (cur + 1) % buttons.length
    else next = cur <= 0 ? buttons.length - 1 : cur - 1
    buttons[next]?.focus()
    buttons[next]?.scrollIntoView({ block: 'nearest' })
  }

  const triggerTitle = tr(
    '点击打开多功能添加菜单 (文件 / 目标 / 规划模式 / 手绘草图 / 插件与技能)',
    'Add files, folders, goal, plan mode, sketch, or plugins/skills',
  )

  return (
    <div
      className="pix-add-root composer-add"
      ref={rootRef}
      onKeyDown={handleKeyDown}
      onBlur={e => {
        if (e.relatedTarget instanceof Node && !e.currentTarget.contains(e.relatedTarget)) {
          setOpen(false)
        }
      }}
    >
      <button
        ref={triggerRef}
        type="button"
        className="dsw-icon-btn pix-add-trigger"
        aria-label={tr('添加与拓展', 'Add and extensions')}
        title={triggerTitle}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        onClick={() => setOpen(v => !v)}
      >
        <Plus size={18} aria-hidden="true" />
      </button>

      {open && (
        <div
          id={menuId}
          ref={panelRef}
          className="pix-add-popup"
          style={position}
          role="dialog"
          aria-label={tr('添加与拓展', 'Add and extensions')}
        >
          <div className="pix-add-scroll" role="menu">
            <div className="pix-add-section">{tr('添加', 'Add')}</div>

            <button
              ref={firstItemRef}
              type="button"
              role="menuitem"
              className="pix-add-item"
              data-active={activeIndex === 0}
              onMouseEnter={() => setActiveIndex(0)}
              onFocus={() => setActiveIndex(0)}
              onClick={() => {
                setOpen(false)
                props.onAttachFiles()
              }}
            >
              <span className="pix-add-item-icon"><Paperclip size={16} aria-hidden="true" /></span>
              <span className="pix-add-item-title">{tr('文件与多模态附件', 'Files and multimodal attachments')}</span>
              <span className="pix-add-item-sub" title={filesSub}>{filesSub}</span>
            </button>

            <button
              type="button"
              role="menuitem"
              className="pix-add-item"
              data-active={activeIndex === 1}
              disabled={props.screenshotDisabled}
              {...(props.nativeScreenshotSupported ? { 'data-pix-screenshot-trigger': '' } : {})}
              onMouseEnter={() => setActiveIndex(1)}
              onFocus={() => setActiveIndex(1)}
              onClick={e => {
                if (props.screenshotDisabled) return
                if (props.nativeScreenshotSupported && !e.nativeEvent.isTrusted) return
                props.onScreenshot()
                setOpen(false)
              }}
            >
              <span className="pix-add-item-icon"><Camera size={16} aria-hidden="true" /></span>
              <span className="pix-add-item-title">{tr('屏幕截图 (Screenshot)', 'Screenshot')}</span>
              <span className="pix-add-item-sub" title={screenshotSub}>{screenshotSub}</span>
            </button>

            <button
              type="button"
              role="menuitem"
              className="pix-add-item"
              data-active={activeIndex === 2}
              onMouseEnter={() => setActiveIndex(2)}
              onFocus={() => setActiveIndex(2)}
              onClick={() => {
                setOpen(false)
                props.onSketch()
              }}
            >
              <span className="pix-add-item-icon"><Pencil size={16} aria-hidden="true" /></span>
              <span className="pix-add-item-title">{tr('手绘草图 (Sketch)', 'Sketch')}</span>
              <span className="pix-add-item-sub" title={sketchSub}>{sketchSub}</span>
            </button>

            <button
              type="button"
              role="menuitem"
              className="pix-add-item"
              data-active={activeIndex === 3}
              onMouseEnter={() => setActiveIndex(3)}
              onFocus={() => setActiveIndex(3)}
              onClick={() => {
                setOpen(false)
                props.onAttachFolder()
              }}
            >
              <span className="pix-add-item-icon"><Folder size={16} aria-hidden="true" /></span>
              <span className="pix-add-item-title">{tr('添加文件夹', 'Attach folder')}</span>
              <span className="pix-add-item-sub">{tr('附带整个目录路径供 Agent 分析', 'Include a folder path for context')}</span>
            </button>

            <button
              type="button"
              role="menuitem"
              className="pix-add-item"
              data-active={activeIndex === 4}
              onMouseEnter={() => setActiveIndex(4)}
              onFocus={() => setActiveIndex(4)}
              onClick={() => {
                setOpen(false)
                props.onInsertGoal()
              }}
            >
              <span className="pix-add-item-icon"><Goal size={16} aria-hidden="true" /></span>
              <span className="pix-add-item-title">{tr('目标 (Goal)', 'Goal')}</span>
              <span className="pix-add-item-sub">{tr('在输入框添加 $goal 前缀，输入任务目标', 'Insert $goal in the message box to describe your goal')}</span>
            </button>

            <button
              type="button"
              role="menuitem"
              className="pix-add-item"
              data-active={activeIndex === 5}
              onMouseEnter={() => setActiveIndex(5)}
              onFocus={() => setActiveIndex(5)}
              onClick={() => {
                setOpen(false)
                props.onInsertPlan()
              }}
            >
              <span className="pix-add-item-icon"><Lightbulb size={16} aria-hidden="true" /></span>
              <span className="pix-add-item-title">{tr('规划模式 (Plan mode)', 'Plan mode')}</span>
              <span className="pix-add-item-sub">{tr('在输入框添加 $plan 前缀，先规划再执行', 'Insert $plan in the message box to plan before making edits')}</span>
            </button>

            {props.onBlueprint && <button type="button" role="menuitem" className="pix-add-item"
              data-active={activeIndex === 6} onMouseEnter={() => setActiveIndex(6)} onFocus={() => setActiveIndex(6)}
              onClick={() => { setOpen(false); props.onBlueprint?.() }}>
              <span className="pix-add-item-icon"><Workflow size={16} aria-hidden="true" /></span>
              <span className="pix-add-item-title">{tr('从对话生成蓝图', 'Draft Blueprint from chat')}</span>
              <span className="pix-add-item-sub">{tr('预览上下文，审核后再执行', 'Preview context and review before launch')}</span>
            </button>}
            <div className="pix-add-section">{tr('插件与技能 (Plugins)', 'Plugins')}</div>

            {allSkills.map((skill, idx) => {
              const rowIndex = (props.onBlueprint ? 7 : 6) + idx
              return (
                <button
                  key={skill.name}
                  type="button"
                  role="menuitem"
                  className="pix-add-item"
                  data-active={activeIndex === rowIndex}
                  onMouseEnter={() => setActiveIndex(rowIndex)}
                  onFocus={() => setActiveIndex(rowIndex)}
                  onClick={() => {
                    setOpen(false)
                    props.onInsertSkill(skill.name)
                  }}
                >
                  <span className="pix-add-item-icon"><SkillRowIcon icon={skill.icon} /></span>
                  <span className="pix-add-item-title">{skill.title}</span>
                  {skill.description && (
                    <span className="pix-add-item-sub" title={skill.description}>{skill.description}</span>
                  )}
                </button>
              )
            })}
          </div>
        </div>
      )}
    </div>
  )
}
