/**
 * Pix-H Client Compatibility SDK — `configForms` service and settings form models.
 *
 * Mirrors the DSH client contract used by upstream plugins:
 *   const form = new SettingsFormModel(ctx.configForms.get("entry-id"), [settingsTextField("name")], hooks)
 *   form.shell()  -> { writable, dirty, invalid, saving, failed }
 *   form.field(k) -> { text, overridden, valid, type }
 *   form.actions() -> { use(selector), edit, save, resetField, revert, refresh }
 *   form.bind(selector) -> snapshot store for `useSyncExternalStore`
 *
 * Values come from the live Node activation (schema + effective config); writes are sent back
 * through the plugin's own host `settings.mutate`, so no arbitrary path can be written. Drafts
 * stay in the browser until an explicit save.
 */
import { createSnapshotStore, type SnapshotStore } from './dshStore'

export interface FormFieldSchema {
  type?: string
  default?: unknown
  description?: string
  required?: boolean
  volatile?: boolean
  role?: string
  hidden?: boolean
  [key: string]: unknown
}
export interface FormSchema { type?: string; dict?: Record<string, FormFieldSchema> }
export interface SettingsOperation { op: 'set' | 'delete'; path: string[]; value?: unknown }
export interface ConfigScope {
  readonly entry: string
  readonly name: string
  readonly schema: FormSchema
  readonly value: Record<string, unknown>
  readonly loaded: boolean
  readonly error?: string
  save(operations: SettingsOperation[]): Promise<void>
  subscribe(listener: () => void): () => void
  refresh(): Promise<void>
}
export interface FieldDescriptor { key: string; type: string; validate?: (text: string) => boolean | string }
export type StoreHooks = { useStore: <T, R>(store: SnapshotStore<T>, selector?: (value: T) => R) => T | R }

const textOf = (value: unknown): string => (typeof value === 'string' ? value : value == null ? '' : String(value))
const KEY = /^[A-Za-z0-9_-]{1,128}$/
const field = (key: string, type: string, validate?: FieldDescriptor['validate']): FieldDescriptor => {
  if (!KEY.test(key)) throw new Error(`Invalid settings field: ${key}`)
  return { key, type, validate }
}

export function settingsTextField(key: string) { return field(key, 'string') }
export function settingsBooleanField(key: string) { return field(key, 'boolean') }
export function settingsNumberField(key: string, min?: number, max?: number) {
  return field(key, 'number', text => {
    if (text.trim() === '') return true // empty restores the default
    const n = Number(text)
    if (!Number.isFinite(n)) return 'Enter a number'
    if (min !== undefined && n < min) return `Minimum ${min}`
    if (max !== undefined && n > max) return `Maximum ${max}`
    return true
  })
}

// Shallow equality that also descends one level: DSH form snapshots nest field records.
const shallowSame = (a: unknown, b: unknown, depth = 2): boolean => {
  if (Object.is(a, b)) return true
  if (!a || !b || typeof a !== 'object' || typeof b !== 'object' || depth <= 0) return false
  const ka = Object.keys(a), kb = Object.keys(b)
  return ka.length === kb.length && ka.every(k => shallowSame((a as Record<string, unknown>)[k], (b as Record<string, unknown>)[k], depth - 1))
}

export class SettingsFormModel {
  readonly entry: string
  private readonly scope: ConfigScope
  private readonly hooks: StoreHooks
  private readonly fields = new Map<string, FieldDescriptor>()
  private readonly drafts = new Map<string, string>()
  private readonly invalid = new Set<string>()
  private readonly store: SnapshotStore<Record<string, unknown>>
  private unsub: () => void = () => {}
  private disposed = false
  private saving = false
  private failed = false

  constructor(scope: ConfigScope, fields: FieldDescriptor[] = [], hooks?: StoreHooks) {
    if (!scope || typeof scope.save !== 'function') throw new Error('SettingsFormModel requires a configForms scope')
    if (!hooks) throw new Error('SettingsFormModel requires React store hooks')
    this.scope = scope
    this.hooks = hooks
    this.entry = scope.entry
    for (const f of fields) this.fields.set(f.key, f)
    this.store = createSnapshotStore(this.resolve())
    this.unsub = scope.subscribe(() => { if (!this.disposed) this.notify() })
  }

