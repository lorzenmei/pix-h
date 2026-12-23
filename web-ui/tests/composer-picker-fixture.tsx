import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { ComposerModelPicker, type PickerModel } from '../src/components/ComposerModelPicker'
import '../src/styles/theme.css'

const main = { provider: 'openai', id: 'gpt-main', name: 'GPT Main' }
const fallback = { provider: 'anthropic', id: 'claude-fallback', name: 'Claude Fallback' }
const vision = { provider: 'openai', id: 'vision', name: 'Vision Chat' }
const choices = [main, fallback, vision, ...Array.from({ length: 30 }, (_, index) => ({ provider: 'other', id: `catalog-${index}` }))]

function Fixture() {
  const [draft, setDraft] = useState('Existing\ndraft')
  const [current, setCurrent] = useState<PickerModel>(main)
  const [primary, setPrimary] = useState<PickerModel | null>(main)
  const [secondary, setSecondary] = useState<PickerModel | null>(fallback)
  const [image, setImage] = useState<PickerModel | null>(vision)
  const [audio, setAudio] = useState<PickerModel | null>(null)
  const [checked, setChecked] = useState(false)
  const [depth, setDepth] = useState('medium')
  const [analyzerDepth, setAnalyzerDepth] = useState('low')
  const [boost, setBoost] = useState(false)
  const [request, setRequest] = useState(0)
  return <form onSubmit={event => { event.preventDefault(); event.currentTarget.dataset.submitted = 'true' }}
    style={{ position: 'absolute', bottom: 12, right: 8, padding: 8, border: '1px solid white' }}>
    <textarea aria-label="Draft" value={draft} onChange={event => setDraft(event.target.value)} />
    <ComposerModelPicker models={choices} currentModel={current} thinkingLevels={['off', 'medium', 'high']}
      thinkingLevel={depth} onSelectThinking={setDepth}
      onSelectModel={(provider, id) => setCurrent(choices.find(model => model.provider === provider && model.id === id)!)}
      defaultModel={primary} onSetDefaultModel={model => { setPrimary(model); if (model?.id === secondary?.id) setSecondary(null) }}
      secondaryDefaultModel={secondary} onSetSecondaryDefaultModel={model => { setSecondary(model); if (model?.id === primary?.id) setPrimary(null) }}
      boost={current.id === main.id ? { enabled: boost, onToggle: setBoost } : undefined}
      multimodalDefaults={{ image: { model: image, models: [vision], thinkingLevel: analyzerDepth, thinkingLevels: ['low', 'high'] },
        audio: { model: audio, models: checked ? [{ provider: 'voice', id: 'transcribe', name: 'transcribe · ASR' }] : [], thinkingLevel: 'low', thinkingLevels: [] } }}
      asrProviders={['voice']} onVerifyAsr={async provider => { setChecked(provider === 'voice'); return provider === 'voice' ? 1 : 0 }}
      onSetMultimodalDefault={(modality, change) => 'model' in change
        ? (modality === 'audio' ? setAudio(change.model) : setImage(change.model)) : setAnalyzerDepth(change.thinkingLevel)}
      openRequest={request} />
    <button type="button" id="shortcut" onClick={() => setRequest(request + 1)}>Open picker from host</button>
  </form>
}

createRoot(document.getElementById('root')!).render(<Fixture />)
