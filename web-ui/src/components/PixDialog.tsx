import { useEffect, useRef, type ReactNode } from 'react'
import { X } from 'lucide-react'

export function PixDialog({ title, onClose, children, headerAction }: {
  title: string; onClose: () => void; children: ReactNode; headerAction?: ReactNode
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => { const el = ref.current!; el.showModal(); return () => el.close() }, [])
  return <dialog ref={ref} className="pix-dialog" aria-label={title}
    onCancel={e => { e.preventDefault(); onClose() }}>
    <header>
      <strong>{title}</strong>
      {headerAction}
      <button type="button" className="dsw-icon-btn" aria-label="关闭" onClick={onClose}><X size={16}/></button>
    </header>
    <div className="pix-dialog-body">{children}</div>
  </dialog>
}
