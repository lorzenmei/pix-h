import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from 'react'
import { tr, useLanguage } from '../i18n'

export interface ComposerContextMenuProps {
  x: number
  y: number
  hasSelection: boolean
  hasText: boolean
  onClose: () => void
  onUndo: () => void
  onRedo: () => void
  onCut: () => void
  onCopy: () => void
  onPaste: () => void
  onPastePlainText: () => void
  onDelete: () => void
  onSelectAll: () => void
}

export function ComposerContextMenu(props: ComposerContextMenuProps) {
  useLanguage()
  const menuRef = useRef<HTMLDivElement>(null)
  const [style, setStyle] = useState<CSSProperties>({ left: props.x, top: props.y })

  useLayoutEffect(() => {
    const el = menuRef.current
    if (!el) return
    const rect = el.getBoundingClientRect()
    const vw = document.documentElement.clientWidth
    const vh = document.documentElement.clientHeight
    const left = Math.max(8, Math.min(props.x, vw - rect.width - 8))
    const top = Math.max(8, Math.min(props.y, vh - rect.height - 8))
    setStyle({ left, top })
  }, [props.x, props.y])

  useEffect(() => {
    const onDown = (e: PointerEvent) => {
      if (e.target instanceof Node && !menuRef.current?.contains(e.target)) props.onClose()
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        props.onClose()
      }
    }
    document.addEventListener('pointerdown', onDown, true)
    window.addEventListener('keydown', onKey, true)
    return () => {
      document.removeEventListener('pointerdown', onDown, true)
      window.removeEventListener('keydown', onKey, true)
    }
  }, [props.onClose])

  const row = (label: string, shortcut: string, disabled: boolean, action: () => void) => (
    <button
      type="button"
      role="menuitem"
      className="pix-ctx-item"
      disabled={disabled}
      onClick={() => {
        if (disabled) return
        props.onClose()
        action()
      }}
    >
      <span>{label}</span>
      {shortcut && <kbd>{shortcut}</kbd>}
    </button>
  )

  return (
    <div
      ref={menuRef}
      role="menu"
      className="pix-ctx-menu"
      style={style}
      onContextMenu={e => e.preventDefault()}
    >
      {row(tr('撤销', 'Undo'), 'Ctrl+Z', false, props.onUndo)}
      {row(tr('重做', 'Redo'), 'Ctrl+Y', false, props.onRedo)}
      <div className="pix-ctx-sep" role="separator" />
      {row(tr('剪切', 'Cut'), 'Ctrl+X', !props.hasSelection, props.onCut)}
      {row(tr('复制', 'Copy'), 'Ctrl+C', !props.hasSelection, props.onCopy)}
      {row(tr('粘贴', 'Paste'), 'Ctrl+V', false, props.onPaste)}
      {row(tr('粘贴为纯文本', 'Paste as Plain Text'), 'Ctrl+Shift+V', false, props.onPastePlainText)}
      {row(tr('删除', 'Delete'), 'Del', !props.hasSelection, props.onDelete)}
      <div className="pix-ctx-sep" role="separator" />
      {row(tr('全选', 'Select All'), 'Ctrl+A', !props.hasText, props.onSelectAll)}
    </div>
  )
}
