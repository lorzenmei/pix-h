import type { ModelItem } from '../api/client'

export type PickerModel = ModelItem & { name?: string }
export type PickerModality = 'image' | 'pdf' | 'audio' | 'video'
export type PickerModalitySettings = {
  model: ModelItem | null
  thinkingLevel: string
  /** Only candidates approved by the analyzer capability catalog. */
  models: readonly PickerModel[]
  thinkingLevels: readonly string[]
}

export interface ComposerModelPickerProps {
  /** Visible catalog; the current model is retained separately even when hidden. */
  models: readonly PickerModel[]
  currentModel: PickerModel | null
  thinkingLevels: readonly string[]
  thinkingLevel: string
  onSelectModel: (provider: string, id: string) => void
  onSelectThinking: (level: string) => void
  /** Undefined while settings are unavailable; null means the slot is unassigned. */
  defaultModel?: ModelItem | null
  onSetDefaultModel?: (model: ModelItem | null) => void | Promise<void>
  secondaryDefaultModel?: ModelItem | null
  onSetSecondaryDefaultModel?: (model: ModelItem | null) => void | Promise<void>
  /** Supply only when the selected model is eligible and the state is known. */
  boost?: { enabled: boolean; onToggle: (enabled: boolean) => void | Promise<void> }
  multimodalDefaults?: Partial<Record<PickerModality, PickerModalitySettings>>
  asrProviders?: readonly string[]
  onVerifyAsr?: (provider: string) => Promise<number>
  onSetMultimodalDefault?: (
    modality: PickerModality, change: { model: ModelItem | null } | { thinkingLevel: string },
  ) => void | Promise<void>
  /** Increment to open from a host shortcut or toolbar action (no input interception). */
  openRequest?: number
  /** Change with the active conversation to discard transient picker state. */
  conversationKey?: number | string
}

export const pickerModalities = ['image', 'pdf', 'audio', 'video'] as const
export const modelKey = ({ provider, id }: ModelItem) => JSON.stringify([provider, id])
export const sameModel = (a: ModelItem | null | undefined, b: ModelItem | null | undefined) =>
  !!a && !!b && a.provider === b.provider && a.id === b.id

export function pickerModelGroups(models: readonly PickerModel[], current: PickerModel | null, query: string) {
  const catalog = new Map<string, PickerModel>()
  for (const model of models) {
    if (model.provider && model.id) catalog.set(modelKey(model), model)
  }
  if (current?.provider && current.id && !catalog.has(modelKey(current))) catalog.set(modelKey(current), current)
  const terms = query.toLocaleLowerCase().trim().split(/\s+/).filter(Boolean)
  const groups = new Map<string, PickerModel[]>()
  for (const model of catalog.values()) {
    const text = `${model.provider} ${model.id} ${model.name ?? ''} ${model.provider}/${model.id}`.toLocaleLowerCase()
    if (!terms.every(term => text.includes(term))) continue
    const items = groups.get(model.provider)
    if (items) items.push(model)
    else groups.set(model.provider, [model])
  }
  return [...groups].sort(([a], [b]) => a.localeCompare(b))
}
