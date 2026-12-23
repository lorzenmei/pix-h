import { useEffect, useId, useState, type ReactNode } from 'react'
import { RefreshCw } from 'lucide-react'
import { apiGet, apiPost } from '../api/client'
import { tr, useLanguage } from '../i18n'
import './AdvancedOptions.css'

export type AdvancedOptionsTab = 'engine' | 'resources' | 'performance' | 'subagents'
export interface AdvancedSettings {
  lite_system_prompt: boolean
  title_local_only: boolean
  mcp_enabled: boolean
  codemode: 'off' | 'on' | 'only'
  sensitive_filter_enabled: boolean
  superagent_enabled: boolean
  subagents_enabled: boolean
  subagent_max_agents: number
  subagent_max_depth: number
  subagent_max_turns: number
  subagent_idle_ttl_minutes: number
}
export type AdvancedPatch = Partial<AdvancedSettings>
const ROOT = '/api/settings/advanced'
export const getAdvancedSettings = () => apiGet<AdvancedSettings>(ROOT)
export const saveAdvancedPreference = (patch: AdvancedPatch) => apiPost<AdvancedSettings>(ROOT, patch)

export interface AdvancedOptionsProps {
  tab: AdvancedOptionsTab
  sessionFile?: string
  onToast: (message: string) => void
  onSettingsChanged?: (settings: AdvancedSettings) => void
}

const saved = () => tr('已保存。', 'Saved.')
const loadError = () => tr('无法读取高级设置或诊断数据。', 'Could not load advanced settings or diagnostics.')
const saveError = () => tr('无法保存高级设置，请重试。', 'Could not save advanced settings. Try again.')

function Field({ title, hint, children }: { title: string; hint?: string; children: (id: string) => ReactNode }) {
  const id = useId()
  return <div className="advanced-field">
    <div><label htmlFor={id}>{title}</label>{hint && <div id={`${id}-hint`} className="dsw-muted">{hint}</div>}</div>
    {children(id)}
  </div>
}

function Retry({ onClick }: { onClick: () => void }) {
  return <div role="alert" className="advanced-header"><span>{loadError()}</span><Refresh onClick={onClick} /></div>
}
function Refresh({ onClick, disabled }: { onClick: () => void; disabled?: boolean }) {
  return <button type="button" className="dsw-btn-secondary" disabled={disabled} onClick={onClick}><RefreshCw size={14} />{tr('刷新', 'Refresh')}</button>
}
function Loading() { return <p className="dsw-muted" role="status">{tr('正在加载', 'Loading')}</p> }

