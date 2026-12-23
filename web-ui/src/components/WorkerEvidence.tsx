import { tr } from '../i18n'
import { formatDuration, type BatchRow, type WorkerCheck, type WorkerDetail, type WorkerMetrics, type WorkerRow } from './workerBoardData'
import './WorkerEvidence.css'

const counter = (n?: number | null) => n == null ? '—' : n.toLocaleString()
export function WorkerTotals({ row }: { row: WorkerMetrics }) {
  const duration = row.elapsedSeconds
  return <span className="pix-worker-totals" title={tr('实测执行时间 · 模型上报 Token，— 表示无数据', 'Measured active time · reported tokens, — if unknown')}>
    {duration == null ? '—' : duration > 0 && duration < 1 ? '<1s' : formatDuration(duration)} · {counter(row.usage?.totalTokens)} Token
  </span>
}

export function BatchTotals({ batch }: { batch: BatchRow }) {
  const reported = batch.reportingWorkers ?? 0
  return <span className="pix-batch-totals">
    {batch.maxParallel != null && <span>{tr('并发上限', 'Batch cap')} {batch.maxParallel}</span>}
    <span title={tr('仅统计 Worker 上报的总量，不含规划模型，也不是计费账单。',
      'Worker-reported totals only. Excludes planning; not a billing statement.')}>
      {tr('已上报', 'Reported')} {counter(batch.reportedTokens)} Token
      {reported < batch.workerCount && ` (${reported}/${batch.workerCount} Worker)`}
    </span>
  </span>
}

function checkLabel(state: WorkerCheck['state']) {
  switch (state) {
    case 'verified': return tr('有效证据', 'Verified')
    case 'observed': return tr('已观察到，节点未成功交付', 'Observed, node not delivered')
    case 'stale': return tr('晚于测试的写入使证据失效', 'Superseded by a later write')
    case 'isolated': return tr('隔离副本中运行，未验证合并结果', 'Isolated run, merged result unverified')
    default: return tr('尚无通过证据', 'No passing evidence')
  }
}

export function WorkerEvidence({ row, detail }: { row: WorkerRow; detail?: WorkerDetail }) {
  const usage = row.usage ?? detail?.usage
  return <section className="pix-worker-evidence">
    <div className="sa-row">
      <strong>{tr('实际执行', 'Execution')}</strong>
      <WorkerTotals row={{ usage, elapsedSeconds: row.elapsedSeconds ?? detail?.elapsedSeconds }}/>
    </div>
    <small className="sa-muted">{tr('输入', 'Input')} {counter(usage?.input)} · {tr('输出', 'Output')} {counter(usage?.output)} · {tr('缓存读', 'Cache read')} {counter(usage?.cacheRead)} · {tr('缓存写', 'Cache write')} {counter(usage?.cacheWrite)} · {tr('— 表示未上报或未测量', '— means unavailable')}</small>
    {row.waitReason && <div className="pix-worker-wait" role="status">{row.waitReason}</div>}
    {detail && <>
      <div>{tr('声明写入范围', 'Declared write scope')} · {detail.writePaths == null ? tr('未声明', 'Not specified')
        : detail.writePaths.length ? <code>{detail.writePaths.join(' · ')}</code> : tr('只读', 'Read only')}</div>
      <div><strong>{tr('验收证据', 'Verification')}</strong> · {detail.checks?.length
        ? `${detail.checks.filter(c => c.state === 'verified').length}/${detail.checks.length}` : tr('未设置验收命令', 'No test commands')}
        {!!detail.repairAttempts && <small> · {tr('自动补验', 'Automatic repairs')} {detail.repairAttempts}</small>}
      </div>
      {detail.checks?.map(check => <div key={check.command} className="pix-check-row" data-state={check.state}>
        <code>{check.command}</code>
        <small>{checkLabel(check.state)}{check.exitCode != null && ` · exit ${check.exitCode}`}
          {!!check.startedAt && ` · ${new Date(check.startedAt * 1000).toLocaleString()}`}</small>
      </div>)}
    </>}
  </section>
}
