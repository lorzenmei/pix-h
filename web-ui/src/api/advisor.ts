import { apiGet, apiPost } from './client'

export type AdvisorMode = 'off' | 'on_demand' | 'periodic' | 'guided'
export type AdvisorScope = 'all' | 'selected'
export type AdvisorStrategy = 'economy' | 'balanced' | 'strict'

export interface AdvisorSettings {
  mode: AdvisorMode
  provider: string
  model: string
  interval: number
  scope: AdvisorScope
  projects: string[]
  style: 'autonomous' | 'supervised'
  strategy: AdvisorStrategy
  maxCalls: number
  maxTokens: number // cumulative budget; zero uses the strategy default
  allowCrossProvider: boolean
}

export const DEFAULT_ADVISOR_SETTINGS: AdvisorSettings = {
  mode: 'off', provider: '', model: '', interval: 10, scope: 'all', projects: [],
  style: 'autonomous', strategy: 'balanced', maxCalls: 0, maxTokens: 0, allowCrossProvider: false,
}

export interface AdvisorSnapshot {
  settings: AdvisorSettings
  overridden: boolean
  sessionAvailable: boolean
}

type Response = Partial<AdvisorSettings> & { overridden?: boolean; sessionAvailable?: boolean }
const route = '/api/advisor/settings'

function budget(value: unknown, maximum: number): number {
  return typeof value === 'number' && Number.isInteger(value) && value > 0 ? Math.min(value, maximum) : 0
}

function snapshot(res: Response): AdvisorSnapshot {
  const settings: AdvisorSettings = {
    mode: res.mode === 'on_demand' || res.mode === 'periodic' || res.mode === 'guided' ? res.mode : 'off',
    provider: typeof res.provider === 'string' ? res.provider : '',
    model: typeof res.model === 'string' ? res.model : '',
    interval: Number.isInteger(res.interval) ? Math.max(2, Math.min(50, res.interval!)) : 10,
    scope: res.scope === 'selected' ? 'selected' : 'all',
    projects: Array.isArray(res.projects) ? res.projects.filter((item): item is string => typeof item === 'string') : [],
    style: res.style === 'autonomous' ? 'autonomous' : 'supervised',
    strategy: res.strategy === 'economy' || res.strategy === 'strict' ? res.strategy : 'balanced',
    maxCalls: budget(res.maxCalls, 50),
    maxTokens: budget(res.maxTokens, 1_000_000),
    allowCrossProvider: res.allowCrossProvider === true,
  }
  return { settings, overridden: res.overridden === true, sessionAvailable: res.sessionAvailable === true }
}

export async function fetchAdvisorSettings(sessionFile = ''): Promise<AdvisorSnapshot> {
  const query = sessionFile ? `?sessionFile=${encodeURIComponent(sessionFile)}` : ''
  return snapshot(await apiGet<Response>(route + query))
}

export async function saveAdvisorSettings(
  patch: Partial<AdvisorSettings>, sessionFile: string, expectedOverridden: boolean, override?: boolean,
): Promise<AdvisorSnapshot> {
  if (!sessionFile && (expectedOverridden || override !== undefined)) throw new Error('Missing advisor session file')
  const body = sessionFile ? { ...patch, sessionFile, expectedOverridden, override } : patch
  return snapshot(await apiPost<Response>(route, body))
}