function Preferences({ subagents, onToast, onSettingsChanged }: Pick<AdvancedOptionsProps, 'onToast' | 'onSettingsChanged'> & { subagents?: boolean }) {
  const [settings, setSettings] = useState<AdvancedSettings>()
  const [reload, setReload] = useState(0)
  const [failed, setFailed] = useState(false)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let live = true
    getAdvancedSettings().then(value => { if (live) setSettings(value) }, () => { if (live) setFailed(true) })
    return () => { live = false }
  }, [reload])
  async function update(patch: AdvancedPatch) {
    setBusy(true)
    try {
      const value = await saveAdvancedPreference(patch)
      setSettings(value)
      onSettingsChanged?.(value)
      onToast(saved())
    } catch { onToast(saveError()) }
    finally { setBusy(false) }
  }
  if (failed) return <Retry onClick={() => { setFailed(false); setReload(n => n + 1) }} />
  if (!settings) return <Loading />

  type ToggleKey = 'lite_system_prompt' | 'title_local_only' | 'mcp_enabled' | 'sensitive_filter_enabled' | 'superagent_enabled' | 'subagents_enabled'
  const toggle = (key: ToggleKey, title: string, hint: string) => <Field title={title} hint={hint}>
    {id => <input id={id} type="checkbox" aria-describedby={`${id}-hint`} disabled={busy} checked={settings[key]}
      onChange={e => void update({ [key]: e.target.checked })} />}
  </Field>
  type LimitKey = 'subagent_max_agents' | 'subagent_max_depth' | 'subagent_max_turns' | 'subagent_idle_ttl_minutes'
  function limit(key: LimitKey, title: string, values: number[], label: (value: number) => string, hint?: string) {
    const current = settings![key]
    return <Field title={title} hint={hint}>{id => <select className="composer-select" id={id} value={current}
      aria-describedby={hint ? `${id}-hint` : undefined} disabled={busy} onChange={e => void update({ [key]: Number(e.target.value) })}>
      {!values.includes(current) && <option disabled value={current}>{current} ({tr('已自定义', 'Custom')})</option>}
      {values.map(v => <option value={v} key={v}>{label(v)}</option>)}
    </select>}</Field>
  }
  return <div className="dsw-surface-card advanced-card">
    {subagents ? <>
      {toggle('subagents_enabled', tr('启用子智能体工具 (Subagents)', 'Enable subagent tools'), tr('新启动的会话会加载进程内子智能体工具，可共享父会话工具连接。', 'Newly launched chats load in-process subagents that share the parent’s tool connections.'))}
      {limit('subagent_max_agents', tr('单线程最大活跃子智能体数', 'Max active subagents per thread'), [2, 4, 6, 8, 12, 16], v => v === 6 ? tr('6 个 (默认)', '6 (default)') : String(v))}
      {limit('subagent_max_depth', tr('子智能体最大嵌套深度', 'Max subagent nesting depth'), [1, 2, 3, 4], v => v === 1 ? tr('1 层 (仅主线程可创建 · 默认)', '1 (main thread only, default)') : String(v))}
      {limit('subagent_max_turns', tr('单次运行最大轮数', 'Max turns per run'), [30, 60, 100, 200, 0], v => v === 0 ? tr('无限制 (仅防死循环保护)', 'Unlimited (loop guard only)') : v === 60 ? tr('60 轮 (默认)', '60 (default)') : String(v))}
      {limit('subagent_idle_ttl_minutes', tr('空闲自动回收时间', 'Idle cleanup timeout'), [5, 10, 30, 60, 0], v => v === 0 ? tr('仅手动回收', 'Manual only') : v === 10 ? tr('10 分钟 (默认)', '10 min (default)') : `${v} ${tr('分钟', 'min')}`, tr('空闲回收设置适用于下一次安排的计时器。', 'Applies when the next idle timer is scheduled.'))}
    </> : <>
      {toggle('lite_system_prompt', tr('精简模式（精简系统提示词）', 'Lite system prompt'), tr('减少 Pix 系统提示词的 Token。新启动的会话生效。', 'Reduce Pix system prompt tokens. Applies to newly launched chats.'))}
      {toggle('title_local_only', tr('对话标题仅本地推导（不调用模型）', 'Use local-only chat titles'), tr('新对话只从首条任务推导标题，不为生成标题调用模型。', 'Derive new chat titles from the first task without a separate model call.'))}
      {toggle('mcp_enabled', tr('启用 MCP 工具 (cad 等)', 'Enable MCP tools (CAD, etc.)'), tr('关闭后，新启动的会话不加载 MCP 工具。', 'When off, newly launched chats do not load MCP tools.'))}
      <Field title={tr('PTC 编程式工具调用 (codemode)', 'Programmatic tool calling (codemode)')}
        hint={tr('通过 QuickJS 批量调用工具；仅编程式模式会隐藏常规工具。新启动的会话生效。', 'Batch tool calls through QuickJS. Programmatic only hides normally exposed tools. Applies to newly launched chats.')}>
        {id => <select id={id} aria-describedby={`${id}-hint`} className="composer-select" disabled={busy} value={settings.codemode}
          onChange={e => void update({ codemode: e.target.value as AdvancedSettings['codemode'] })}>
          <option value="off">{tr('关闭', 'Off')}</option><option value="on">{tr('启用', 'On')}</option><option value="only">{tr('仅编程式调用', 'Programmatic only')}</option>
        </select>}
      </Field>
      {toggle('sensitive_filter_enabled', tr('过滤敏感凭据（自动脱敏 API Key / Token）', 'Redact sensitive credentials'), tr('实时过滤工具输出及模型请求内容中的已知凭据。并非所有格式都能识别。', 'Redact known credentials from tool outputs and model requests immediately. Not all formats can be detected.'))}
      {toggle('superagent_enabled', tr('启用 SuperAgent', 'Enable SuperAgent'), tr('启用独立 Worker 看板和新任务派发。关闭不会取消已运行的任务。', 'Enable the standalone Worker board and new dispatches. Disabling does not cancel running tasks.'))}
    </>}
  </div>
}

