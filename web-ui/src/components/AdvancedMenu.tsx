import {
  Archive, Bot, Brain, Cable, ChartNoAxesCombined, FolderSync, Globe, History, KeyRound,
  ListFilter, MessageSquarePlus, Network, Puzzle, RefreshCw, Settings2, SlidersHorizontal,
  Smartphone, Sparkles, Sun, Terminal,
} from 'lucide-react'
import { useId, useState } from 'react'
import { apiPost } from '../api/client'
import { tr } from '../i18n'
import { AdvancedOptions, type AdvancedOptionsTab, type AdvancedSettings } from './AdvancedOptions'
import { NeuralFlowToggle } from './NeuralFlowToggle'

export type DesktopPanel =
  | 'advanced' | 'desktop-settings' | 'neural-flow' | 'engine' | 'mcp-tools'
  | 'chat-preferences' | 'extensions' | 'skills' | 'phone' | 'feishu' | 'remote-ssh' | 'models'
  | 'pricing' | 'archived' | 'codex-sync' | 'changelog' | 'wizard' | 'update-station'
export const panelLabels: Record<DesktopPanel, string> = {
  advanced: '高级', 'desktop-settings': '设置', 'neural-flow': '工程检查点与 Python 结构',
  engine: '引擎偏好', 'mcp-tools': 'MCP 工具', 'chat-preferences': '对话偏好',
  extensions: '扩展中心 (MCP Store)', skills: '扩展中心 (MCP Store)',
  phone: '手机监控端', feishu: '飞书远程桥', 'remote-ssh': 'SSH 远程开发工作站', models: '勾选启用/禁用模型', pricing: '本地单价设置',
  archived: '已归档对话', 'codex-sync': '从 Codex 同步', changelog: 'Pix 更新日志',
  wizard: '安装 / 配置向导', 'update-station': '检查更新 (局域网)',
}
export function isDesktopPanel(value: string): value is DesktopPanel {
  return Object.prototype.hasOwnProperty.call(panelLabels, value)
}

export function SettingsMenu({ open, showWorkers }: { open: (cmd: string) => void; showWorkers: boolean }) {
  const groups = [
    { title: '引擎与对话', items: [
      ['auth', '登录密钥', KeyRound], ['model-select', '选择模型', Bot],
      ['models', panelLabels.models, ListFilter], ['pricing', panelLabels.pricing, ChartNoAxesCombined],
      ['engine', panelLabels.engine, SlidersHorizontal], ['mcp-tools', panelLabels['mcp-tools'], Cable],
      ['chat-preferences', panelLabels['chat-preferences'], Settings2], ['experts', '委派专家', Bot],
      ['side-chat', '侧边临时对话', MessageSquarePlus], ['archived', panelLabels.archived, Archive],
    ] },
    { title: '扩展与远程', items: [
      ['extensions', panelLabels.extensions, Puzzle], ['market', '插件市场', Cable],
      ['remote-ssh', 'SSH 远程开发', Terminal], ['phone', panelLabels.phone, Smartphone], ['feishu', panelLabels.feishu, Globe],
      ['workers', '任务中心', Bot], ['memory', '长期记忆与行为规则', Brain],
      ['neural-flow', panelLabels['neural-flow'], Network],
      ['codex-sync', '从 Codex 同步', FolderSync],
    ] },
    { title: '外观、更新与向导', items: [
      ['theme', '切换深 / 浅主题', Sun], ['language', '切换语言 / Language', Globe],
      ['wizard', '安装 / 配置向导', Sparkles], ['changelog', 'Pix 更新日志', History],
      ['update-station', '局域网检查更新', RefreshCw], ['reload', '重新载入界面', RefreshCw],
    ] },
  ] as const
  return <div className="dsw-plugin-stack">
    {groups.map(group => <section className="dsw-surface-card" key={group.title}>
      <strong>{tr(group.title)}</strong>
      <div className="desktop-shortcuts">
        {group.items.filter(([cmd]) => cmd !== 'workers' || showWorkers).map(([cmd, label, Icon]) => <button type="button" key={cmd} className="side-action" onClick={() => open(cmd)}>
          <Icon size={14}/>{tr(label)}
        </button>)}
      </div>
    </section>)}
  </div>
}

const advancedTabs = [
  ['engine', '高级选项', 'Advanced options'],
  ['resources', '执行资源与并发', 'Execution resources and concurrency'],
  ['performance', '最近任务性能', 'Recent task performance'],
  ['subagents', '子智能体设置 (Subagents)', 'Subagent settings'],
] as const

