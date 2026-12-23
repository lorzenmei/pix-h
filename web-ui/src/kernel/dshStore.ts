/**
 * Pix-H Client Compatibility SDK — `@deepseek-ai/dsh-client-store` compatible core.
 *
 * Snapshot stores hold one immutable value. Subscribers are notified synchronously after a
 * change; `subscribe` returns an unsubscribe function, so the store is directly usable with
 * React's `useSyncExternalStore`. This module has no React import of its own: the host passes
 * its React in, so plugin bundles and Pix always share one React instance.
 */

export interface SnapshotStore<T> {
  getSnapshot(): T
  getVersion(): number
  subscribe(listener: () => void): () => void
  set(next: T): void
  update(fn: (value: T) => T): void
  /** Run readers without notifying; useful for tests and batched host updates. */
  batch(fn: () => void): void
}

const listenersByStore = new WeakMap<object, Set<() => void>>()
const versions = new WeakMap<object, number>()

const batching = new WeakSet<object>()

function changed(store: object) {
  versions.set(store, (versions.get(store) || 0) + 1)
  if (batching.has(store)) return
  const listeners = listenersByStore.get(store)
  if (!listeners) return
  for (const listener of [...listeners]) {
    try { listener() } catch (err) { console.warn('[pix-dsh-store] listener failed:', err) }
  }
}

/** A store that only changes when the next value differs by `Object.is`. */
export function createSnapshotStore<T>(initial: T): SnapshotStore<T> {
  let value = initial
  const store = {
    getSnapshot: () => value,
    getVersion: () => versions.get(store) || 0,
    subscribe(listener: () => void) {
      if (typeof listener !== 'function') throw new TypeError('store subscriber must be a function')
      let listeners = listenersByStore.get(store)
      if (!listeners) listenersByStore.set(store, (listeners = new Set()))
      listeners.add(listener)
      return () => { listeners!.delete(listener) }
    },
    set(next: T) {
      if (Object.is(next, value)) return
      value = next
      changed(store)
    },
    update(fn: (value: T) => T) {
      store.set(fn(value))
    },
    // Readers already see each intermediate value; batching only collapses notifications.
    batch(fn: () => void) {
      batching.add(store)
      try { fn() } finally { batching.delete(store); changed(store) }
    },
  }
  return store
}

/** Suspense-style store: readers await the first non-pending value. */
export function createAsyncStore<T>(initial: T, loader: () => Promise<T>) {
  const store = createSnapshotStore<{ value: T; pending: boolean; error?: unknown }>({
    value: initial, pending: true,
  })
  const pending = new Map<unknown, Promise<T>>()
  const load = async (key: unknown = null) => {
    const cached = pending.get(key)
    if (cached) return cached
    const task = loader()
      .then(value => { store.set({ value, pending: false }); return value })
      .catch(error => { store.set({ value: store.getSnapshot().value, pending: false, error }); throw error })
      .finally(() => pending.delete(key))
    pending.set(key, task)
    return task
  }
  return { store, load, subscribe: store.subscribe, getSnapshot: () => store.getSnapshot().value }
}

/**
 * A reducer store, for plugins that model state as actions. Actions are applied in order;
 * an action that returns the same reference does not notify.
 */
export function createActionStore<S, A extends { type: string }>(
  initial: S, reducer: (state: S, action: A) => S,
) {
  const store = createSnapshotStore(initial)
  return {
    ...store,
    dispatch(action: A) { store.update(state => reducer(state, action)) },
  }
}

/** Bound React hooks for one shared React instance; created once by the host. */
export function bindStoreHooks(React: typeof import('react')) {
  function useStore<T>(store: SnapshotStore<T>): T
  function useStore<T, R>(store: SnapshotStore<T>, selector: (value: T) => R, isEqual?: (a: R, b: R) => boolean): R
  function useStore<T, R>(store: SnapshotStore<T>, selector?: (value: T) => R, isEqual?: (a: R, b: R) => boolean): T | R {
    const select = () => (selector ? selector(store.getSnapshot()) : store.getSnapshot())
    // Keep a stable reference when the selected value is unchanged, asRedux's useSelector does.
    const last = React.useRef<{ value: T | R } | null>(null)
    const snapshot = React.useSyncExternalStore(store.subscribe, () => {
      const next = select()
      if (last.current && (isEqual ? isEqual(last.current.value as R, next as R) : Object.is(last.current.value, next))) {
        return last.current.value
      }
      last.current = { value: next }
      return next
    }, select)
    return snapshot
  }

  function useStoreValue<T, R>(store: SnapshotStore<T>, selector: (value: T) => R, isEqual?: (a: R, b: R) => boolean): R {
    return useStore(store, selector, isEqual) as R
  }

  function useAsyncStore<T>(async: ReturnType<typeof createAsyncStore<T>>): T {
    const state = useStore(async.store)
    if (state.pending) throw async.load()
    if (state.error) throw state.error
    return state.value
  }

  return { useStore, useStoreValue, useAsyncStore }
}

/** The public surface handed to plugin bundles as `@deepseek-ai/dsh-client-store`. */
export function createStoreModule(React: typeof import('react')) {
  return {
    createSnapshotStore,
    createAsyncStore,
    createActionStore,
    ...bindStoreHooks(React),
  }
}

export type StoreModule = ReturnType<typeof createStoreModule>
