import {createRoot} from 'react-dom/client'
import {useState} from 'react'
import '../src/styles/theme.css'
import '../src/styles/workspace.css'
import {SettingsPage} from '../src/components/SettingsPage'
import {useComposerPreferences} from '../src/api/composerPreferences'
import type {ModelItem} from '../src/api/client'

const noop = () => {}
let primary: ModelItem | null = {provider: 'custom', id: 'flagship'}
const models = ['flagship', 'vision-mini', ...Array.from({length: 120}, (_, i) => `sample-${i}`)]
const preset = {id: 'deepseek', label: 'DeepSeek', preset_url: 'https://api.example.test/v1', preset_api: 'openai-completions',
  saved: false, configured: false, models: [] as string[], details: [] as any[], base_url: '', api: '', masked_key: ''}
const providers = [preset, {...preset, id: 'custom', label: 'custom', saved: true, configured: true, base_url: 'https://relay.example.test/v1',
  api: 'openai-responses', masked_key: 'demo...0000', models, details: models.map((id, i) => ({id, reasoning: i !== 1, vision: i < 2, contextWindow: 872000}))}]
const writes: any[] = []
Object.assign(window, {writes, confirm: () => false})
window.fetch = async (path, options) => {
  const body = JSON.parse(String(options?.body || '{}'))
  if (options?.body) writes.push({path, body})
  switch (path) {
    case '/api/auth': return Response.json({providers, default_model: primary})
    case '/api/auth/models': return Response.json({models: ['example-a', 'example-b']})
    case '/api/auth/key': {
      const ids = body.models.split(',')
      providers.push({...preset, saved: true, configured: true, label: body.provider, id: body.provider, models: ids,
        base_url: body.base_url, api: body.api, details: ids.map((id: string) => ({id}))})
      return Response.json({ok: true})
    }
    case '/api/settings/models': return Response.json({disabled_models: body.changes.filter((r: any) => !r.enabled)})
    case '/api/settings/composer-models':
      if (body.slot) primary = body.model
      return Response.json({primary, models: [], modalities: {image: {model: null, thinking: 'low'}}})
    default: throw new Error(`Unexpected fetch ${path}`)
  }
}
function Fixture() {
  const [disabled, setDisabled] = useState<ModelItem[]>([])
  return <SettingsPage onBack={noop} models={[]} disabledModels={disabled} preferences={useComposerPreferences()}
    onDisabledChange={setDisabled} onCatalogChange={noop} onCodex={noop} onDelegateExpert={noop} onToast={noop} />
}
createRoot(document.getElementById('root')!).render(<Fixture />)
