export interface SshGpuInfo {
  name: string
  mem_used_mb: string
  mem_total_mb: string
  util_pct: string
  temp_c: string
}

export interface SshDiskInfo {
  mount: string
  size: string
  used: string
  avail: string
  use_pct: string
}

export interface SshCommitInfo {
  hash: string
  when: string
  author: string
  subject: string
}

export interface SshProcInfo {
  pid: string
  cpu: string
  mem: string
  comm: string
  cmd: string
}

export interface SshPortInfo {
  addr: string
  proc: string
}

export interface SshSnapshot {
  inspected_at: number
  os: {
    pretty: string
    id: string
    version: string
    hostname: string
    kernel: string
    arch: string
    user: string
    uptime: string
    cpus: number
    load: string
  }
  memory: {
    total_mb?: number
    used_mb?: number
    avail_mb?: number
    percent?: number
  }
  disks: SshDiskInfo[]
  gpus: SshGpuInfo[]
  tools: Record<string, string>
  workspace: {
    exists: boolean
    path: string
    is_git: boolean
    branch: string
    head: string
    dirty_count: number
    recent_commits: SshCommitInfo[]
  }
  processes: SshProcInfo[]
  ports: SshPortInfo[]
  tmux: string[]
}

export interface SshHost {
  id: string
  name: string
  host: string
  port: number
  user: string
  auth_mode: 'auto' | 'key' | 'password'
  identity_file: string
  has_password: boolean
  default_cwd: string
  local_project: string
  tags: string[]
  strict_host_key: string
  connect_timeout: number
  notes: string
  is_default: boolean
  last_connected_at: number | null
  last_status: string
  last_error: string
  last_snapshot: SshSnapshot | null
  ssh_command: string
}

export interface SshHostsResponse {
  ok: boolean
  enabled: boolean
  binaries: { ssh: string; scp: string }
  hosts: SshHost[]
  ssh_config_count: number
}

export interface SshFileEntry {
  name: string
  path: string
  is_dir: boolean
  is_link: boolean
  size: number
  mtime: number
}

export interface SshHistoryItem {
  id: string
  ts: number
  host_id: string
  host_label: string
  command: string
  cwd: string
  exit_code: number
  duration_ms: number
  source: 'ui' | 'ai'
  output_preview: string
}

export function buildAiDevPrompt(host: SshHost, activeProject: string): string {
  const localDir = host.local_project || (activeProject && activeProject !== '__projectless__' ? activeProject : '')
  const lines = [
    `请使用 pix-ssh MCP 工具连接远程 Ubuntu 主机 ${host.name} (${host.ssh_command}，host_id=${host.id})。`,
    `- 远程工作目录：${host.default_cwd || '~'}`,
  ]
  if (localDir) lines.push(`- 关联本地工程：${localDir}`)
  lines.push(
    '- 请先调用 ssh_inspect_dev_env 了解远程主机资源、工具链、Git 状态与运行进程，然后等待或继续执行我的开发任务：',
    '(请在此补充你的具体 Ubuntu 开发 / 编译 / 调试需求)',
  )
  return lines.join('\n')
}

export function buildAiInspectPrompt(host: SshHost, snap: SshSnapshot | null): string {
  const summary = snap
    ? `OS: ${snap.os.pretty} (${snap.os.kernel}), CPU: ${snap.os.cpus}核 Load ${snap.os.load}, 内存: ${snap.memory.used_mb ?? '?'}/${snap.memory.total_mb ?? '?'} MB, 工作区: ${snap.workspace.path} (${snap.workspace.is_git ? `branch=${snap.workspace.branch}, dirty=${snap.workspace.dirty_count}` : '非 Git'})`
    : '尚未采集快照'
  return [
    `请通过 pix-ssh MCP 分析远程 Ubuntu 主机 ${host.name} (${host.ssh_command}) 当前的开发状态：`,
    `最新采集概况：${summary}`,
    `请结合 ssh_inspect_dev_env、ssh_command_history 与远程目录 ${host.default_cwd || '~'} 的最近改动，总结当前开发进度、潜在问题和下一步建议。`,
  ].join('\n')
}

export function buildAiTerminalPrompt(host: SshHost, cwd: string, lastCmd: string, snippet: string): string {
  return [
    `我在远程 Ubuntu 主机 ${host.name} (${host.ssh_command}) 的目录 ${cwd} 执行了命令：`,
    '```bash',
    lastCmd,
    '```',
    '输出如下：',
    '```',
    snippet.slice(0, 3500),
    '```',
    '请使用 pix-ssh 工具帮我诊断上述输出，并直接在远程主机上排查或修复问题。',
  ].join('\n')
}
