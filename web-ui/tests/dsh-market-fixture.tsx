import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { syncDshRuntimePlugins } from '../src/kernel/dshModuleLoader'
import { DshMainPanel, DshSidebarPanels, useDshNavigation, type DshPanel } from '../src/kernel/dshLayout'
import { DshInstallForm } from '../src/components/DshInstallForm'
import type { MarketRequest } from '../src/components/PluginInventory'

function Fixture() {
  const [page, setPage] = useState<'chat' | DshPanel>('chat')
  const [request, setRequest] = useState<MarketRequest>()
  useDshNavigation(setPage)
  useEffect(() => {
    const handle = (event: Event) => setRequest((event as CustomEvent).detail)
    window.addEventListener('pix:dsh-manage', handle)
    void fetch('/api/dsh-runtime/status').then(r => r.json()).then(runtime =>
      syncDshRuntimePlugins(runtime.plugins, { toast: console.log, openRightTab: console.log }))
    return () => window.removeEventListener('pix:dsh-manage', handle)
  }, [])
  return <div style={{ display: 'flex', height: '96vh' }}>
    <aside><DshSidebarPanels active={typeof page === 'string' ? undefined : page} />
      <output id="request">{request && JSON.stringify(request)}</output>
      {request?.package && <DshInstallForm request={request} busy={false} onInstall={async () => {
        document.body.dataset.installed = 'unexpected'
      }}/>}
    </aside>
    {typeof page !== 'string' && <DshMainPanel panel={page} />}
  </div>
}
createRoot(document.getElementById('root')!).render(<Fixture />)
