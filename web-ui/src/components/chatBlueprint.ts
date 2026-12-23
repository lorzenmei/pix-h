import { tr } from '../i18n'
import type { SlashCatalogItem } from './SlashPopup'

export const blueprintCommand = /^\/(?:blueprint|蓝图)(?:\s+([\s\S]*))?$/i

export function blueprintSlashItem(): SlashCatalogItem {
  return { name: 'blueprint', aliases: ['蓝图'], display: '/blueprint', sub_display: '/蓝图', kind: 'command',
    description: tr('从本次对话生成蓝图草案，先审核再执行', 'Draft a Blueprint from this chat before dispatch'),
    immediate: true, insert: '/blueprint ' }
}

// A local hint, not a routing decision. Never send keystrokes to a model or
// intercept a normal prompt. An unfinished plan published by the AI is a stronger signal.
export function suggestBlueprint(text: string) {
  const value = text.trim().slice(0, 4000)
  if (!value) return false
  if (/^[/$]|^(?:不要|无需|只需|仅需|只分析|只读|解释|what is|explain\b)/i.test(value)) return false
  if (/(?:多智能体|并行开发|分阶段实施|multi-agent|parallel workers)/i.test(value)) return true
  const areas = [/前端|界面|frontend|\bui\b/i, /后端|接口|backend|\bapi\b/i, /重构|迁移|refactor|migrat/i,
    /测试|回归|验收|\btests?\b/i, /打包|部署|发布|deploy|release/i, /文档|documentation/i]
  return areas.filter(pattern => pattern.test(value)).length >= 3
}

export async function chatPost<T>(path: string, body: object, signal: AbortSignal, timeout = 15000): Promise<T> {
  const limit = AbortSignal.timeout(timeout)
  try {
    const response = await fetch('/api/blueprint/' + path, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body), signal: AbortSignal.any([signal, limit]) })
    const data = await response.json()
    if (!response.ok || !data.ok) throw new Error(data.error || `HTTP ${response.status}`)
    return data
  } catch (e) {
    if (limit.aborted) throw new Error(tr('请求超时，请稍后重试。', 'Request timed out. Try again later.'))
    throw e
  }
}
