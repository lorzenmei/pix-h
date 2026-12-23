// Pix replacement for the dsh-shell-wallpaper panel. No upstream runtime is loaded.
export function apply(ctx: any) {
  const { React, ui, storage } = ctx
  const key = 'dsh_shell_wallpaper_v1'
  const maxImageBytes = 8 * 1024 * 1024
  const imageData = /^data:image\/(?:png|jpeg|webp|gif|bmp|avif);base64,/i
  const defaults = { enabled: true, imageUrl: '', opacity: 1, blur: 0, panelAlpha: .35,
    backdropBlur: 0, fill: 'cover', scrimAlpha: .35 }
  type Settings = typeof defaults
  const clamp = (n: unknown, max: number, fallback: number) =>
    typeof n === 'number' && Number.isFinite(n) ? Math.min(max, Math.max(0, n)) : fallback

  function imageSource(value: unknown): string | null {
    if (typeof value !== 'string') return null
    const src = value.trim()
    if (!src) return ''
    if (imageData.test(src) && src.length <= 4 * Math.ceil(maxImageBytes / 3) + 128) return src
    if (src.length <= 4096) {
      try {
        const u = new URL(src)
        if (['https:', 'http:'].includes(u.protocol) && !u.username && !u.password) return u.href
      } catch { /* Not an absolute URL. */ }
    }
    return null
  }

  const root = document.getElementById('root')!
  const style = document.createElement('style')
  style.textContent = `
    .pix-shell-wallpaper { position:fixed; inset:0; z-index:0; overflow:hidden; pointer-events:none;
      background:linear-gradient(135deg,#0f172a,#1e1b4b,#312e81); }
    .pix-shell-wallpaper > img { position:absolute; inset:0; width:100%; height:100%; }
    .pix-shell-wallpaper > div { position:absolute; inset:0; }
    #root[data-pix-shell-wallpaper] { position:relative; z-index:1; }
    #root[data-pix-shell-wallpaper] .center-pane {
      background-color:color-mix(in srgb,var(--dsw-alias-bg) var(--pix-wallpaper-tint),transparent);
    }
    #root[data-pix-shell-wallpaper] :is(.left-sidebar,.right-sidebar,.desktop-titlebar,.status-strip) {
      background-color:color-mix(in srgb,var(--dsw-alias-sidebar) var(--pix-wallpaper-tint),transparent);
    }
  `
  const layer = document.createElement('div')
  layer.className = 'pix-shell-wallpaper'
  layer.setAttribute('aria-hidden', 'true')
  const photo = document.createElement('img')
  photo.alt = ''
  photo.decoding = 'async'
  photo.referrerPolicy = 'no-referrer'
  const glass = document.createElement('div')
  layer.append(photo, glass)
  let lastSrc = ''
  let cfg: Settings | null = null
  let disposed = false
  const listeners = new Set<() => void>()

  function removeLayer() {
    layer.remove()
    style.remove()
    root.removeAttribute('data-pix-shell-wallpaper')
    root.style.removeProperty('--pix-wallpaper-tint')
  }

  function paint(next: Settings) {
    if (!next.enabled) { removeLayer(); return }
    if (!layer.isConnected) {
      document.head.append(style)
      root.before(layer)
      root.setAttribute('data-pix-shell-wallpaper', '')
    }
    if (next.imageUrl !== lastSrc) {
      lastSrc = next.imageUrl
      if (lastSrc) photo.src = lastSrc
      else photo.removeAttribute('src')
    }
    photo.hidden = !lastSrc
    photo.style.objectFit = next.fill
    photo.style.opacity = String(next.opacity)
    photo.style.filter = next.blur ? `blur(${next.blur}px)` : ''
    glass.style.backgroundColor = `rgba(8,9,14,${next.scrimAlpha})`
    // Blur only the wallpaper overlay, never the UI containers of fixed-position menus.
    glass.style.backdropFilter = next.backdropBlur ? `blur(${next.backdropBlur}px)` : ''
    root.style.setProperty('--pix-wallpaper-tint', `${next.panelAlpha * 100}%`)
  }

  const notify = () => { for (const listener of listeners) listener() }
  const subscribe = (listener: () => void) => { listeners.add(listener); return () => listeners.delete(listener) }
  const getSnapshot = () => cfg
  let writeTimer: ReturnType<typeof setTimeout> | undefined
  let pending: Settings | undefined
  let saving = false
  async function flush() {
    if (saving) return
    saving = true
    try {
      while (pending) {
        const value = pending
        pending = undefined
        try { await storage.set(key, value) }
        catch { if (!disposed) ui.toast('无法保存壁纸设置，请重试。') }
      }
    } finally { saving = false }
  }

  function update(patch: Partial<Settings>) {
    if (!cfg || disposed) return
    cfg = { ...cfg, ...patch }
    pending = cfg
    paint(cfg)
    notify()
    clearTimeout(writeTimer)
    writeTimer = setTimeout(() => void flush(), 250)
  }

  photo.onerror = () => {
    photo.hidden = true
    if (layer.isConnected) ui.toast('壁纸图片无法加载，已显示默认背景。')
  }
  photo.onload = () => { photo.hidden = !lastSrc }
  void storage.get(key).then((saved: Partial<Settings> | null) => {
    if (disposed) return
    cfg = {
      enabled: saved?.enabled !== false,
      imageUrl: imageSource(saved?.imageUrl) || '',
      fill: saved?.fill === 'contain' ? 'contain' : 'cover',
      opacity: clamp(saved?.opacity, 1, defaults.opacity),
      blur: clamp(saved?.blur, 40, defaults.blur),
      backdropBlur: clamp(saved?.backdropBlur, 24, defaults.backdropBlur),
      panelAlpha: clamp(saved?.panelAlpha, 1, defaults.panelAlpha),
      scrimAlpha: clamp(saved?.scrimAlpha, 1, defaults.scrimAlpha),
    }
    paint(cfg)
    notify()
  }).catch(() => {
    if (disposed) return
    cfg = { ...defaults, enabled: false }
    notify()
    ui.toast('无法读取壁纸设置。')
  })

  const presets: [string, Partial<Settings>][] = [
    ['清晰', { opacity: 1, blur: 0, panelAlpha: .55, backdropBlur: 0, scrimAlpha: .35 }],
    ['磨砂', { opacity: 1, blur: 2, panelAlpha: .3, backdropBlur: 12, scrimAlpha: .3 }],
    ['鲜明', { opacity: 1, blur: 0, panelAlpha: .18, backdropBlur: 0, scrimAlpha: .22 }],
    ['氛围', { opacity: .8, blur: 32, panelAlpha: .22, backdropBlur: 6, scrimAlpha: .5 }],
  ]
  const sliders: [string, 'panelAlpha' | 'backdropBlur' | 'blur' | 'scrimAlpha', number, number][] = [
    ['面板底色不透明度', 'panelAlpha', 1, .05], ['毛玻璃模糊', 'backdropBlur', 24, 1],
    ['壁纸模糊', 'blur', 40, 1], ['暗色遮罩', 'scrimAlpha', 1, .05],
  ]
  let sourceChange = 0
  function selectFile(file: File) {
    const ticket = ++sourceChange
    if (file.size > maxImageBytes || !imageData.test(`data:${file.type};base64,`)) {
      ui.toast('请选择不超过 8 MiB 的 PNG、JPEG、WebP、GIF、BMP 或 AVIF 图片。')
      return
    }
    const reader = new FileReader()
    reader.onload = () => {
      if (ticket !== sourceChange || disposed) return
      const imageUrl = imageSource(reader.result)
      if (imageUrl) update({ imageUrl, enabled: true })
    }
    reader.onerror = () => { if (!disposed && ticket === sourceChange) ui.toast('无法读取壁纸图片。') }
    reader.readAsDataURL(file)
  }

  function WallpaperPanel() {
    const settings = React.useSyncExternalStore(subscribe, getSnapshot) as Settings | null
    const [url, setUrl] = React.useState('')
    const src = settings?.imageUrl || ''
    React.useEffect(() => setUrl(src.startsWith('data:') ? '' : src), [src])
    if (!settings) return <p className="dsw-muted">正在读取壁纸设置…</p>
    return <div className="dsw-plugin-stack">
      <div className="dsw-surface-card dsw-plugin-stack">
        <div className="dsw-row-between">
          <strong>全局壁纸</strong>
          <button type="button" className="dsw-btn-secondary" aria-pressed={settings.enabled} onClick={() => {
            sourceChange++
            update({ enabled: !settings.enabled })
          }}>{settings.enabled ? '已开启' : '已关闭'}</button>
        </div>
        <form className="dsw-row-gap" onSubmit={e => {
          e.preventDefault()
          const next = imageSource(url)
          if (next === null || next.startsWith('data:')) { ui.toast('请输入有效的 HTTP 或 HTTPS 图片地址。'); return }
          sourceChange++
          update({ imageUrl: next, enabled: true })
        }}>
          <input className="dsw-input" style={{ minWidth: 0 }} aria-label="壁纸图片地址" placeholder={src.startsWith('data:') ? '已选本地图片' : '图片 URL'}
            value={url} maxLength={4096} onChange={e => setUrl(e.target.value)} />
          <button type="submit" className="dsw-btn-primary" style={{ flexShrink: 0 }}>应用</button>
        </form>
        <div className="dsw-row-gap" style={{ flexWrap: 'wrap' }}>
          <label className="dsw-btn-secondary">本地上传<input type="file" aria-label="本地上传" accept="image/png,image/jpeg,image/webp,image/gif,image/bmp,image/avif"
            style={{ maxWidth: 130 }} onChange={e => {
              const file = e.currentTarget.files?.[0]
              if (file) selectFile(file)
              e.currentTarget.value = ''
            }} /></label>
          <button type="button" className="dsw-ghost-sm" onClick={() => { sourceChange++; setUrl(''); update({ imageUrl: '' }) }}>清除图片</button>
        </div>
      </div>
      <div className="dsw-surface-card dsw-plugin-stack">
        <div className="dsw-row-gap" style={{ flexWrap: 'wrap' }}>
          {presets.map(([name, patch]) => <button type="button" key={name} className="dsw-pill-btn" onClick={() => update({ ...patch, enabled: true })}>{name}</button>)}
          <button type="button" className="dsw-ghost-sm" onClick={() => { sourceChange++; setUrl(''); update(defaults) }}>重置</button>
        </div>
        {sliders.map(([label, field, max, step]) => <label key={field} className="dsw-row-between">
          <span className="dsw-muted">{label} ({max === 1 ? `${Math.round(settings[field] * 100)}%` : `${settings[field]}px`})</span>
          <input aria-label={label} type="range" min={0} max={max} step={step} value={settings[field]} onChange={e => update({ [field]: e.target.valueAsNumber })} />
        </label>)}
        <label className="dsw-row-between">图片铺放方式 <select value={settings.fill} onChange={e => update({ fill: e.target.value })}>
          <option value="cover">填满</option><option value="contain">完整显示</option>
        </select></label>
      </div>
    </div>
  }

  ctx.slots.register({ name: 'sidebar.right.tab', id: 'shell-wallpaper', title: '壁纸', icon: 'Image', order: 90 }, WallpaperPanel)
  return () => {
    disposed = true
    removeLayer()
    photo.removeAttribute('src')
    listeners.clear()
    clearTimeout(writeTimer)
    void flush()
  }
}