export function AdvancedMenu({
  sessionFile,
  constitutionEnabled,
  onConstitutionChanged,
  pluginOfferEnabled = false,
  onPluginOfferChanged,
  minimalUi = false,
  onMinimalUiChanged,
  onToast,
  onSettingsChanged,
}: {
  sessionFile: string
  constitutionEnabled: boolean
  onConstitutionChanged: (enabled: boolean) => void
  pluginOfferEnabled?: boolean
  onPluginOfferChanged?: (enabled: boolean) => void
  minimalUi?: boolean
  onMinimalUiChanged?: (enabled: boolean) => void
  onToast: (text: string) => void
  onSettingsChanged: (settings: AdvancedSettings) => void
}) {
  const [tab, setTab] = useState<AdvancedOptionsTab>('engine')
  const constId = useId()
  const offerId = useId()
  const minimalId = useId()
  const [savingConst, setSavingConst] = useState(false)
  const [savingOffer, setSavingOffer] = useState(false)
  const [savingMinimal, setSavingMinimal] = useState(false)
  return <div className="dsw-plugin-stack">
    <nav className="advanced-tabs" aria-label={tr('高级')}>
      {advancedTabs.map(([id, zh, en]) => <button key={id} type="button" className="dsw-btn-secondary"
        aria-pressed={tab === id} onClick={() => setTab(id)}>{tr(zh, en)}</button>)}
    </nav>
    <AdvancedOptions tab={tab} sessionFile={sessionFile} onToast={onToast} onSettingsChanged={onSettingsChanged}/>
    {tab === 'engine' && (
      <>
        <div className="dsw-surface-card advanced-card">
          <div className="advanced-field">
            <div>
              <label htmlFor={minimalId}>{tr('简约模式（实验性）', 'Minimal mode (experimental)')}</label>
              <div className="dsw-muted">{tr('主界面省略大部分图标和装饰，只保留核心操作与输入框；输入 /、Shift+Enter、拖拽等操作不变。菜单里的「高级」始终可以到达。', 'Hides most icons and chrome on the main screen, keeping core actions and the composer. Slash commands, Shift+Enter and drag-drop still work; Advanced stays reachable from the menu.')}</div>
            </div>
            <input
              id={minimalId}
              type="checkbox"
              disabled={savingMinimal}
              checked={minimalUi}
              onChange={async e => {
                const next = e.target.checked
                setSavingMinimal(true)
                try {
                  const res = await apiPost<{ minimal_ui: boolean }>('/api/settings', { minimal_ui: next })
                  onMinimalUiChanged?.(Boolean(res.minimal_ui))
                  onToast(next ? tr('✓ 已开启简约模式') : tr('已关闭简约模式'))
                } catch {
                  onToast(tr('无法保存高级设置，请重试。'))
                } finally {
                  setSavingMinimal(false)
                }
              }}
            />
          </div>
        </div>
        <div className="dsw-surface-card advanced-card">
          <div className="advanced-field">
            <div>
              <label htmlFor={constId}>{tr('启用 Pix 宪法规则 (Constitution)', 'Enable Pix Constitution rules')}</label>
              <div className="dsw-muted">{tr('开启后向会话与子智能体系统提示词注入 Pix 宪法规则；关闭可减少系统提示词干扰（新会话生效）。', 'Injects Pix Constitution rules into system prompts; turn off for fewer system rules in new chats.')}</div>
            </div>
            <input
              id={constId}
              type="checkbox"
              disabled={savingConst}
              checked={constitutionEnabled}
              onChange={async e => {
                const next = e.target.checked
                setSavingConst(true)
                try {
                  const res = await apiPost<{ constitution_enabled: boolean }>('/api/settings', { constitution_enabled: next })
                  onConstitutionChanged(res.constitution_enabled !== false)
                  onToast(next ? tr('✓ 已启用 Pix 宪法规则 (Constitution)') : tr('已关闭 Pix 宪法规则 (Constitution)'))
                } catch {
                  onToast(tr('无法保存高级设置，请重试。'))
                } finally {
                  setSavingConst(false)
                }
              }}
            />
          </div>
        </div>
        <div className="dsw-surface-card advanced-card">
          <div className="advanced-field">
            <div>
              <label htmlFor={offerId}>{tr('自动检测可打包插件提示', 'Auto-detect Packagable Plugin Offers')}</label>
              <div className="dsw-muted">{tr('开启后在回合完成时检测可打包为 Pix 插件的产出并显示底部快捷提示条（不会自动弹出窗口）', 'Show a non-intrusive inline banner when a completed turn produces a packagable Pix plugin (never auto-pops a modal)')}</div>
            </div>
            <input
              id={offerId}
              type="checkbox"
              disabled={savingOffer}
              checked={pluginOfferEnabled}
              onChange={async e => {
                const next = e.target.checked
                setSavingOffer(true)
                try {
                  const res = await apiPost<{ plugin_offer_enabled: boolean }>('/api/settings', { plugin_offer_enabled: next })
                  onPluginOfferChanged?.(Boolean(res.plugin_offer_enabled))
                  onToast(next ? tr('✓ 已开启可打包插件提示') : tr('已关闭可打包插件提示'))
                } catch {
                  onToast(tr('无法保存高级设置，请重试。'))
                } finally {
                  setSavingOffer(false)
                }
              }}
            />
          </div>
        </div>
        <NeuralFlowToggle/>
      </>
    )}
  </div>
}
