import { useCallback, useEffect, useRef, useState, type PointerEvent } from 'react'
import { tr, useLanguage } from '../i18n'
import { PixDialog } from './PixDialog'
import './SketchDialog.css'

const SKETCH_WIDTH = 680
const SKETCH_HEIGHT = 420
const PEN_WIDTH = 3
const CANVAS_BG = '#181a1f'

const PEN_COLORS = [
  { label: 'Blue', hex: '#38bdf8' },
  { label: 'Green', hex: '#4ade80' },
  { label: 'Red', hex: '#f87171' },
  { label: 'Yellow', hex: '#facc15' },
  { label: 'White', hex: '#f3f4f6' },
] as const

interface Point {
  x: number
  y: number
}

interface Stroke {
  color: string
  width: number
  points: Point[]
}

export interface SketchDialogProps {
  onClose: () => void
  onAttach: (file: File) => void
}

function drawCanvas(canvas: HTMLCanvasElement | null, strokes: readonly Stroke[], live: Stroke | null) {
  if (!canvas) return
  const ctx = canvas.getContext('2d')
  if (!ctx) return
  ctx.fillStyle = CANVAS_BG
  ctx.fillRect(0, 0, SKETCH_WIDTH, SKETCH_HEIGHT)
  const list = live ? [...strokes, live] : strokes
  for (const stroke of list) {
    if (!stroke.points.length) continue
    ctx.strokeStyle = stroke.color
    ctx.fillStyle = stroke.color
    ctx.lineWidth = stroke.width
    ctx.lineCap = 'round'
    ctx.lineJoin = 'round'
    if (stroke.points.length === 1) {
      ctx.beginPath()
      ctx.arc(stroke.points[0].x, stroke.points[0].y, stroke.width / 2, 0, Math.PI * 2)
      ctx.fill()
      continue
    }
    ctx.beginPath()
    ctx.moveTo(stroke.points[0].x, stroke.points[0].y)
    for (let i = 1; i < stroke.points.length; i++) {
      ctx.lineTo(stroke.points[i].x, stroke.points[i].y)
    }
    ctx.stroke()
  }
}

export function SketchDialog({ onClose, onAttach }: SketchDialogProps) {
  useLanguage()
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const [penColor, setPenColor] = useState<string>(PEN_COLORS[0].hex)
  const [strokes, setStrokes] = useState<Stroke[]>([])
  const [saving, setSaving] = useState(false)
  const liveStrokeRef = useRef<{ pointerId: number; stroke: Stroke } | null>(null)

  const redraw = useCallback((list: readonly Stroke[], live: Stroke | null = null) => {
    drawCanvas(canvasRef.current, list, live)
  }, [])

  useEffect(() => {
    redraw(strokes, liveStrokeRef.current?.stroke ?? null)
  }, [strokes, redraw])

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === 'z') {
        e.preventDefault()
        setStrokes(prev => prev.slice(0, -1))
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [])

  function toCanvasPoint(e: PointerEvent<HTMLCanvasElement>): Point {
    const rect = e.currentTarget.getBoundingClientRect()
    const scaleX = rect.width > 0 ? SKETCH_WIDTH / rect.width : 1
    const scaleY = rect.height > 0 ? SKETCH_HEIGHT / rect.height : 1
    return {
      x: Math.max(0, Math.min(SKETCH_WIDTH, (e.clientX - rect.left) * scaleX)),
      y: Math.max(0, Math.min(SKETCH_HEIGHT, (e.clientY - rect.top) * scaleY)),
    }
  }

  function handlePointerDown(e: PointerEvent<HTMLCanvasElement>) {
    if (e.button !== 0 || liveStrokeRef.current) return
    e.currentTarget.setPointerCapture(e.pointerId)
    const stroke: Stroke = { color: penColor, width: PEN_WIDTH, points: [toCanvasPoint(e)] }
    liveStrokeRef.current = { pointerId: e.pointerId, stroke }
    redraw(strokes, stroke)
  }

  function handlePointerMove(e: PointerEvent<HTMLCanvasElement>) {
    const active = liveStrokeRef.current
    if (!active || active.pointerId !== e.pointerId) return
    active.stroke.points.push(toCanvasPoint(e))
    redraw(strokes, active.stroke)
  }

  function commitLiveStroke(e: PointerEvent<HTMLCanvasElement>) {
    const active = liveStrokeRef.current
    if (!active || active.pointerId !== e.pointerId) return
    liveStrokeRef.current = null
    if (e.currentTarget.hasPointerCapture(e.pointerId)) {
      e.currentTarget.releasePointerCapture(e.pointerId)
    }
    const finished = active.stroke
    if (finished.points.length) {
      setStrokes(prev => [...prev, finished])
    }
  }

  function handleSave() {
    const canvas = canvasRef.current
    if (!canvas || saving) return
    setSaving(true)
    redraw(strokes, null)
    canvas.toBlob(blob => {
      setSaving(false)
      if (!blob) return
      const file = new File([blob], `sketch-${Date.now()}.png`, { type: 'image/png' })
      onAttach(file)
      onClose()
    }, 'image/png')
  }

  return (
    <PixDialog title={tr('绘制草图 (Sketch)', 'Draw a Sketch')} onClose={onClose}>
      <div className="pix-sketch-wrap">
        <div className="pix-sketch-toolbar" role="toolbar" aria-label={tr('画板工具栏', 'Sketch toolbar')}>
          {PEN_COLORS.map(({ label, hex }) => (
            <button
              key={hex}
              type="button"
              className="pix-sketch-color"
              style={{ color: hex }}
              aria-pressed={penColor === hex}
              onClick={() => setPenColor(hex)}
            >
              <span className="pix-sketch-dot" aria-hidden="true" />
              <span>{label}</span>
            </button>
          ))}
          <span className="pix-sketch-spacer" />
          <button
            type="button"
            className="dsw-btn-secondary"
            disabled={!strokes.length || saving}
            onClick={() => setStrokes(prev => prev.slice(0, -1))}
          >
            {tr('撤销', 'Undo')}
          </button>
          <button
            type="button"
            className="dsw-btn-secondary"
            disabled={!strokes.length || saving}
            onClick={() => setStrokes([])}
          >
            {tr('清空', 'Clear')}
          </button>
        </div>

        <canvas
          ref={canvasRef}
          width={SKETCH_WIDTH}
          height={SKETCH_HEIGHT}
          className="pix-sketch-canvas"
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={commitLiveStroke}
          onPointerCancel={commitLiveStroke}
        />

        <div className="pix-sketch-footer">
          <button type="button" className="dsw-btn-secondary" onClick={onClose}>
            {tr('取消', 'Cancel')}
          </button>
          <button type="button" className="dsw-btn-primary" disabled={saving} onClick={handleSave}>
            {saving ? tr('正在保存草图', 'Saving sketch') : tr('添加草图附件', 'Attach Sketch')}
          </button>
        </div>
      </div>
    </PixDialog>
  )
}
