import type { ComponentType } from 'react'
import { createSnapshotStore } from './dshStore'
import { tr } from '../i18n'

// Reviewed DSH commands only. Do not let a downloaded package claim Pix commands
// or inspect the user's draft / the rest of the slash catalog.
export type HostCommand = { pluginId: string; name: string; description: string; hint: string }
type Row = HostCommand & { label?: string; icon?: ComponentType<{ size: number }> }
type Session = { sessionId: string }
export type PetOption = { id: string; label: string; detail?: string }
type Picker = {
  name: string; available?: (session: Session) => boolean
  ui: { kind: 'popupSelect'; options(session: Session): Promise<PetOption[]>; onSelect(option: PetOption, session: Session): Promise<void> }
}
export type PetMenu = { options: PetOption[]; select(option: PetOption): Promise<void> }
export const petCommands = createSnapshotStore<Row[]>([])
const names = new Set(['pet', 'chat', 'balance'])
let active: ReturnType<typeof createPetUi> | undefined
let commands: HostCommand[] = []
let canRun = false

export function syncPetCommands(rows: HostCommand[], allowed: boolean) {
  canRun = allowed
  commands = rows.filter(row => row?.pluginId === 'dsh-pet' && names.has(row.name))
  void active?.refresh()
}

// Keep Ctrl+Shift+L for Pix language switching. No global hooks or access to
// keystrokes: only explicitly registered actions run, inside the focused app.
const petBindings = new Map([
  ['pet-chat.open', 'KeyP'], ['pet-chat.float', 'KeyJ'],
  ['pet-chat.hear', 'KeyM'], ['pet-chat.capture', 'KeyS'],
])
type Shortcut = { id: string; resolve(context: object): { status: string; run?: () => void } }
function createShortcuts() {
  const actions = new Map<string, Shortcut>()
  const catalog = createSnapshotStore<{id: string; keys: string[]}[]>([])
  const update = () => catalog.set(Array.from(actions, ([code, spec]) => ({
    id: spec.id, keys: [navigator.platform.includes('Mac') ? 'Cmd' : 'Ctrl', '+', 'Shift', '+', code.slice(3)],
  })))
  function onKey(event: KeyboardEvent) {
    if (!event.isTrusted || event.defaultPrevented || event.isComposing || event.repeat || event.altKey || !event.shiftKey
      || (navigator.platform.includes('Mac') ? !event.metaKey || event.ctrlKey : !event.ctrlKey || event.metaKey)
      || document.querySelector('dialog[open]')) return
    const action = actions.get(event.code)?.resolve({})
    if (action?.status === 'handled' && action.run) {
      event.preventDefault()
      action.run()
    }
  }
  return {
    service: {
      catalog,
      register(spec: Shortcut) {
        const code = petBindings.get(spec.id)
        if (!code || actions.has(code)) throw Error('Unsupported or duplicate pet shortcut')
        actions.set(code, spec)
        update()
        return () => {
          if (actions.get(code) === spec) { actions.delete(code); update() }
        }
      },
    },
    listen() {
      if (typeof window.addEventListener !== 'function') return () => {}
      window.addEventListener('keydown', onKey)
      return () => window.removeEventListener('keydown', onKey)
    },
  }
}

export function createPetUi(readId: () => string, toast: (message: string) => void) {
  const shortcuts = createShortcuts()
  let picker: Picker | undefined
  let revision = 0
  const commandUi = {
    decorate(spec: Picker) {
      if (spec?.name !== 'pet' || spec.ui?.kind !== 'popupSelect' || typeof spec.ui.options !== 'function'
        || typeof spec.ui.onSelect !== 'function') throw new Error('Unsupported commandUi decoration')
      picker = spec
      return () => { if (picker === spec) picker = undefined }
    },
    // The upstream client wraps this method to supply translated labels and icons.
    async candidates(_session: Session, _request: object): Promise<Row[]> {
      return commands.map(row => ({ ...row }))
    },
  }
  function check(name: string, id: string) {
    if (active !== owner || !commands.some(row => row.name === name) || readId() !== id) {
      throw Error(tr('桌宠或对话已切换，请重试。', 'Plugin or chat changed. Try again.'))
    }
  }
  async function execute(sessionId: string, line: string) {
    const [, name, rawInput = ''] = /^\/?(\S+)(?:\s+([\s\S]*))?$/.exec(line.trim()) || []
    check(name, sessionId)
    if (name === 'chat' && !canRun) throw Error(tr('桌宠对话需要在插件详情 → 网关权限中授权 agents 和 agents.run（可能消耗额度）。',
      'Pet chat requires agents and agents.run in plugin permissions. Usage may incur charges.'))
    const response = await fetch('/api/dsh-runtime/command', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, signal: AbortSignal.timeout(15000),
      body: JSON.stringify({ pluginId: 'dsh-pet', sessionId, name, rawInput }),
    })
    const data = await response.json()
    if (!response.ok || !data.ok || data.result?.kind === 'error') {
      throw Error(data.result?.text || data.error || tr('桌宠命令失败', 'Pet command failed'))
    }
    if (active === owner && data.result?.text) toast(String(data.result.text))
    return data
  }
  const owner = {
    commandUi, execute, shortcuts: shortcuts.service,
    async refresh() {
      const generation = ++revision
      let rows: Row[] = []
      try {
        const candidates = await commandUi.candidates({ sessionId: readId() }, {})
        if (Array.isArray(candidates)) rows = candidates
      } catch { /* Cosmetic plugin callbacks must not break the composer. */ }
      if (active !== owner || revision !== generation) return
      petCommands.set(commands.map(row => {
        const face = rows.find(r => r?.name === row.name)
        return { ...row, label: typeof face?.label === 'string' ? face.label : undefined, icon: face?.icon }
      }))
    },
    mount() {
      active = owner
      const cleanup = shortcuts.listen()
      void owner.refresh()
      return () => {
        cleanup()
        if (active !== owner) return
        active = undefined
        petCommands.set([])
      }
    },
    async run(name: string, arg: string): Promise<PetMenu | undefined> {
      const session = { sessionId: readId() }
      check(name, session.sessionId)
      const spec = picker
      if (name === 'pet' && !arg && spec && (spec.available?.(session) ?? true)) {
        const options = (await spec.ui.options(session)).filter(option =>
          typeof option?.id === 'string' && option.id && typeof option.label === 'string' &&
          (option.detail == null || typeof option.detail === 'string'))
        check(name, session.sessionId)
        if (options.length) return { options, select: async option => {
          check(name, session.sessionId)
          if (picker !== spec || !options.includes(option)) throw Error('Stale pet selection')
          await spec.ui.onSelect(option, session)
        } }
      }
      await execute(session.sessionId, `/${name} ${arg}`)
    },
  }
  return owner
}

export function runPetCommand(name: string, arg: string) {
  if (!active) throw Error(tr('桌宠插件已停用', 'Pet plugin disabled'))
  return active.run(name, arg)
}
