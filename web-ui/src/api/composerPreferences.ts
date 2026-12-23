import { useCallback, useEffect, useMemo, useState } from 'react'
import { apiGet, apiPost, type ModelItem } from './client'
import { pickerModalities, type PickerModality, type PickerModalitySettings, type PickerModel } from '../components/composerModelPickerData'

const endpoint = '/api/settings/composer-models'
const thinkingLevels = ['off', 'minimal', 'low', 'medium', 'high', 'xhigh']

interface State {
  primary: ModelItem | null
  secondary: ModelItem | null
  modalities: Record<PickerModality, { model: ModelItem | null; thinking: string }>
  models: (PickerModel & { modalities: PickerModality[]; task?: 'asr' })[]
  asrProviders?: string[]
}

type Change = { slot: 'primary' | 'secondary'; model: ModelItem | null }
  | { modality: PickerModality; model?: ModelItem | null; thinking?: string }

export function useComposerPreferences() {
  const [state, setState] = useState<State>()
  const refresh = useCallback(async () => setState(await apiGet<State>(endpoint)), [])
  useEffect(() => { void refresh().catch(() => {}) }, [refresh])
  const save = useCallback(async (change: Change) => setState(await apiPost<State>(endpoint, change)), [])
  const verifyAsr = useCallback(async (provider: string) => {
    const next = await apiPost<State>(endpoint, { verify_asr: provider })
    setState(next)
    return next.models.filter(model => model.provider === provider && model.task === 'asr').length
  }, [])
  const multimodalDefaults = useMemo(() => {
    if (!state) return undefined
    const options: Partial<Record<PickerModality, PickerModalitySettings>> = {}
    for (const modality of pickerModalities) {
      const current = state.modalities[modality]
      if (!current) continue
      options[modality] = { model: current.model, thinkingLevel: current.thinking,
        models: state.models.filter(model => model.modalities.includes(modality)), thinkingLevels }
    }
    return options
  }, [state])
  return { defaultModel: state?.primary, secondaryDefaultModel: state?.secondary, multimodalDefaults,
    asrProviders: state?.asrProviders, verifyAsr, refresh, save }
}
