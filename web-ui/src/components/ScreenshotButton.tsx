import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { Camera, Eye, X } from 'lucide-react'
import { tr, useLanguage } from '../i18n'
import { ImageLightboxModal, type LightboxImageItem } from './AttachmentPreviewModal'
import './ScreenshotButton.css'

export const MAX_SCREENSHOT_ATTACHMENTS = 6
const MAX_EDGE = 8192
const MAX_BASE64_LENGTH = 4 * Math.ceil((15 * 1024 * 1024) / 3)

export interface ScreenshotAttachment {
  mimeType: 'image/png'
  data: string
  width: number
  height: number
}

export type CaptureResult = ScreenshotAttachment | { error: 'unavailable' } | null
export type ScreenshotBridge = { captureScreenshot?: (language: string, theme: string | undefined) => Promise<CaptureResult> }

export function toPromptImages(screenshots: readonly ScreenshotAttachment[]) {
  return screenshots.map(({ mimeType, data }) => ({ type: 'image' as const, mimeType, data }))
}

export function isScreenshot(result: CaptureResult): result is ScreenshotAttachment {
  return result !== null && 'data' in result && result.mimeType === 'image/png' &&
    typeof result.data === 'string' && result.data.length <= MAX_BASE64_LENGTH &&
    result.data.startsWith('iVBORw0KGgo') && /^[A-Za-z0-9+/]+={0,2}$/.test(result.data) &&
    [result.width, result.height].every(n => Number.isInteger(n) && n > 0 && n <= MAX_EDGE)
}

interface ScreenshotButtonProps {
  captureKey: number | string
  disabled?: boolean
  onCapture: (screenshot: ScreenshotAttachment) => void
  onError: (message: string) => void
}

export function ScreenshotButton({ captureKey, disabled, onCapture, onError }: ScreenshotButtonProps) {
  const language = useLanguage()
  // App's existing window declaration does not need to change for this optional bridge.
  const desktop = (window as Window & { pixDesktop?: ScreenshotBridge }).pixDesktop
  const scope = useRef(0)
  const pending = useRef(false)
  const mounted = useRef(false)
  const [busy, setBusy] = useState(false)
  useLayoutEffect(() => () => { scope.current++ }, [captureKey])
  useLayoutEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  async function capture() {
    if (disabled || pending.current || !desktop?.captureScreenshot) return
    const startedIn = scope.current
    pending.current = true
    setBusy(true)
    const error = () => onError(tr('无法截取屏幕，请重试。', 'Could not capture the screen. Please try again.'))
    try {
      const result = await desktop.captureScreenshot(language, document.documentElement.dataset.theme)
      if (scope.current !== startedIn || result === null) return
      if (isScreenshot(result)) onCapture(result)
      else error()
    } catch {
      if (scope.current === startedIn) error()
    } finally {
      pending.current = false
      // Reset the button on conversation changes, but not on an unmounted component.
      if (mounted.current) setBusy(false)
    }
  }

  useEffect(() => {
    if (!desktop?.captureScreenshot || disabled) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (!event.isTrusted || event.defaultPrevented || event.repeat || event.isComposing ||
          !event.ctrlKey || !event.altKey || event.shiftKey || event.metaKey || event.getModifierState('AltGraph') ||
          (event.code !== 'KeyS' && event.key.toLowerCase() !== 's')) return
      event.preventDefault()
      void capture()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  })

  if (!desktop?.captureScreenshot) return null
  const label = tr('截屏并插入图片 (Ctrl+Alt+S)', 'Capture Screenshot & Insert (Ctrl+Alt+S)')
  return <button type="button" className="dsw-icon-btn" title={label} aria-label={label}
    aria-keyshortcuts="Control+Alt+S" data-pix-screenshot-trigger="" disabled={disabled || busy}
    onClick={event => { if (event.nativeEvent.isTrusted) void capture() }}>
    <Camera size={16} aria-hidden="true" />
  </button>
}

export function ScreenshotDraft({ screenshots, onRemove }: {
  screenshots: readonly ScreenshotAttachment[]
  onRemove: (index: number) => void
}) {
  useLanguage()
  const [previewIdx, setPreviewIdx] = useState<number | null>(null)
  const items = useMemo<LightboxImageItem[]>(
    () =>
      screenshots.map(({ data, width, height }, index) => ({
        id: `shot-${index}-${width}x${height}-${data.slice(0, 24)}`,
        title: `${tr('截图预览', 'Screenshot Preview')} ${index + 1}`,
        src: `data:image/png;base64,${data}`,
        meta: `${width} × ${height}`,
        badge: 'PNG',
      })),
    [screenshots],
  )

  useEffect(() => {
    if (previewIdx !== null && previewIdx >= screenshots.length) {
      setPreviewIdx(screenshots.length ? screenshots.length - 1 : null)
    }
  }, [previewIdx, screenshots.length])

  if (!screenshots.length) return null
  return (
    <>
      <ul className="screenshot-draft" aria-label={tr('截图附件', 'Screenshot attachments')}>
        {screenshots.map(({ data, width, height }, index) => {
          const label = `${tr('截图', 'Screenshot')} ${index + 1} · ${width} × ${height}`
          const preview = `${tr('预览截图', 'Preview screenshot')} ${index + 1}`
          const remove = `${tr('移除截图', 'Remove screenshot')} ${index + 1}`
          return <li key={index} title={label}>
            <button
              type="button"
              className="screenshot-thumb-trigger"
              onClick={() => setPreviewIdx(index)}
              aria-label={preview}
            >
              <img src={`data:image/png;base64,${data}`} alt={label} />
            </button>
            <button
              type="button"
              className="screenshot-preview-btn"
              onClick={() => setPreviewIdx(index)}
              title={preview}
              aria-label={preview}
            >
              <Eye size={12} aria-hidden="true" />
            </button>
            <button
              type="button"
              className="screenshot-remove-btn"
              onClick={() => onRemove(index)}
              title={remove}
              aria-label={remove}
            >
              <X size={13} aria-hidden="true" />
            </button>
          </li>
        })}
      </ul>
      {previewIdx !== null && previewIdx < items.length && (
        <ImageLightboxModal
          items={items}
          index={previewIdx}
          onIndexChange={setPreviewIdx}
          onClose={() => setPreviewIdx(null)}
        />
      )}
    </>
  )
}
