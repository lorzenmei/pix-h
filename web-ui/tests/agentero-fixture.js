import { syncDshRuntimePlugins } from '../src/kernel/dshModuleLoader'
import { globalSlots } from '../src/kernel/slots'

window.diagnose = async factoryProbe => {
  const bundle = AGENTERO_BUNDLE
  const entries = bundle.bundle_entries
  const reports = [], blocked = [], errors = []
  window.addEventListener('error', e => errors.push(e.message))
  window.addEventListener('unhandledrejection', e => errors.push(String(e.reason)))
  const stacks = []
  const origWarn = console.warn
  console.warn = (...args) => {
    const first = args.map(String).join(' ')
    if (first.includes('[pix-dsh')) stacks.push((args[1] instanceof Error ? args[1].stack : first).split('\n').slice(0, 9).join(' | '))
    origWarn(...args)
  }
  window.fetch = async (url, options) => {
    if (url !== '/api/dsh-runtime/client-state' || options?.method !== 'POST') {
      blocked.push(String(url))
      throw Error('Offline fixture')
    }
    const state = JSON.parse(options.body)
    const { npm_name } = entries.find(e => e.id === state.id)
    reports.push({ npm_name, ...state })
    return new Response('{}')
  }
  const slots = () => ['shell.overlay', 'sidebar.panellist', 'sidebar.footer.action', 'main',
    'sidebar.right.tab', 'conversation.session.header.actions', 'conversation.input.activity',
    'conversation.turn.footer', 'settings.section'].flatMap(name =>
    globalSlots.entries(name).map(e => `${name}:${e.key}`))
  // Only the first run describes real bundle compatibility. A fresh standalone pass
  // also exercises factories skipped by package dependency gating, without faking services.
  await syncDshRuntimePlugins(factoryProbe ? entries : [bundle], {})
  const registered = slots()
  await syncDshRuntimePlugins([], {})
  console.warn = origWarn
  return { reports, errors, blocked, registered, remaining: slots(), stacks }
}
