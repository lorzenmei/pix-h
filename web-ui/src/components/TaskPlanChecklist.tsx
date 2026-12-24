import { useEffect, useState } from 'react'
import { AlertCircle, Check, ChevronRight, Circle, CircleDot, Minus } from 'lucide-react'
import { planStepDone, type PlanStatus, type PlanStep } from '../api/taskPlan'
import { tr } from '../i18n'

const icons = { pending: Circle, in_progress: CircleDot, completed: Check, blocked: AlertCircle, skipped: Minus }

function statusLabel(status: PlanStatus) {
  switch (status) {
    case 'pending': return tr('待处理', 'Pending')
    case 'in_progress': return tr('进行中', 'In progress')
    case 'completed': return tr('已完成', 'Completed')
    case 'blocked': return tr('受阻', 'Blocked')
    case 'skipped': return tr('已跳过', 'Skipped')
  }
}

export function TaskPlanChecklist({ plan, sticky = false, busy = false }: {
  plan: readonly PlanStep[]; sticky?: boolean; busy?: boolean
}) {
  const [open, setOpen] = useState(sticky && busy)
  useEffect(() => { setOpen(sticky && busy) }, [sticky, busy])
  const done = plan.filter(planStepDone).length
  const current = busy ? plan.find(step => step.status === 'in_progress') : undefined
  const outstanding = !busy && done < plan.length
  return <section className={sticky ? 'pix-task-plan pix-task-plan-sticky' : 'pix-task-plan'}>
    <button type="button" className="pix-task-plan-toggle" aria-expanded={open} onClick={() => setOpen(value => !value)}>
      <ChevronRight size={14} aria-hidden="true" />
      <strong>{tr('计划清单', 'Task checklist')}</strong>
      <span>{done}/{plan.length}</span>
      {current && <span className="pix-task-plan-current" title={current.title}>{current.title}</span>}
      {outstanding && <span className="pix-task-plan-current">{tr('未完成', 'Incomplete')}</span>}
    </button>
    {open && <ol className="pix-task-plan-steps">
      {plan.map(({ id, title, status }, index) => {
        const Icon = icons[status]
        const label = status === 'in_progress' && !busy ? tr('上次进行到此', 'Last in progress') : statusLabel(status)
        return <li key={index} data-status={status}>
          <Icon size={14} aria-hidden="true" />
          <span>{id && `${id} · `}{title}</span><small>{label}</small>
        </li>
      })}
    </ol>}
  </section>
}
