import { invertedEffects, isolateHistory } from '@codemirror/commands'
import { StateEffect, StateField, type ChangeDesc, type EditorState, type Transaction } from '@codemirror/state'
import { Decoration, EditorView, WidgetType } from '@codemirror/view'
import { tr } from '../i18n'
import { pastedComposerPaths, type ComposerPath } from './composerPathData'

function mapPath(path: ComposerPath, changes: ChangeDesc): ComposerPath {
  return { ...path, from: changes.mapPos(path.from, 1), to: changes.mapPos(path.to, -1) }
}

const setPaths = StateEffect.define<readonly ComposerPath[]>({
  map: (paths, changes) => paths.map(path => mapPath(path, changes)).filter(path => path.from < path.to),
})
const addPaths = StateEffect.define<readonly ComposerPath[]>()

class PathChip extends WidgetType {
  constructor(readonly item: ComposerPath) { super() }

  eq(other: PathChip) {
    return this.item.from === other.item.from && this.item.to === other.item.to && this.item.path === other.item.path
  }

  toDOM(view: EditorView) {
    const { from, to, name, path } = this.item
    const chip = document.createElement('span')
    chip.className = 'composer-path-chip'
    chip.title = path
    const icon = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
    icon.setAttribute('viewBox', '0 0 16 16')
    icon.setAttribute('aria-hidden', 'true')
    const outline = document.createElementNS(icon.namespaceURI, 'path')
    outline.setAttribute('d', 'M3 1.5h6l4 4v9H3z M9 1.5v4h4')
    icon.append(outline)
    const label = document.createElement('span')
    label.textContent = name
    const remove = document.createElement('button')
    remove.type = 'button'
    remove.textContent = '×'
    remove.setAttribute('aria-label', `${tr('移除路径', 'Remove path')}: ${name}`)
    remove.onmousedown = e => e.preventDefault()
    remove.onclick = () => {
      view.dispatch({ changes: { from, to }, selection: { anchor: from },
        userEvent: 'delete', annotations: isolateHistory.of('full') })
      view.focus()
    }
    chip.append(icon, label, remove)
    return chip
  }
}

function validPaths(paths: readonly ComposerPath[], tr: Transaction) {
  return paths.filter(path => path.from < path.to && path.to <= tr.newDoc.length &&
    tr.newDoc.sliceString(path.from, path.to) === path.raw)
}

function keepUneditedPaths(paths: readonly ComposerPath[], tr: Transaction) {
  return validPaths(paths.map(path => mapPath(path, tr.changes)), tr)
}

export const composerPathChips = StateField.define({
  create: (): readonly ComposerPath[] => [],
  update(paths, tr) {
    if (tr.docChanged && paths.length) paths = keepUneditedPaths(paths, tr)
    for (const effect of tr.effects) {
      if (effect.is(setPaths)) paths = validPaths(effect.value, tr)
      if (effect.is(addPaths)) paths = [...paths, ...effect.value].sort((a, b) => a.from - b.from)
    }
    return paths
  },
  provide: field => {
    const decorations = (state: EditorState) => Decoration.set(state.field(field).map(path =>
      Decoration.replace({ widget: new PathChip(path) }).range(path.from, path.to)))
    return [EditorView.decorations.compute([field], decorations), EditorView.atomicRanges.of(view => decorations(view.state)),
      invertedEffects.of(tr => {
        const previous = tr.startState.field(field)
        const changed = tr.effects.some(effect => effect.is(addPaths) || effect.is(setPaths))
        const removed = tr.docChanged && previous.length > 0 && keepUneditedPaths(previous, tr).length !== previous.length
        return changed || removed ? [setPaths.of(previous)] : []
      })]
  },
})

export function replaceComposerText(view: EditorView, input: string, fold: boolean, range: { from: number; to: number } = view.state.selection.main) {
  const text = input.replace(/\r\n?/g, '\n')
  const paths = fold ? pastedComposerPaths(text) : []
  const { from, to } = range
  view.dispatch({
    changes: { from, to, insert: text },
    effects: paths.length ? addPaths.of(paths.map(path => ({ ...path, from: path.from + from, to: path.to + from }))) : [],
    selection: { anchor: from + text.length },
    annotations: isolateHistory.of('full'),
    userEvent: text ? 'input.paste' : 'delete',
    scrollIntoView: true,
  })
}
