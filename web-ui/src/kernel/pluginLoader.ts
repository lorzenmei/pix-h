import React from 'react'
import * as LucideIcons from 'lucide-react'
import { globalSlots, type SlotSpec } from './slots'

export interface PluginManifest {
  id: string
  name: string
  version: string
  description: string
  author?: string
  builtin?: boolean
  enabled: boolean
  adapted_from?: Record<string, any>
  slots?: string[]
  level?: number
  rev?: string
  bundle_url?: string
}

export interface PluginUiHooks {
  openRightTab: (tabKey: string) => void
  toast: (msg: string) => void
}

declare global {
  interface Window {
    __PIX_SDK__?: {
      React: typeof React
      icons: typeof LucideIcons
    }
  }
}

// Share host React 19 & Lucide icons with dynamically imported esbuild plugin bundles
window.__PIX_SDK__ = { React, icons: LucideIcons }

const loaded = new Map<string, { rev: string; dispose?: () => void }>()
const mounting = new Map<string, symbol>()
const failed = new Map<string, string>()
let syncGeneration = 0

export function webClientState(plugin: PluginManifest) {
  const rev = plugin.rev || '0'
  if (!plugin.enabled) return 'disabled'
  if (loaded.get(plugin.id)?.rev === rev) return 'mounted'
  if (failed.get(plugin.id) === rev) return 'failed'
  return mounting.has(plugin.id) ? 'loading' : 'enabled'
}

export function unloadPlugin(pluginId: string): void {
  mounting.delete(pluginId)
  failed.delete(pluginId)
  const entry = loaded.get(pluginId)
  loaded.delete(pluginId)
  try { entry?.dispose?.() }
  catch (err) { console.error(`[pix-plugins] failed to dispose ${pluginId}:`, err) }
  globalSlots.disposePlugin(pluginId)
}

export async function mountPlugin(manifest: PluginManifest, ui: PluginUiHooks): Promise<void> {
  if (!manifest.enabled || !manifest.bundle_url) {
    unloadPlugin(manifest.id)
    return
  }
  const rev = manifest.rev || '0'
  if (loaded.get(manifest.id)?.rev === rev) return
  unloadPlugin(manifest.id)
  const ticket = Symbol()
  mounting.set(manifest.id, ticket)
  const url = manifest.bundle_url.includes('?')
    ? `${manifest.bundle_url}&t=${Date.now()}`
    : `${manifest.bundle_url}?t=${Date.now()}`

  try {
    const mod = await import(/* @vite-ignore */ url)
    if (mounting.get(manifest.id) !== ticket) return
    const applyFn = typeof mod.apply === 'function' ? mod.apply : typeof mod.default === 'function' ? mod.default : null
    if (!applyFn) throw new Error(`Plugin ${manifest.id} does not export apply(ctx)`)

    const ctx = {
      pluginId: manifest.id,
      React,
      icons: LucideIcons,
      ui,
      slots: {
        register: (spec: SlotSpec, Component: React.ComponentType<any>) =>
          globalSlots.register(manifest.id, spec, Component),
      },
      storage: {
        async get(key: string) {
          const res = await fetch(`/api/plugin-storage/${encodeURIComponent(manifest.id)}`)
          if (!res.ok) return undefined
          const json = await res.json()
          return json?.data?.[key]
        },
        async set(key: string, value: any) {
          const res = await fetch(`/api/plugin-storage/${encodeURIComponent(manifest.id)}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ key, value }),
          })
          if (!res.ok) throw new Error(`Plugin storage: HTTP ${res.status}`)
        },
      },
    }

    // Optional disposer for resources (e.g. a background layer) not owned by a slot.
    const dispose = applyFn(ctx)
    loaded.set(manifest.id, { rev, dispose: typeof dispose === 'function' ? dispose : undefined })
  } catch (err) {
    if (mounting.get(manifest.id) === ticket) {
      unloadPlugin(manifest.id)
      failed.set(manifest.id, rev)
      throw err
    }
  } finally {
    if (mounting.get(manifest.id) === ticket) mounting.delete(manifest.id)
  }
}

export async function syncPlugins(plugins: PluginManifest[], ui: PluginUiHooks): Promise<void> {
  const generation = ++syncGeneration
  const activeIds = new Set(plugins.filter((p) => p.enabled && p.bundle_url).map((p) => p.id))
  for (const id of new Set([...loaded.keys(), ...mounting.keys(), ...failed.keys()])) {
    if (!activeIds.has(id)) unloadPlugin(id)
  }
  for (const p of plugins) {
    if (generation !== syncGeneration) break
    if (p.enabled && p.bundle_url) {
      try {
        await mountPlugin(p, ui)
      } catch (err) {
        console.error(`[pix-plugins] failed to mount ${p.id}:`, err)
      }
    }
  }
}
