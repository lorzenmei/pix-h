import { useEffect, useState } from 'react'
import { Check, ChevronLeft, ChevronRight, Copy, RotateCcw, ZoomIn, ZoomOut } from 'lucide-react'
import { tr } from '../i18n'
import { PixDialog } from './PixDialog'
import './AttachmentBar.css'

export interface LightboxImageItem {
  id: string
  title: string
  src: string
  fallbackSrc?: string
  path?: string
  meta?: string
  badge?: string
}

const MIN_ZOOM = 0.25
const MAX_ZOOM = 4
const ZOOM_STEP = 0.25

function clampZoom(z: number): number {
  return Math.round(Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, z)) * 100) / 100
}

export async function copyToClipboard(text: string): Promise<boolean> {
  if (!text) return false
  try {
    const desktop = (window as Window & { pixDesktop?: { writeClipboardText?: (v: string) => Promise<void> } }).pixDesktop
    if (desktop?.writeClipboardText) {
      await desktop.writeClipboardText(text)
      return true
    }
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    return false
  }
}

/** Port of native Pix `ImageLightboxDialog`: wheel/button zoom, gallery navigation, click-to-copy path. */
export function ImageLightboxModal({
  items,
  index,
  onIndexChange,
  onClose,
}: {
  items: readonly LightboxImageItem[]
  index: number
  onIndexChange: (nextIndex: number) => void
  onClose: () => void
}) {
  const [zoom, setZoom] = useState(1)
  const [useFallback, setUseFallback] = useState(false)
  const [copied, setCopied] = useState(false)

  const safeIndex = items.length ? ((index % items.length) + items.length) % items.length : -1
  const current = safeIndex >= 0 ? items[safeIndex] : null

  useEffect(() => {
    setZoom(1)
    setUseFallback(false)
    setCopied(false)
  }, [current?.id])

  useEffect(() => {
    if (!current) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (items.length > 1 && e.key === 'ArrowLeft') {
        e.preventDefault()
        onIndexChange((safeIndex - 1 + items.length) % items.length)
      } else if (items.length > 1 && e.key === 'ArrowRight') {
        e.preventDefault()
        onIndexChange((safeIndex + 1) % items.length)
      } else if (e.key === '+' || e.key === '=') {
        e.preventDefault()
        setZoom(z => clampZoom(z + ZOOM_STEP))
      } else if (e.key === '-') {
        e.preventDefault()
        setZoom(z => clampZoom(z - ZOOM_STEP))
      } else if (e.key === '0') {
        e.preventDefault()
        setZoom(1)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [current, items.length, safeIndex, onIndexChange])

  if (!current) return null
  const activeSrc = useFallback && current.fallbackSrc ? current.fallbackSrc : current.src

  return (
    <PixDialog title={current.title} onClose={onClose}>
      <div className="pix-attach-lightbox">
        <div className="pix-attach-lightbox-toolbar">
          <div className="pix-attach-lightbox-zoom">
            <button
              type="button"
              className="dsw-icon-btn"
              title={tr('缩小 (-)', 'Zoom out (-)')}
              aria-label={tr('缩小', 'Zoom out')}
              disabled={zoom <= MIN_ZOOM}
              onClick={() => setZoom(z => clampZoom(z - ZOOM_STEP))}
            >
              <ZoomOut size={15} />
            </button>
            <button
              type="button"
              className="pix-attach-zoom-readout"
              title={tr('重置缩放 (0)', 'Reset zoom (0)')}
              onClick={() => setZoom(1)}
            >
              {Math.round(zoom * 100)}%
            </button>
            <button
              type="button"
              className="dsw-icon-btn"
              title={tr('放大 (+)', 'Zoom in (+)')}
              aria-label={tr('放大', 'Zoom in')}
              disabled={zoom >= MAX_ZOOM}
              onClick={() => setZoom(z => clampZoom(z + ZOOM_STEP))}
            >
              <ZoomIn size={15} />
            </button>
            {zoom !== 1 && (
              <button
                type="button"
                className="dsw-icon-btn"
                title={tr('适配窗口', 'Reset zoom')}
                aria-label={tr('适配窗口', 'Reset zoom')}
                onClick={() => setZoom(1)}
              >
                <RotateCcw size={14} />
              </button>
            )}
          </div>
          {items.length > 1 && (
            <span className="pix-attach-lightbox-size">
              {safeIndex + 1} / {items.length}
            </span>
          )}
        </div>

        <div
          className="pix-attach-lightbox-stage"
          onWheel={e => {
            if (!e.deltaY) return
            e.preventDefault()
            setZoom(z => clampZoom(z + (e.deltaY < 0 ? ZOOM_STEP : -ZOOM_STEP)))
          }}
        >
          {items.length > 1 && (
            <button
              type="button"
              className="dsw-icon-btn pix-attach-lightbox-nav"
              aria-label={tr('上一张', 'Previous image')}
              onClick={() => onIndexChange((safeIndex - 1 + items.length) % items.length)}
            >
              <ChevronLeft size={18} />
            </button>
          )}
          <div className="pix-attach-lightbox-viewport">
            <img
              className="pix-attach-lightbox-img"
              src={activeSrc}
              alt={current.title}
              style={zoom === 1 ? undefined : { width: `${Math.round(zoom * 100)}%`, maxWidth: 'none', maxHeight: 'none' }}
              onError={() => {
                if (!useFallback && current.fallbackSrc) setUseFallback(true)
              }}
            />
          </div>
          {items.length > 1 && (
            <button
              type="button"
              className="dsw-icon-btn pix-attach-lightbox-nav"
              aria-label={tr('下一张', 'Next image')}
              onClick={() => onIndexChange((safeIndex + 1) % items.length)}
            >
              <ChevronRight size={18} />
            </button>
          )}
        </div>

        <div className="pix-attach-lightbox-meta">
          {current.path ? (
            <button
              type="button"
              className="pix-attach-path-copy"
              title={tr('点击复制路径', 'Click to copy path') + `\n${current.path}`}
              onClick={() => {
                void copyToClipboard(current.path!).then(ok => {
                  if (ok) {
                    setCopied(true)
                    window.setTimeout(() => setCopied(false), 1600)
                  }
                })
              }}
            >
              <span className="pix-attach-lightbox-path">{current.path}</span>
              {copied ? <Check size={13} className="pix-attach-copied-icon" /> : <Copy size={13} />}
            </button>
          ) : (
            <span className="pix-attach-lightbox-size">{current.meta || ''}</span>
          )}
          <div className="pix-attach-lightbox-tags">
            {current.path && current.meta && <span className="pix-attach-lightbox-size">{current.meta}</span>}
            {current.badge && <span className="pix-attach-chip-badge">{current.badge}</span>}
          </div>
        </div>
      </div>
    </PixDialog>
  )
}