const RESOURCE_LABELS = {
  account_concurrency: ['账户并发上限', 'Concurrent requests per account'],
  background_concurrency: ['全局后台并发上限', 'Global background concurrency'],
  global_concurrency: ['全局并发上限', 'Global concurrency'],
  queue_timeout_seconds: ['排队超时（秒）', 'Queue timeout (seconds)'],
  max_queue: ['最大排队请求数', 'Maximum queued requests'],
  rpm: ['每账户每分钟请求数（RPM）', 'Requests per minute per account (RPM)'],
  tpm: ['每账户每分钟令牌数（TPM）', 'Tokens per minute per account (TPM)'],
  retry_max_attempts: ['最大尝试次数（含首次）', 'Maximum attempts (including the first)'],
  retry_base_seconds: ['重试基础退避（秒）', 'Base retry backoff (seconds)'],
  retry_max_seconds: ['重试最大退避（秒）', 'Maximum retry backoff (seconds)'],
  background_workers: ['后台工作线程数', 'Background worker threads'],
  superagent_max_workers: ['SuperAgent 同时执行 Worker 数', 'Concurrent SuperAgent Workers'],
} as const

type ResourceKey = keyof typeof RESOURCE_LABELS
type ResourcesData = {
  settings: Record<ResourceKey, number>
  bounds: Record<ResourceKey, [number, number]>
  coordinator: { broker_running: boolean; active: number; queued: number; background_active: number }
}
const RESOURCE_KEYS = Object.keys(RESOURCE_LABELS) as ResourceKey[]
const RESOURCES = `${ROOT}/resources`

function Resources({ onToast }: Pick<AdvancedOptionsProps, 'onToast'>) {
  const [data, setData] = useState<ResourcesData>()
  const [draft, setDraft] = useState<Partial<Record<ResourceKey, string>>>({})
  const [reload, setReload] = useState(0)
  const [failed, setFailed] = useState(false)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let live = true
    apiGet<ResourcesData>(RESOURCES).then(value => { if (live) setData(value) }, () => { if (live) setFailed(true) })
    return () => { live = false }
  }, [reload])
  async function save() {
    if (!data) return
    const patch = Object.fromEntries(RESOURCE_KEYS.filter(k => draft[k] !== undefined && data.settings[k] !== Number(draft[k])).map(k => [k, Number(draft[k])]))
    if (!Object.keys(patch).length) { setDraft({}); return }
    setBusy(true)
    try {
      setData(await apiPost<ResourcesData>(RESOURCES, patch))
      setDraft({})
      onToast(saved())
    } catch { onToast(saveError()) }
    finally { setBusy(false) }
  }
  if (failed) return <Retry onClick={() => { setFailed(false); setReload(n => n + 1) }} />
  if (!data) return <Loading />
  return <form className="advanced-stack" onSubmit={e => { e.preventDefault(); void save() }}>
    <p className="dsw-muted">{tr('这些是本地调度限制，不代表服务端真实配额；账户限制默认应用于所有账户，不按模型拆分。', 'These are local scheduling limits, not provider quotas. Account limits are applied per account, not per model.')}</p>
    <div className="dsw-surface-card advanced-card">
      {RESOURCE_KEYS.map(key => <Field key={key} title={tr(RESOURCE_LABELS[key][0], RESOURCE_LABELS[key][1])} hint={key === 'rpm' || key === 'tpm'
        ? tr('0 = 未配置，不推断', '0 = no local limit') : key === 'background_workers'
          ? tr('网页端用于本地后台媒体批处理；调度另受模型请求并发限制。', 'On the web host this controls local background media batching; model request concurrency is enforced separately.') : undefined}>
        {id => <input id={id} className="composer-select advanced-number" type="number" min={data.bounds[key][0]} max={data.bounds[key][1]}
          step={key === 'retry_base_seconds' || key === 'retry_max_seconds' ? 0.001 : 1} required disabled={busy}
          value={draft[key] ?? String(data.settings[key])} onChange={e => setDraft(prev => ({ ...prev, [key]: e.target.value }))} />}
      </Field>)}
    </div>
    <p className="dsw-muted">{tr('保存时会校正互相依赖的并发与退避上限。不会中断正在运行的任务。重试设置在 Pi 下次启动或重新加载后生效。', 'Saving normalizes dependent concurrency and backoff limits. Active work is not interrupted. Retry changes apply when Pi restarts or reloads.')}</p>
    <p className="dsw-muted">{tr('普通会话在兼容的 Pi CLI 中，每次失败最多额外尝试 2 次、每次退避最多 5 秒；更低设置仍有效。此上限不修改已保存的设置，也不包含排队或推理时间。', 'On compatible Pi versions, foreground chat allows at most two retries per failed response, with at most five seconds of backoff each. Lower settings still apply. This cap does not change saved settings or include queue or inference time.')}</p>
    <p className="dsw-muted">{tr('仅支持协调钩子的 Pi CLI 才能应用这些限制。', 'Enforcement requires a Pi CLI with coordination hooks.')}</p>
    <div className="advanced-header">
      <span className="dsw-muted">{data.coordinator.broker_running
        ? `${tr('本地调度器已运行', 'Local coordinator running')} · ${data.coordinator.active} ${tr('执行中', 'active')} · ${data.coordinator.queued} ${tr('排队', 'queued')}`
        : tr('本地调度器尚未运行。', 'The local coordinator is not running yet.')}</span>
      <button type="submit" className="dsw-btn-primary" disabled={busy || !Object.keys(draft).length}>{tr('保存', 'Save')}</button>
    </div>
  </form>
}

