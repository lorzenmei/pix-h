import { tr } from '../i18n'

function resolveDeepSeekIconUrl(): string {
  try {
    return new URL('../../../assets/deepseek-dsh.png', import.meta.url).href
  } catch {
    return '/assets/deepseek-dsh.png'
  }
}

const DEEPSEEK_ICON_URL = resolveDeepSeekIconUrl()

/** DeepSeek native blue whale emblem (PNG) acknowledging DeepSeek Harness & community plugins. */
export function DeepSeekIcon({ size = 16, className = 'dsh-deepseek-icon' }: { size?: number; className?: string }) {
  return (
    <img
      src={DEEPSEEK_ICON_URL}
      width={size}
      height={size}
      alt=""
      aria-hidden="true"
      className={className}
    />
  )
}

export function DeepSeekBadge({ compact = false }: { compact?: boolean }) {
  const tip = tr(
    '隶属于 DeepSeek Harness (DSH) 开源插件生态，致谢 DeepSeek 与开源社区贡献者',
    'Belongs to the DeepSeek Harness (DSH) open-source plugin ecosystem — credit to DeepSeek & community contributors'
  )
  return (
    <span className="dsw-tag dsh-origin-badge" title={tip}>
      <DeepSeekIcon size={13} />
      <span>{compact ? 'DeepSeek DSH' : tr('DeepSeek · DSH 生态', 'DeepSeek · DSH ecosystem')}</span>
    </span>
  )
}
