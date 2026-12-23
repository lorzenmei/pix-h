import { useEffect, useRef, useState, type PointerEvent } from 'react'
import { tr, useLanguage } from '../i18n'
import { PixDialog } from './PixDialog'
import type { ScreenshotAttachment } from './ScreenshotButton'

interface BrowserFrame {
  canvas: HTMLCanvasElement
  url: string
  width: number
  height: number
}

type NormRect = [number, number, number, number]

export async function captureBrowserDisplayFrame(): Promise<BrowserFrame | null> {
  const getDisplayMedia = navigator.mediaDevices?.getDisplayMedia?.bind(navigator.mediaDevices)
  if (!getDisplayMedia) return null
  const stream = await getDisplayMedia({ video: { cursor: 'never' } as MediaTrackConstraints, audio: false })
  try {
    const video = document.createElement('video')
    video.srcObject = stream
    video.muted = true
    video.playsInline = true
    await video.play()
    if (video.readyState < 2) {
      await new Promise<void>(resolve => { video.onloadeddata = () => resolve() })
    }
    const width = Math.max(1, video.videoWidth || 1280)
    const height = Math.max(1, video.videoHeight || 720)
    const canvas = document.createElement('canvas')
    canvas.width = width
    canvas.height = height
    const ctx = canvas.getContext('2d')
    if (!ctx) return null
    ctx.drawImage(video, 0, 0, width, height)
    return { canvas, url: canvas.toDataURL('image/png'), width, height }
  } finally {
    for (const track of stream.getTracks()) track.stop()
  }
}

export function BrowserCaptureDialog({
  frame,
  onClose,
  onAttach,
}: {
  frame: BrowserFrame
  onClose: () => void
  onAttach: (shot: ScreenshotAttachment) => void
}) {
  useLanguage()
  const surfaceRef = useRef<HTMLDivElement>(null)
  const dragStartRef = useRef<[number, number] | null>(null)
  const [rect, setRect] = useState<NormRect>([0, 0, 1, 1])

  useEffect(() => () => { dragStartRef.current = null }, [])

  function toNorm(e: PointerEvent<HTMLDivElement>): [number, number] {
    const box = surfaceRef.current?.getBoundingClientRect()
    if (!box || !box.width || !box.height) return [0, 0]
    const clamp = (n: number) => Math.max(0, Math.min(1, n))
    return [clamp((e.clientX - box.left) / box.width), clamp((e.clientY - box.top) / box.height)]
  }

  function handleAttach() {
    const [l, t, r, b] = rect
    const sx = Math.floor(l * frame.width)
    const sy = Math.floor(t * frame.height)
    const sw = Math.max(1, Math.ceil(r * frame.width) - sx)
    const sh = Math.max(1, Math.ceil(b * frame.height) - sy)
    const out = document.createElement('canvas')
    out.width = sw
    out.height = sh
    const ctx = out.getContext('2d')
    if (!ctx) return
    ctx.drawImage(frame.canvas, sx, sy, sw, sh, 0, 0, sw, sh)
    const b64 = out.toDataURL('image/png').split(',', 2)[1] || ''
    if (!b64) return
    onAttach({ mimeType: 'image/png', data: b64, width: sw, height: sh })
    onClose()
  }

  const [left, top, right, bottom] = rect
  const selW = Math.max(1, Math.ceil(right * frame.width) - Math.floor(left * frame.width))
  const selH = Math.max(1, Math.ceil(bottom * frame.height) - Math.floor(top * frame.height))

  return (
    <PixDialog title={tr('截图预览', 'Screenshot Preview')} onClose={onClose}>
      <div className="dsw-plugin-stack">
        <div
          ref={surfaceRef}
          style={{ position: 'relative', userSelect: 'none', touchAction: 'none', cursor: 'crosshair', alignSelf: 'center', maxWidth: '100%' }}
          onDoubleClick={() => setRect([0, 0, 1, 1])}
          onPointerDown={e => {
            if (e.button !== 0) return
            e.currentTarget.setPointerCapture(e.pointerId)
            const p = toNorm(e)
            dragStartRef.current = p
            setRect([p[0], p[1], p[0], p[1]])
          }}
          onPointerMove={e => {
            const s = dragStartRef.current
            if (!s) return
            const p = toNorm(e)
            setRect([Math.min(s[0], p[0]), Math.min(s[1], p[1]), Math.max(s[0], p[0]), Math.max(s[1], p[1])])
          }}
          onPointerUp={e => {
            const s = dragStartRef.current
            if (!s) return
            dragStartRef.current = null
            if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId)
            const p = toNorm(e)
            const next: NormRect = [Math.min(s[0], p[0]), Math.min(s[1], p[1]), Math.max(s[0], p[0]), Math.max(s[1], p[1])]
            if (next[2] - next[0] < 0.01 || next[3] - next[1] < 0.01) setRect([0, 0, 1, 1])
            else setRect(next)
          }}
        >
          <img src={frame.url} alt={tr('截图附件', 'Screenshot attachment')} draggable={false} style={{ display: 'block', maxWidth: '100%', maxHeight: '60vh', borderRadius: 6 }} />
          <div
            style={{
              position: 'absolute',
              left: `${left * 100}%`,
              top: `${top * 100}%`,
              width: `${(right - left) * 100}%`,
              height: `${(bottom - top) * 100}%`,
              border: '2px solid var(--dsw-alias-accent)',
              boxShadow: '0 0 0 9999px rgba(0,0,0,0.45)',
              pointerEvents: 'none',
            }}
          />
        </div>
        <div className="dsw-row-between">
          <span className="dsw-muted">{selW} × {selH} px</span>
          <div className="dsw-row-gap">
            <button type="button" className="dsw-btn-secondary" onClick={() => setRect([0, 0, 1, 1])}>
              {tr('选取整屏', 'Whole screen')}
            </button>
            <button type="button" className="dsw-btn-secondary" onClick={onClose}>
              {tr('取消', 'Cancel')}
            </button>
            <button type="button" className="dsw-btn-primary" onClick={handleAttach}>
              {tr('添加到对话', 'Attach to chat')}
            </button>
          </div>
        </div>
      </div>
    </PixDialog>
  )
}