function useRead<T>(url: string) {
  const [reload, setReload] = useState(0)
  const [result, setResult] = useState<{ url: string; value?: T; failed?: boolean }>()
  useEffect(() => {
    let live = true
    apiGet<T>(url).then(value => { if (live) setResult({ url, value }) }, () => { if (live) setResult({ url, failed: true }) })
    return () => { live = false }
  }, [url, reload])
  return { ...(result?.url === url ? result : undefined), refresh: () => { setResult(undefined); setReload(n => n + 1) } }
}

const diagnosticURL = (type: 'performance' | 'subagents', sessionFile: string, agentId = '') => `${ROOT}/${type}?${new URLSearchParams({ sessionFile, ...(agentId ? { agentId } : {}) })}`

type Signal = { status: string; elapsed_ms: number; marks_ms: Record<string, number>; tool_count: number; tool_total_ms: number;
  tool_executions: { tool: string; execution_ms: number; arguments_to_execution_ms: number | null; is_error: boolean }[];
  retry_events: number; retry_backoff_ms?: number; connect_timeouts?: number;
  request_admissions: number; request_wait_ms: Record<string, number>;
  queue_events: number; queue_total_ms: number; queue_max_ms: number }
type PerformanceData = { selected: boolean; available: boolean; current?: Signal; history?: Signal[]; context_stats?: { tokens: number; context_window: number } }
const MARKS: Record<string, readonly [string, string]> = {
  prompt_dispatch: ['提交 RPC', 'RPC dispatch'], agent_started: ['任务开始', 'Agent start'],
  first_assistant_event: ['首个助理事件', 'First assistant event'], first_content_received: ['首个内容事件（含思考或工具）', 'First content event (including thinking or tools)'],
  first_text_received: ['首段正文到达主机', 'First answer text received by host'],
  first_tool_arguments_started: ['开始生成工具参数', 'Tool arguments started'], first_tool_arguments_completed: ['首批工具参数完成', 'First tool arguments completed'],
  first_tool_execution_started: ['首个工具开始执行', 'First tool execution'], settled_received: ['收到任务结束事件', 'Settlement received'],
}
const statuses: Record<string, readonly [string, string]> = {
  running: ['运行中', 'Running'], settled: ['已结束', 'Settled'], aborted: ['已停止', 'Aborted'], error: ['错误', 'Error'],
  offline: ['Pi 断开', 'Pi offline'], dispatch_failed: ['发送失败', 'Dispatch failed'], handled: ['已由本地命令处理', 'Handled locally'],
  idle: ['空闲', 'Idle'], completed: ['已完成', 'Completed'], closed: ['已关闭', 'Closed'],
}
const units = (ms: number) => `${ms.toLocaleString(undefined, { maximumFractionDigits: 2 })} ms`
function Status({ value }: { value: string }) {
  return <span className="dsw-tag">{Object.hasOwn(statuses, value) ? tr(...statuses[value]) : value || '—'}</span>
}

