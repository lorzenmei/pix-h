/**
 * Pix-H Client Compatibility SDK — `sessions` / `conversation` client services.
 *
 * Upstream DSH clients address sessions by an opaque id, never by journal path. Pix derives
 * the same id the backend Capability Gateway uses (sha256 of the session file), so a plugin
 * sees one consistent identity across its host and client halves and cannot read other chats.
 *
 *   ctx.sessions.list.getSnapshot()        -> { byId, all: [id], current }
 *   ctx.sessions.list.subscribe(listener)  -> unsubscribe
 *   ctx.sessions.scope(id)?.get('conversation') -> { send(text), draft(text) } | undefined
 */
import { createSnapshotStore, type SnapshotStore } from './dshStore'

export interface SessionRecord {
  id: string
  cwd: string
  title: string
  active: boolean
  streaming: boolean
  model?: { provider?: string; id?: string }
}
export interface SessionListSnapshot {
  byId: Record<string, SessionRecord>
  all: string[]
  current: string
}

export interface SessionsBridgeSource {
  /** The selected chat, as the host already exposes it to slot components. */
  read(): { project: string; sessionFile: string; title: string; streaming: boolean; model?: string; provider?: string } | null
  subscribe(listener: () => void): () => void
  /** Send a prompt into the selected chat through the normal Pix composer path. */
  send(text: string): Promise<void> | void
}

const textId = async (value: string) => {
  const data = new TextEncoder().encode(value)
  const digest = await crypto.subtle.digest('SHA-256', data)
  return [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, '0')).join('')
}

/** Synchronous fallback so list snapshots never have to wait on the hash of a new selection. */
const quickId = (value: string) => {
  let h = 0x811c9dc5
  for (let i = 0; i < value.length; i++) { h ^= value.charCodeAt(i); h = Math.imul(h, 0x01000193) }
  return `pending-${(h >>> 0).toString(16)}`
}

export class SessionsBridge {
  private readonly store: SnapshotStore<SessionListSnapshot>
  private readonly ids = new Map<string, string>()
  private source: SessionsBridgeSource | null = null
  private unsub: () => void = () => {}

  constructor() {
    this.store = createSnapshotStore<SessionListSnapshot>({ byId: {}, all: [], current: '' })
  }

  attach(source: SessionsBridgeSource) {
    this.unsub()
    this.source = source
    this.unsub = source.subscribe(() => this.refresh())
    this.refresh()
  }

  detach() {
    this.unsub()
    this.unsub = () => {}
    this.source = null
    this.store.set({ byId: {}, all: [], current: '' })
  }

  /** Re-read the selected chat. Ids are upgraded asynchronously once the real hash lands. */
  refresh = () => {
    const next = this.source?.read() ?? null
    if (!next || !next.sessionFile) { this.store.set({ byId: {}, all: [], current: '' }); return }
    const placeholder = quickId(next.sessionFile)
    const known = this.ids.get(next.sessionFile)
    const id = known ?? placeholder
    if (!known) void textId(next.sessionFile).then(hash => { this.ids.set(next.sessionFile, hash); this.refresh() })
    const record: SessionRecord = {
      id, cwd: next.project, title: next.title, active: true, streaming: next.streaming,
      model: { provider: next.provider, id: next.model },
    }
    this.store.set({
      current: id,
      all: [id],
      byId: known && known !== placeholder
        // Keep the transient id addressable too: a component may have captured it this tick.
        ? { [id]: record, [placeholder]: { ...record, id } }
        : { [id]: record },
    })
  }

  get list() {
    return {
      getSnapshot: () => this.store.getSnapshot(),
      subscribe: (listener: () => void) => this.store.subscribe(listener),
    }
  }

  /** Only the selected chat is in scope; other ids behave like an unknown session. */
  scope(id: string) {
    const snapshot = this.store.getSnapshot()
    // The id may still be the synchronous placeholder while the sha-256 settles; both name
    // exactly the one selected chat, so either is accepted and neither leaks a file path.
    if (!id || !snapshot.byId[id] || !this.source) return undefined
    const source = this.source
    const services = new Map<string, unknown>()
    return {
      id,
      get: (name: string) => {
        if (name === 'conversation') return {
          send: async (text: string) => {
            if (typeof text !== 'string' || !text.trim() || text.length > 32000) throw new Error('Expected a short text message')
            const now = this.store.getSnapshot()
            if (!source || !now.byId[id] || now.byId[id] === undefined) throw new Error('Session is no longer selected')
            await source.send(text)
          },
        }
        return services.get(name)
      },
      provide: (name: string, value: unknown) => { services.set(name, value); return () => { services.delete(name) } },
      session: snapshot.byId[id],
    }
  }
}
