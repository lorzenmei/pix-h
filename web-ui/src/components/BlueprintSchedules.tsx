import { useEffect, useState } from 'react'
import { apiPost } from '../api/client'
import { tr } from '../i18n'
import { errorText } from './blueprintDrafts'

const scheduleApi = '/api/blueprint/schedule/'
interface Item {
  id: string; goal: string; runAt: number; status: 'pending' | 'running' | 'submitted' | 'failed'; batchId?: string; error?: string
}

export function BlueprintSchedules({ project, showBatch, refresh }: {
  project: string; showBatch: (id: string) => void; refresh: () => void
}) {
  const [items, setItems] = useState<Item[]>([])
  const [error, setError] = useState('')
  const [revision, reload] = useState(0)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let live = true, timer = 0
    async function update() {
      let delay = 15000
      try {
        const response = await apiPost<{schedules: Item[]}>(scheduleApi + 'list', { project })
        if (!live) return
        const list = response.schedules
        if (list.some(s => s.status === 'running' || s.status === 'pending')) delay = 3000
        setItems(list); setError('')
      } catch (e) { if (live) setError(errorText(e)) }
      if (live) timer = window.setTimeout(update, delay)
    }
    if (project) void update()
    return () => { live = false; clearTimeout(timer) }
  }, [project, revision])
  const submitted = items.filter(s => s.status === 'submitted').length
  useEffect(() => { if (submitted) refresh() }, [submitted])

  async function cancel(id: string) {
    if (!window.confirm(tr('取消本次预约？草案将保留。', 'Cancel this schedule and keep the draft?'))) return
    setBusy(true)
    try { await apiPost(scheduleApi + 'cancel', { project, id }); reload(n => n + 1) }
    catch (e) { setError(errorText(e)) }
    finally { setBusy(false) }
  }
  if (!items.length && !error) return null
  const labels = { pending: tr('已预约', 'Scheduled'), running: tr('提交中', 'Submitting'),
    submitted: tr('已提交', 'Submitted'), failed: tr('未执行', 'Not launched') }
  return <section className="pix-schedules">
    <strong>{tr('单次预约 · 仅本次后端运行期间有效', 'One-time schedules · current host session only')}</strong>
    {error && <p className="sa2-alert" role="alert">{error}</p>}
    {items.map(item => <div className="pix-draft-row" key={item.id}>
      <span>{labels[item.status]} · {new Date(item.runAt * 1000).toLocaleString()}</span>
      <span className="pix-schedule-goal" title={item.goal}>{item.goal}</span>
      {item.error && <span className="sa2-alert">{item.error}</span>}
      {item.status === 'pending' && <button className="sa2-link" disabled={busy} type="button" onClick={() => void cancel(item.id)}>{tr('取消预约', 'Cancel schedule')}</button>}
      {item.batchId && <button className="sa2-link" type="button" onClick={() => showBatch(item.batchId!)}>{tr('查看执行蓝图', 'View blueprint')}</button>}
    </div>)}
  </section>
}
