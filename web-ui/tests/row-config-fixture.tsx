// Fixture: DSH plugins.row.config renders inline in the installed list (summary) and expands in place.
import { createRoot } from 'react-dom/client'
import { DshRuntimePanel } from '../src/components/DshRuntimePanel'
import { globalSlots } from '../src/kernel/slots'
import '../src/styles/theme.css'
import '../src/styles/plugin-market.css'

const NS = 'row-config-fixture'

function RowForm(props: any) {
  // Mirrors AgenteroPluginSettings: a summary line, or the full form.
  if (props.view === 'summary') return <span data-ns={props.locale}>摘要：尚未配置资料库</span>
  return <label data-view={props.view || 'full'}>资料库路径<input data-testid="vault" defaultValue="" /></label>
}

// Same registration shape Agentero uses: key = "<bundle npm>#<entry id>", locale namespace set.
// Registers as the bundle child, exactly like the SDK mounts Agentero's host client.
globalSlots.register('dsh-sidecar:bundle-aaaa', {
  name: 'plugins.row.config', id: 'row-config-demo#demo-host', title: 'row-config-demo#demo-host', order: 100,
}, (slotProps: any) => <RowForm {...slotProps} locale={NS} />)

const plugin = {
  key: 'dsh-sidecar:row-config-demo', runtime: 'dsh-sidecar', source: 'upstream', id: 'row-config-demo', npm_name: 'row-config-demo',
  name: 'Row Config Demo', version: '1.0.0', description: 'Fixture bundle', enabled: true, state: 'running',
  has_host: true, has_client: true, runtime_status: 'running', client_state: 'mounted', compatibility: 'unverified',
  missing_capabilities: [], routes: [], failures: [], bundle_entries: [
    { id: 'bundle-aaaa', entry_id: 'demo-host', npm_name: 'row-config-demo-host', version: '1.0.0', enabled: true, runtime_status: 'running', client_state: 'mounted', failures: [], routes: [] },
  ],
}

createRoot(document.getElementById('root')!).render(
  <div style={{ padding: 16, maxWidth: 720 }}>
    <DshRuntimePanel installedOnly plugins={[plugin as any]} onChanged={async () => {}} onToast={() => {}} />,
  </div>,
)