function Timing({ report }: { report: Signal }) {
  return <>
    <dl className="advanced-metrics">
      {Object.entries(report.marks_ms).filter(([key]) => MARKS[key]).map(([key, value]) => <div key={key}><dt>{tr(...MARKS[key])}</dt><dd>{units(value)}</dd></div>)}
      <div><dt>{tr('工具执行（次数 / 累计）', 'Tool executions (count / total)')}</dt><dd>{report.tool_count} · {units(report.tool_total_ms)}</dd></div>
      <div><dt>{tr('重试次数', 'Retry events')}</dt><dd>{report.retry_events}</dd></div>
      {!!report.retry_backoff_ms && <div><dt>{tr('已安排的退避时间', 'Scheduled backoff')}</dt><dd>{units(report.retry_backoff_ms)}</dd></div>}
      {!!report.connect_timeouts && <div><dt>{tr('连接超时次数', 'Connection timeouts')}</dt><dd>{report.connect_timeouts}</dd></div>}
      {report.request_admissions > 0 && <div><dt>{tr('请求调度等待（次数 / 累计）', 'Admission waits (count / total)')}</dt><dd>{report.request_admissions} · {units(Object.values(report.request_wait_ms).reduce((sum, v) => sum + v, 0))}</dd></div>}
      {report.queue_events > 0 && <div><dt>{tr('任务排队（次数 / 最久）', 'Chat queue (count / longest wait)')}</dt><dd>{report.queue_events} · {units(report.queue_max_ms)}</dd></div>}
    </dl>
    {report.tool_executions.length > 0 && <details><summary>{tr('工具执行明细', 'Tool execution details')}</summary>
      <ul className="advanced-tools">{report.tool_executions.map((tool, index) => <li key={index}><code>{tool.tool}</code> · {units(tool.execution_ms)}
        {tool.arguments_to_execution_ms !== null && ` · ${tr('参数到执行', 'Arguments to execution')}: ${units(tool.arguments_to_execution_ms)}`}
        {tool.is_error && ` · ${tr('错误', 'Error')}`}</li>)}</ul>
    </details>}
  </>
}

function Performance({ sessionFile }: { sessionFile: string }) {
  const { value, failed, refresh } = useRead<PerformanceData>(diagnosticURL('performance', sessionFile))
  if (failed) return <Retry onClick={refresh} />
  return <div className="advanced-stack">
    <div className="advanced-header"><p className="dsw-muted">{tr('首事件和首内容时间基于本地收到的 RPC 事件，不是网络首字节或服务端推理时间。并行工具的耗时可能重叠。', 'First-event and first-content timings measure local RPC receipt, not network first byte or provider inference time. Parallel tool durations may overlap.')}</p><Refresh onClick={refresh} disabled={!value} /></div>
    {!value ? <Loading /> : !value.available || !value.current ? <p className="dsw-muted">{value.selected
      ? tr('当前对话尚无本次服务运行期间的任务指标。', 'No task metrics are available for this chat since the host started.')
      : tr('请先选择或发送一条对话任务。', 'Select a chat or send a task first.')}</p> : <>
      <div className="dsw-surface-card advanced-card">
        <div className="advanced-header"><strong>{tr('最近任务', 'Latest task')} · {units(value.current.elapsed_ms)}</strong><Status value={value.current.status}/></div>
        {value.context_stats && <p className="dsw-muted">{tr('上下文用量', 'Context usage')}: {value.context_stats.tokens} / {value.context_stats.context_window || '—'}</p>}
        <Timing report={value.current} />
      </div>
      {(value.current.status === 'running' ? [...(value.history ?? [])] : (value.history ?? []).slice(0, -1)).reverse().map((report, index) => <details key={index} className="dsw-surface-card advanced-card">
        <summary>{tr('之前的任务', 'Previous task')} · {units(report.elapsed_ms)} · <Status value={report.status} /></summary><Timing report={report} />
      </details>)}
    </>}
  </div>
}

