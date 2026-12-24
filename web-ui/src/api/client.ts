import type { PluginManifest } from '../kernel/pluginLoader'
import type { DshRuntimeSnapshot } from '../kernel/dshModuleLoader'

export interface SessionMeta {
  file: string
  title: string
  updated_at: number
  unread?: boolean
  pinned?: boolean
  favorite?: boolean
  pin_order?: number
}

export type SessionFlagAction = 'pin' | 'unpin' | 'favorite' | 'unfavorite'

export function setSessionFlag(file: string, action: SessionFlagAction) {
  return apiPost<{ ok: boolean; files: string[]; skipped: number }>('/api/sessions/manage', {
    action, items: [{ file }],
  })
}

export interface ProjectInfo {
  path: string
  name: string
  folders?: string[]
  main_folder?: string
  kind: 'projectless' | 'project'
  sessions: SessionMeta[]
}

export interface ArchivedSessionInfo {
  file: string
  title: string
  cwd: string
  project: string
  messages?: number
  mtime: number
}

export interface ModelItem {
  provider: string
  id: string
  contextWindow?: number
}

export interface ChatPreferences {
  enter_queues_while_running: boolean
  spellcheck_enabled: boolean
  thinking_expanded: boolean
}

export interface BootstrapData {
  version: string
  theme: 'dark' | 'light'
  codemode: 'off' | 'on' | 'only'
  skills_mode: string
  mcp_enabled: boolean
  superagent_enabled?: boolean
  constitution_enabled?: boolean
  plugin_offer_enabled?: boolean
  minimal_ui?: boolean
  project_memory_enabled?: boolean
  memory_default_global?: boolean
  blueprint_enabled?: boolean
  task_list_view?: 'project' | 'time'
  conversation_preferences?: ChatPreferences
  disabled_models?: ModelItem[]
  active_project: string
  default_model: ModelItem | null
  models: ModelItem[]
  projects: ProjectInfo[]
  plugins: PluginManifest[]
  dsh_runtime?: DshRuntimeSnapshot
  memory: { total?: number; projects?: number }
}

export async function apiGet<T>(url: string): Promise<T> {
  const res = await fetch(url)
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json()
}

export async function apiPost<T>(url: string, body: any): Promise<T> {
  const res = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`)
  return data
}

export async function apiPut<T>(url: string, body: any): Promise<T> {
  const res = await fetch(url, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`)
  return data
}

export async function apiDelete<T>(url: string): Promise<T> {
  const res = await fetch(url, { method: 'DELETE' })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`)
  return data
}
