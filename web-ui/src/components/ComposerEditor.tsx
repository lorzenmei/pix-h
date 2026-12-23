import { useImperativeHandle, useLayoutEffect, useRef, type Ref } from 'react'
import { defaultKeymap, history, historyKeymap, redo, undo } from '@codemirror/commands'
import { Annotation, Compartment, EditorState, Prec, Transaction } from '@codemirror/state'
import { EditorView, keymap, placeholder } from '@codemirror/view'
import { composerPathChips, replaceComposerText } from './composerPathChips'
import { pastedComposerPaths } from './composerPathData'

export interface ComposerEditorHandle {
  readonly value: string
  readonly selectionStart: number
  readonly selectionEnd: number
  focus: () => void
  select: () => void
  setSelectionRange: (from: number, to: number) => void
  replaceText: (text: string, foldPaths: boolean, from?: number, to?: number) => void
  hasPathAt: (pos: number) => boolean
  undo: () => void
  redo: () => void
}

interface ComposerEditorProps {
  editorRef: Ref<ComposerEditorHandle>
  value: string
  placeholder: string
  label: string
  spellCheck: boolean
  onChange: (text: string) => void
  onSelection: (text: string, pos: number) => void
  onKeyDown: (e: KeyboardEvent, composing: boolean) => void
  onContextMenu: (e: MouseEvent, from: number, to: number) => void
  onPasteAttachments: (clipboard: DataTransfer) => boolean
}

const fromProps = Annotation.define<boolean>()

export function ComposerEditor(props: ComposerEditorProps) {
  const host = useRef<HTMLDivElement>(null)
  const editor = useRef<EditorView | null>(null)
  const options = useRef(new Compartment()).current
  const latest = useRef(props)
  useLayoutEffect(() => { latest.current = props })

  useLayoutEffect(() => {
    let plainPasteUntil = 0
    const view = new EditorView({
      parent: host.current!,
      state: EditorState.create({ doc: latest.current.value, extensions: [
        EditorView.lineWrapping, history(), composerPathChips,
        options.of([]),
        Prec.highest(EditorView.domEventHandlers({
          keydown(e, view) {
            plainPasteUntil = (e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === 'v'
              ? Date.now() + 1000 : 0
            latest.current.onKeyDown(e, e.isComposing || e.keyCode === 229 || view.composing)
            return e.defaultPrevented
          },
          paste(e, view) {
            const clipboard = e.clipboardData
            if (!clipboard) return false
            const plain = Date.now() < plainPasteUntil
            plainPasteUntil = 0
            if (plain) return false
            if (latest.current.onPasteAttachments(clipboard)) return true
            const text = clipboard.getData('text/plain')
            if (!pastedComposerPaths(text.replace(/\r\n?/g, '\n')).length) return false
            replaceComposerText(view, text, true)
            return true
          },
          contextmenu(e, view) {
            const { from, to } = view.state.selection.main
            latest.current.onContextMenu(e, from, to)
            return true
          },
          blur() { plainPasteUntil = 0 },
        })),
        keymap.of([...historyKeymap, ...defaultKeymap]),
        EditorView.updateListener.of(update => {
          if (update.transactions.some(tr => tr.annotation(fromProps))) return
          if (!update.docChanged && !update.selectionSet) return
          const text = update.state.doc.toString()
          if (update.docChanged) latest.current.onChange(text)
          latest.current.onSelection(text, update.state.selection.main.head)
        }),
      ] }),
    })
    editor.current = view
    return () => { view.destroy(); editor.current = null }
  }, [options])

  useLayoutEffect(() => {
    editor.current?.dispatch({ effects: options.reconfigure([
      placeholder(props.placeholder), EditorView.contentAttributes.of({
        'aria-label': props.label, 'aria-placeholder': props.placeholder, spellcheck: String(props.spellCheck),
      }),
    ]) })
  }, [options, props.label, props.placeholder, props.spellCheck])

  useLayoutEffect(() => {
    const view = editor.current
    const previous = view?.state.doc.toString()
    if (!view || previous === undefined || previous === props.value) return
    const next = props.value
    // Keep untouched path chips when a prefix or folder reference is added elsewhere in the UI.
    let from = 0, to = previous.length, end = next.length
    while (from < to && from < end && previous[from] === next[from]) from++
    while (from < to && from < end && previous[to - 1] === next[end - 1]) { to--; end-- }
    view.dispatch({ changes: { from, to, insert: next.slice(from, end) },
      annotations: [fromProps.of(true), Transaction.addToHistory.of(false)] })
  }, [props.value])

  useImperativeHandle(props.editorRef, () => ({
    get value() { return editor.current?.state.doc.toString() ?? '' },
    get selectionStart() { return editor.current?.state.selection.main.from ?? 0 },
    get selectionEnd() { return editor.current?.state.selection.main.to ?? 0 },
    focus: () => editor.current?.focus(),
    select: () => editor.current?.dispatch({ selection: { anchor: 0, head: editor.current.state.doc.length } }),
    setSelectionRange(from, to) {
      const view = editor.current
      if (!view) return
      const length = view.state.doc.length
      view.dispatch({ selection: { anchor: Math.min(from, length), head: Math.min(to, length) },
        annotations: fromProps.of(true), scrollIntoView: true })
    },
    replaceText(text, foldPaths, from, to) {
      const view = editor.current
      if (!view) return
      const length = view.state.doc.length
      view.focus()
      replaceComposerText(view, text, foldPaths, from === undefined || to === undefined ? undefined :
        { from: Math.min(from, length), to: Math.min(to, length) })
    },
    hasPathAt: pos => editor.current?.state.field(composerPathChips).some(path => pos >= path.from && pos <= path.to) ?? false,
    undo: () => { if (editor.current) { editor.current.focus(); undo(editor.current) } },
    redo: () => { if (editor.current) { editor.current.focus(); redo(editor.current) } },
  }), [])

  return <div className="composer-textarea" ref={host} />
}