type Agent = { id: string; name: string; role: string; model: string; status: string; turns: number; depth: number; maxTurns: number; toolCallsCount: number; elapsedMs: number }
type AgentDetail = Agent & { task: string; output: string; error: string; transcript: { role: string; toolName: string; text: string; pending: boolean }[] }
type InspectorData = { agents: Agent[]; archived?: Agent[]; archivedCount?: number; selected: boolean; limited: boolean; agent?: AgentDetail }
function AgentInspector({ sessionFile }: { sessionFile: string }) {
  const [agentId, setAgentId] = useState('')
  const [showArchived, setShowArchived] = useState(false)
  const listing = useRead<InspectorData>(diagnosticURL('subagents', sessionFile) + (showArchived ? '&archived=1' : ''))
  const agents = [...(listing.value?.agents || []), ...(showArchived ? listing.value?.archived || [] : [])]
  return <section className="dsw-surface-card advanced-card">
    <div className="advanced-header"><h3>{tr('检视当前会话的子智能体', 'Inspect subagents for this chat')}</h3><Refresh disabled={!listing.value && !listing.failed} onClick={() => { listing.refresh(); setAgentId('') }} /></div>
    {listing.failed ? <p role="alert">{loadError()}</p> : !listing.value ? <Loading /> : <>
      {!!listing.value.archivedCount && <button type="button" className="dsw-ghost-sm" aria-pressed={showArchived}
        onClick={() => { setAgentId(''); setShowArchived(value => !value) }}>
        {showArchived ? tr('收起归档', 'Hide archived') : tr('显示归档', 'Show archived')} ({listing.value.archivedCount})
      </button>}
      {!listing.value.selected ? <p className="dsw-muted">{tr('请先选择一个已保存的会话。', 'Select a saved chat first.')}</p> : agents.length === 0 ? <p className="dsw-muted">{tr('没有可显示的子智能体快照。', 'No subagent snapshots to display.')}</p> :
        <ul className="advanced-agents">{agents.map(agent => <li key={agent.id}><button type="button" className="dsw-btn-secondary" aria-pressed={agentId === agent.id}
          onClick={() => setAgentId(current => current === agent.id ? '' : agent.id)}>{agent.name || agent.id} <Status value={agent.status} /></button></li>)}</ul>}
      {listing.value.limited && <p className="dsw-muted">{tr('只显示最近的子智能体快照。', 'Only recent subagent snapshots are shown.')}</p>}
    </>}
    {agentId && <AgentDetails key={agentId} sessionFile={sessionFile} agentId={agentId} />}
  </section>
}
function AgentDetails({ sessionFile, agentId }: { sessionFile: string; agentId: string }) {
  const { value, failed, refresh } = useRead<InspectorData>(diagnosticURL('subagents', sessionFile, agentId))
  if (failed) return <Retry onClick={refresh} />
  if (!value?.agent) return <Loading />
  const agent = value.agent
  return <div className="advanced-agent-detail">
    <div className="advanced-header"><strong>{agent.name || agent.id}</strong><Status value={agent.status} /><Refresh onClick={refresh} /></div>
    <div className="dsw-muted">{[agent.role, agent.model].filter(Boolean).join(' · ')} · {tr('深度', 'Depth')}: {agent.depth} · {tr('轮次', 'Turns')}: {agent.turns} / {agent.maxTurns} · {tr('工具调用', 'Tool calls')}: {agent.toolCallsCount} · {units(agent.elapsedMs)}</div>
    {agent.task && <><h4>{tr('任务', 'Task')}</h4><pre>{agent.task}</pre></>}
    {agent.output && <><h4>{tr('结果', 'Output')}</h4><pre>{agent.output}</pre></>}
    {agent.error && <p role="status">{agent.error}</p>}
    {agent.transcript.length > 0 && <details><summary>{tr('最近记录', 'Recent transcript')}</summary>{agent.transcript.map((entry, index) => <div key={index} className="advanced-entry">
      <strong>{entry.toolName || (entry.role === 'user' ? tr('用户', 'User') : entry.role === 'assistant' ? tr('助理', 'Assistant') : entry.role === 'toolResult' ? tr('工具', 'Tool') : entry.role)}</strong>
      {entry.pending && <span className="dsw-tag">{tr('等待中', 'Pending')}</span>}
      <pre>{entry.text}</pre>
    </div>)}</details>}
  </div>
}

export function AdvancedOptions({ tab, sessionFile = '', ...props }: AdvancedOptionsProps) {
  useLanguage()
  return <section className="advanced-stack" aria-label={tr('高级', 'Advanced')}>
    {tab === 'engine' && <Preferences key="engine" {...props} />}
    {tab === 'resources' && <Resources {...props} />}
    {tab === 'performance' && <Performance key={sessionFile} sessionFile={sessionFile} />}
    {tab === 'subagents' && <><AgentInspector key={sessionFile} sessionFile={sessionFile} /><Preferences key="subagents" subagents {...props} /></>}
  </section>
}
