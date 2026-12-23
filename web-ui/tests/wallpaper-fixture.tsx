import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { RightPanel } from '../src/components/RightPanel'
import { syncPlugins, type PluginManifest } from '../src/kernel/pluginLoader'
import '../src/styles/theme.css'
import '../src/styles/workspace.css'

const manifest: PluginManifest = { id: 'dsh-shell-wallpaper', name: 'Wallpaper', version: '1.0.1',
  enabled: true, description: 'Fixture', rev: 'fixture', bundle_url: '/plugin.mjs' }
const ui = { openRightTab() {}, toast(message: string) { document.body.dataset.toast = message } }

function Fixture() {
  const [open, setOpen] = useState(false)
  const [enabled, setEnabled] = useState(true)
  const [activeTab, setActiveTab] = useState('')
  useEffect(() => { void syncPlugins(enabled ? [manifest] : [], ui) }, [enabled])
  return <div className="app-shell">
    <div className="left-sidebar">Project</div>
    <main className="center-pane">
      <div>
        <button id="toggle-panel" onClick={() => setOpen(!open)}>Settings</button>
        <button id="toggle-plugin" onClick={() => setEnabled(!enabled)}>Toggle plugin</button>
        <button id="light" onClick={() => { document.documentElement.dataset.theme = 'light' }}>Light</button>
      </div>
    </main>
    <RightPanel open={open} activeTabKey={activeTab} slotProps={{}} onSelectTab={setActiveTab}
      onClose={() => setOpen(false)} onOpenMarket={() => {}} />
  </div>
}

createRoot(document.getElementById('root')!).render(<Fixture />)
