import { apiGet, apiPost } from './client'

export type AdvisorMode = 'off' | 'on_demand' | 'periodic'
export type AdvisorScope = 'all' | 'selected'

export interface AdvisorSettings {
  mode: AdvisorMode
  provider: string
  model: string
  interval: number
  scope: AdvisorScope
  projects: string[]
}

export const DEFAULT_ADVISOR_SETTINGS: AdvisorSettings = {
  mode: 'off', provider: '', model: '', interval: 10, scope: 'all', projects: [],
}

export async function fetchAdvisorSettings(): Promise<AdvisorSettings> {
  const res = await apiGet<Partial<AdvisorSettings> & { ok?: boolean }>('/api/advisor/settings')
  return {
    mode: res.mode === 'on_demand' || res.mode === 'periodic' ? res.mode : 'off',
    provider: typeof res.provider === 'string' ? res.provider : '',
    model: typeof res.model === 'string' ? res.model : '',
    interval: Number.isInteger(res.interval) ? Math.max(2, Math.min(50, res.interval!)) : 10,
    scope: res.scope === 'selected' ? 'selected' : 'all',
    projects: Array.isArray(res.projects) ? res.projects.filter((item): item is string => typeof item === 'string') : [],
  }
}

export async function saveAdvisorSettings(patch: Partial<AdvisorSettings>): Promise<AdvisorSettings> {
  const res = await apiPost<Partial<AdvisorSettings> & { ok?: boolean }>('/api/advisor/settings', patch)
  return {
    mode: res.mode === 'on_demand' || res.mode === 'periodic' ? res.mode : 'off',
    provider: typeof res.provider === 'string' ? res.provider : '',
    model: typeof res.model === 'string' ? res.model : '',
    interval: Number.isInteger(res.interval) ? Math.max(2, Math.min(50, res.interval!)) : 10,
    scope: res.scope === 'selected' ? 'selected' : 'all',
    projects: Array.isArray(res.projects) ? res.projects.filter((item): item is string => typeof item === 'string') : [],
  }
}
