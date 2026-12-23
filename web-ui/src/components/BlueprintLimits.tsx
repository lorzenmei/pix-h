import { tr } from '../i18n'

export interface WriteConflict {
  leftKey: string; rightKey: string; leftPath: string; rightPath: string
}

export function ParallelLimit({ value, disabled, change }: {
  value?: number; disabled: boolean; change: (limit?: number) => void
}) {
  return <label className="pix-parallel-limit">{tr('本次并发上限', 'Batch concurrency cap')}
    <select className="dsw-input" disabled={disabled} value={value || ''}
      onChange={e => change(Number(e.target.value) || undefined)}>
      <option value="">{tr('跟随全局', 'Global policy')}</option>
      {Array.from({ length: 16 }, (_, i) => <option key={i} value={i + 1}>
        {i === 0 ? tr('1 · 串行', '1 · Serial') : String(i + 1)}
      </option>)}
    </select>
    <small className="sa2-muted">{tr('限制同时运行的 Worker 数，不会增加全局名额或限制总 Token。',
      'Limits concurrent workers, not total tokens. Does not increase global capacity.')}</small>
  </label>
}

export function WriteWarning({ conflicts, serial, disabled }: {
  conflicts: WriteConflict[]; serial: () => void; disabled: boolean
}) {
  return <section className="pix-write-warning" role="alert">
    <strong>{tr('并行节点写入范围重叠，任务尚未启动', 'Parallel writes overlap. Nothing has started.')}</strong>
    <ul>{conflicts.map(c => <li key={JSON.stringify([c.leftKey, c.rightKey])}>
      <b>{c.leftKey}</b> <code>{c.leftPath}</code> ↔ <b>{c.rightKey}</b> <code>{c.rightPath}</code>
    </li>)}</ul>
    <p>{tr('可调整写入路径、设置前置依赖，或改为串行。继续并行时将使用原有隔离与合并机制，仍可能需要手动解决冲突。',
      'Change paths, add prerequisites or run serially. Parallel isolated work can still require manual merge resolution.')}</p>
    <button type="button" className="dsw-btn-secondary" disabled={disabled} onClick={serial}>{tr('改为串行', 'Switch to serial')}</button>
  </section>
}
