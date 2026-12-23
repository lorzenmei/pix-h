import type { ModelItem } from '../api/client'
import { tr } from '../i18n'

export interface ModelInfo {
  id: string
  contextWindow?: number
  vision?: boolean
  reasoning?: boolean
}

export interface Endpoint {
  id: string
  label: string
  configured: boolean
  saved: boolean
  oauth: boolean
  masked_key: string
  base_url: string
  api: string
  preset_url: string
  preset_api: string
  models: string[]
  details: ModelInfo[]
}
export type AuthSnapshot = {providers: Endpoint[]; default_model: ModelItem | null}

export const protocols = [
  ['openai-completions', 'OpenAI Chat Completions (/chat/completions)'],
  ['openai-responses', 'OpenAI Responses (/responses)'],
  ['anthropic-messages', 'Anthropic Messages (/messages)'],
]

export function draftFor(provider: Endpoint | undefined, providers: Endpoint[]) {
  let id = provider?.id ?? 'custom'
  if (!provider) {
    const used = new Set(providers.filter(p => p.saved).map(p => p.id))
    for (let i = 2; used.has(id); i++) id = `custom-${i}`
  }
  return {
    id, key: '', url: provider?.base_url || provider?.preset_url || '',
    api: provider?.api || provider?.preset_api || (provider ? '' : 'openai-responses'),
    additions: [] as string[], changes: new Map<string, boolean>(),
  }
}
export type Draft = ReturnType<typeof draftFor>

export function catalogFor(providers: Endpoint[], models: ModelItem[]) {
  const result = new Map<string, Map<string, ModelInfo>>()
  for (const {provider, id, contextWindow} of models) {
    if (!result.has(provider)) result.set(provider, new Map())
    result.get(provider)!.set(id, {id, contextWindow})
  }
  for (const p of providers) {
    const items = result.get(p.id) ?? new Map<string, ModelInfo>()
    for (const m of p.details) items.set(m.id, {...m, contextWindow: m.contextWindow || items.get(m.id)?.contextWindow})
    result.set(p.id, items)
  }
  return result
}

export function describeModel(m: ModelInfo) {
  const size = m.contextWindow || 0
  const ctx = size >= 1_000_000 ? `${+(size / 1_000_000).toFixed(2)}M` : size >= 1000 ? `${Math.round(size / 1000)}k` : size
  return [m.reasoning && 'Reasoning', m.vision && 'Vision', size > 0 && `${ctx} ctx`].filter(Boolean).join(' / ')
}

export function endpointName(p: Endpoint) {
  return p.id === 'custom' ? p.saved ? p.id : tr('自定义接入点', 'Custom endpoint') : p.label
}

export function endpointHost(p: Endpoint) {
  if (p.oauth) return tr('账号登录 (Pi OAuth)', 'Sign-in (Pi OAuth)')
  try { return new URL(p.base_url || p.preset_url).host } catch { return p.id }
}