  /** One store carries both fields and shell flags, so buttons and inputs stay in sync. */
  private resolve() {
    const value = this.scope.value || {}
    const out: Record<string, unknown> = { ...this.shell() }
    for (const key of this.fields.keys()) out[key] = value[key]
    return out
  }

  private notify() { this.store.set(this.resolve()) }

  /** The form chrome state: drives Save/Reset buttons and the disabled attribute. */
  shell() {
    const value = this.scope.value || {}
    return {
      writable: this.scope.loaded && !this.saving && typeof this.scope.save === 'function',
      dirty: [...this.drafts.keys()].some(key => this.drafts.get(key) !== textOf(value[key])),
      invalid: this.invalid.size > 0,
      saving: this.saving,
      failed: this.failed,
      error: this.scope.error || '',
    }
  }

  private defaultValue(key: string): unknown {
    const schema = this.scope.schema?.dict?.[key]
    if (schema && Object.hasOwn(schema, 'default')) return schema.default
    const type = schema?.type
    if (type === 'number' || type === 'natural' || type === 'percent') return 0
    if (type === 'boolean') return false
    if (type === 'array') return []
    if (type === 'object' || type === 'dict') return {}
    return ''
  }

  field(key: string) {
    const descriptor = this.fields.get(key)
    if (!descriptor) throw new Error(`Undeclared settings field: ${key}`)
    const value = this.scope.value || {}
    const stored = textOf(value[key])
    const text = this.drafts.has(key) ? this.drafts.get(key)! : stored
    const overridden = this.drafts.has(key) ? text !== stored : Object.hasOwn(value, key) && !Object.is(value[key], this.defaultValue(key))
    return { text, overridden, valid: !this.invalid.has(key), type: descriptor.type }
  }

  /** Snapshot store for `useSyncExternalStore`; selector results are memoized by shallow equality. */
  bind<R>(selector: (state: Record<string, unknown>) => R): SnapshotStore<R> {
    const inner = this.store
    let last: { value: R } | null = null
    const select = () => {
      const next = selector(inner.getSnapshot())
      if (last && shallowSame(last.value, next)) return last.value
      last = { value: next }
      return next
    }
    return {
      getSnapshot: select,
      getVersion: () => inner.getVersion(),
      subscribe(listener: () => void) { return inner.subscribe(listener) },
      set() { throw new Error('Settings form state is read-only; use edit()/save()') },
      update() { throw new Error('Settings form state is read-only; use edit()/save()') },
      batch: fn => fn(),
    }
  }

  actions() {
    const model = this
    return {
      /** React hook: the snapshot already includes shell flags (`saving`, `dirty`, ...). */
      use: (selector: (state: Record<string, unknown>) => unknown = s => s) =>
        model.hooks.useStore(model.store, selector as (value: Record<string, unknown>) => unknown),
      bind: (selector: (state: Record<string, unknown>) => unknown) => model.bind(selector),
      edit: (key: string, text: string) => model.edit(key, text),
      save: () => model.save(),
      resetField: (key: string) => model.reset(key),
      revert: () => model.revert(),
      refresh: () => model.scope.refresh(),
    }
  }

  edit(key: string, text: string) {
    const descriptor = this.fields.get(key)
    if (!descriptor) throw new Error(`Undeclared settings field: ${key}`)
    if (typeof text !== 'string') throw new Error('Settings text expected')
    const verdict = descriptor.validate ? descriptor.validate(text) : true
    if (verdict === false || typeof verdict === 'string') this.invalid.add(key)
    else this.invalid.delete(key)
    this.drafts.set(key, text)
    this.notify()
  }

  reset(key: string) {
    if (!this.fields.has(key)) throw new Error(`Undeclared settings field: ${key}`)
    this.drafts.delete(key)
    this.invalid.delete(key)
    this.notify()
  }

  revert() {
    this.drafts.clear()
    this.invalid.clear()
    this.notify()
  }

  async save(): Promise<boolean> {
    const state = this.shell()
    if (!state.writable || !state.dirty || state.invalid) return false
    this.saving = true
    this.failed = false
    this.notify()
    try {
      const value = this.scope.value || {}
      const operations: SettingsOperation[] = []
      for (const [key, text] of this.drafts.entries()) {
        if (text === textOf(value[key])) continue
        const schema = this.scope.schema?.dict?.[key]
        const type = this.fields.get(key)!.type
        if (text.trim() === '' && !schema?.required && type !== 'boolean') { operations.push({ op: 'delete', path: [key] }); continue }
        if (type === 'number') operations.push({ op: 'set', path: [key], value: Number(text) })
        else if (type === 'boolean') operations.push({ op: 'set', path: [key], value: text === 'true' || text === 'on' })
        else operations.push({ op: 'set', path: [key], value: text })
      }
      await this.scope.save(operations)
      this.drafts.clear()
      await this.scope.refresh()
      return true
    } catch (err) {
      this.failed = true
      console.warn(`[pix-dsh-form] ${this.entry}: save failed:`, err instanceof Error ? err.message : err)
      return false
    } finally {
      this.saving = false
      if (!this.disposed) this.notify()
    }
  }

  dispose() {
    this.disposed = true
    this.unsub()
    this.unsub = () => {}
  }
}

/**
 * Registry behind `ctx.configForms`. The host declares one scope per DSH entry that owns a
 * client bundle; `get()` returns undefined for anything else, exactly like upstream.
 */
export class ConfigFormRegistry {
  private readonly scopes = new Map<string, ConfigScope>()
  private readonly hooks: StoreHooks

  constructor(hooks: StoreHooks) { this.hooks = hooks }

  /** Declare (or reuse) a scope. `load` reads the live schema/values, `write` is the plugin's own settings. */
  declare(entry: string, source: {
    load(): Promise<Omit<ConfigScope, 'save' | 'subscribe' | 'refresh'>>
    write(operations: SettingsOperation[]): Promise<void>
  }): ConfigScope {
    const existing = this.scopes.get(entry)
    if (existing) return existing
    let data: Omit<ConfigScope, 'save' | 'subscribe' | 'refresh'> | null = null
    let error: string | undefined
    let inflight: Promise<void> | null = null
    const listeners = new Set<() => void>()
    const scope: ConfigScope = {
      get entry() { return entry },
      get name() { return data?.name ?? '' },
      get schema() { return data?.schema ?? {} },
      get value() { return data?.value ?? {} },
      get loaded() { return data !== null || error !== undefined },
      get error() { return error },
      save: async operations => { await source.write(operations); await scope.refresh() },
      subscribe(listener) { listeners.add(listener); return () => { listeners.delete(listener) } },
      refresh: () => {
        if (inflight) return inflight
        inflight = (async () => {
          try { data = { ...(await source.load()), loaded: true }; error = undefined }
          catch (err) { error = err instanceof Error ? err.message : String(err) }
          finally {
            inflight = null
            for (const listener of [...listeners]) listener()
          }
        })()
        return inflight
      },
    }
    this.scopes.set(entry, scope)
    return scope
  }

  /** First read starts loading; plugins that never ask never touch the network. */
  get(entry: string): ConfigScope | undefined {
    const scope = this.scopes.get(entry)
    if (scope && !scope.loaded) void scope.refresh()
    return scope
  }
  has(entry: string) { return this.scopes.has(entry) }

  model(entry: string, fields: FieldDescriptor[] = []) {
    const scope = this.get(entry)
    if (!scope) throw new Error(`Undeclared configForms entry: ${entry}`)
    return new SettingsFormModel(scope, fields, this.hooks)
  }

  /** Remove scopes that no longer have a live client entry. */
  retain(entries: Set<string>) {
    for (const key of [...this.scopes.keys()]) if (!entries.has(key)) this.scopes.delete(key)
  }
}
