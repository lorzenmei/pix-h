import { memo, useEffect, useMemo, useRef, useState } from 'react'
import { Check, Copy, GitFork } from 'lucide-react'
import { apiPost } from '../api/client'
import { formatElapsed, formatTokens, turnElapsed, turnModelLabel, type ChatTurn } from '../api/turns'
import { tr, useLanguage } from '../i18n'
import { localFileLinkTarget, renderMarkdown } from './markdown'
import { PixDialog } from './PixDialog'

const UML_CACHE = new Map<string, { dataUri: string; svg: string; kind: string } | null>()
let _mermaidPromise: Promise<any> | null = null
let _mermaidSeq = 0

function loadOfflineMermaid(): Promise<any> {
  const win = window as any
  if (win.mermaid) return Promise.resolve(win.mermaid)
  if (_mermaidPromise) return _mermaidPromise
  _mermaidPromise = new Promise((resolve, reject) => {
    const s = document.createElement('script')
    s.src = '/api/uml/mermaid.min.js'
    s.async = true
    s.onload = () => {
      const m = (window as any).mermaid
      if (!m) { reject(new Error('mermaid missing')); return }
      try {
        m.initialize({
          startOnLoad: false,
          securityLevel: 'loose',
          theme: 'base',
          themeVariables: {
            background: '#f8fafc',
            primaryColor: '#ffffff',
            primaryTextColor: '#0f172a',
            primaryBorderColor: '#475569',
            lineColor: '#334155',
            secondaryColor: '#e8f0fe',
            tertiaryColor: '#f1f5f9',
            edgeLabelBackground: '#ffffff',
            fontFamily: 'Segoe UI, Microsoft YaHei UI, PingFang SC, sans-serif',
            fontSize: '14px',
          },
          flowchart: { htmlLabels: true, curve: 'basis', padding: 14, wrappingWidth: 340, useMaxWidth: false },
        })
      } catch { /* ignore */ }
      resolve(m)
    }
    s.onerror = () => { _mermaidPromise = null; reject(new Error('mermaid load failed')) }
    document.head.appendChild(s)
  })
  return _mermaidPromise
}

async function renderMermaidInBrowser(code: string): Promise<{ dataUri: string; svg: string; kind: string } | null> {
  try {
    const m = await loadOfflineMermaid()
    const id = 'pix_mmd_' + (++_mermaidSeq)
    const res = await m.render(id, code)
    const svg = typeof res?.svg === 'string' ? res.svg : ''
    if (!svg.includes('<svg')) return null
    const dataUri = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg)
    return { dataUri, svg, kind: 'mermaid' }
  } catch {
    return null
  }
}

function renderUmlDom(block: HTMLElement, entry: { dataUri: string; svg: string; kind: string }, rawCode: string, lang: string) {
  block.innerHTML = ''
  block.dataset.umlHydrated = '1'
  const card = document.createElement('div')
  card.className = 'pix-uml-card'

  const bar = document.createElement('div')
  bar.className = 'pix-uml-bar'

  const badge = document.createElement('span')
  badge.className = 'pix-uml-badge'
  badge.textContent = `${(lang || entry.kind || 'UML').toUpperCase()} · ${tr('离线架构图', 'Offline Diagram')}`
  bar.appendChild(badge)

  const actions = document.createElement('div')
  actions.className = 'pix-uml-actions'

  let showingSource = false
  const body = document.createElement('div')
  body.className = 'pix-uml-body'

  const img = document.createElement('img')
  img.src = entry.dataUri
  img.alt = `${lang || 'uml'} diagram`
  img.className = 'pix-uml-img'
  img.dataset.pixImg = entry.dataUri
  img.title = tr('点击放大查看', 'Click to zoom')

  const srcPre = document.createElement('pre')
  srcPre.className = 'pix-uml-source'
  srcPre.hidden = true
  const srcCode = document.createElement('code')
  srcCode.textContent = rawCode
  srcPre.appendChild(srcCode)

  body.appendChild(img)
  body.appendChild(srcPre)

  const toggleBtn = document.createElement('button')
  toggleBtn.type = 'button'
  toggleBtn.className = 'pix-uml-btn'
  toggleBtn.textContent = tr('源码', 'Source')
  toggleBtn.onclick = () => {
    showingSource = !showingSource
    img.hidden = showingSource
    srcPre.hidden = !showingSource
    toggleBtn.textContent = showingSource ? tr('图表', 'Diagram') : tr('源码', 'Source')
  }

  const dlBtn = document.createElement('button')
  dlBtn.type = 'button'
  dlBtn.className = 'pix-uml-btn'
  dlBtn.textContent = tr('保存 SVG', 'Save SVG')
  dlBtn.onclick = () => {
    const blob = new Blob([entry.svg], { type: 'image/svg+xml;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `pix-diagram-${entry.kind || 'uml'}.svg`
    a.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  actions.appendChild(toggleBtn)
  if (entry.svg) actions.appendChild(dlBtn)
  bar.appendChild(actions)
  card.appendChild(bar)
  card.appendChild(body)
  block.appendChild(card)
}

export const MarkdownBlock = memo(function MarkdownBlock({
  text,
  className = 'msg-prose',
  project,
  onToast,
}: {
  text: string
  className?: string
  project?: string
  onToast?: (msg: string) => void
}) {
  const html = useMemo(() => renderMarkdown(text), [text])
  const hostRef = useRef<HTMLDivElement | null>(null)
  const [videoModal, setVideoModal] = useState<{ src: string; title: string } | null>(null)
  const [imgModal, setImgModal] = useState<string | null>(null)

  useEffect(() => {
    const root = hostRef.current
    if (!root) return
    let alive = true
    const blocks = Array.from(root.querySelectorAll<HTMLElement>('.pix-uml-block'))
    for (const block of blocks) {
      if (block.dataset.umlHydrated === '1') continue
      const lang = block.dataset.umlLang || ''
      let rawCode = ''
      try {
        rawCode = decodeURIComponent(block.dataset.umlCode || '')
      } catch {
        continue
      }
      if (!rawCode.trim()) continue
      const key = `${lang}::${rawCode}`
      const cached = UML_CACHE.get(key)
      if (cached !== undefined) {
        if (cached) renderUmlDom(block, cached, rawCode, lang)
        continue
      }
      const isMmd = /^(?:mermaid|mmd)$/i.test(lang.trim())
      void (async () => {
        let entry: { dataUri: string; svg: string; kind: string } | null = null
        if (isMmd) entry = await renderMermaidInBrowser(rawCode)
        if (!entry) {
          const res = await apiPost<{ ok: boolean; data_uri?: string; svg?: string; kind?: string }>('/api/uml/render', {
            code: rawCode,
            lang,
          }).catch(() => null)
          if (res?.ok && res.data_uri) {
            entry = { dataUri: res.data_uri, svg: res.svg || '', kind: res.kind || lang }
          }
        }
        if (UML_CACHE.size > 160) UML_CACHE.clear()
        UML_CACHE.set(key, entry)
        if (entry && alive && block.isConnected) renderUmlDom(block, entry, rawCode, lang)
      })()
    }
    return () => { alive = false }
  }, [html])

  function openLocalPath(rawPath: string, revealOnly: boolean) {
    const target = (rawPath || '').trim()
    if (!target) return
    const activeProj = (project ?? document.body.dataset.pixProject ?? '').trim()
    void apiPost<{ ok: boolean; kind?: string; path?: string; revealed?: boolean; fallback?: boolean }>(
      '/api/reveal-path', { path: target, project: activeProj, reveal_only: revealOnly })
      .then(res => {
        if (!res?.ok) throw new Error('local path unavailable')
        const name = res.path || target
        if (res.fallback) onToast?.(`${tr('文件已移动，已打开所在目录')}: ${name}`)
        else if (res.kind === 'folder') onToast?.(`${tr('已打开目录')}: ${name}`)
        else if (res.revealed || res.kind === 'executable') onToast?.(`${tr('已在资源管理器中定位')}: ${name}`)
        else onToast?.(`${tr('已打开')}: ${name}`)
      })
      .catch(async () => {
        const copied = await navigator.clipboard?.writeText(target).then(() => true, () => false)
        onToast?.(`${tr('无法打开', 'Could not open')} ${target}${copied ? `（${tr('路径已复制', 'Path copied')}）` : ''}`)
      })
  }

  function handleActivate(target: EventTarget | null, event?: { preventDefault(): void; stopPropagation?: () => void; shiftKey?: boolean }) {
    const el = target instanceof Element ? target : (target instanceof Node ? target.parentElement : null)
    if (!el) return
    const linkEl = el.closest<HTMLAnchorElement>('a[href],a[data-pix-filepath]')
    if (linkEl) {
      const raw = (linkEl.getAttribute('href') || '').trim()
      // Local file/folder link (absolute, file://, UNC; the markdown renderer also tags relative ones).
      const localTarget = (linkEl.dataset.pixFilepath || '').trim()
        || localFileLinkTarget(raw)
      if (localTarget) {
        event?.preventDefault()
        event?.stopPropagation?.()
        openLocalPath(localTarget, event?.shiftKey === true)
        return
      }
      const href = /^www\./i.test(raw) ? `https://${raw}` : raw
      if (/^(?:https?:\/\/|mailto:)/i.test(href)) {
        event?.preventDefault()
        event?.stopPropagation?.()
        const openExt = (window as any).pixDesktop?.openExternal
        if (typeof openExt === 'function') {
          void Promise.resolve(openExt(href)).then(ok => {
            if (!ok) void apiPost('/api/open-external', { url: href }).catch(() => {})
          }).catch(() => { void apiPost('/api/open-external', { url: href }).catch(() => {}) })
        } else {
          window.open(href, '_blank', 'noopener,noreferrer')
        }
        return
      }
      // Never let an unknown/relative href replace the Pix shell.
      if (raw && !raw.startsWith('#')) {
        event?.preventDefault()
        event?.stopPropagation?.()
      }
      return
    }
    const videoEl = el.closest<HTMLElement>('[data-pix-video]')
    if (videoEl?.dataset.pixVideo) {
      setVideoModal({ src: videoEl.dataset.pixVideo, title: videoEl.dataset.pixVideoTitle || tr('视频预览', 'Video preview') })
      return
    }
    const imgEl = el.closest<HTMLElement>('[data-pix-img]')
    if (imgEl?.dataset.pixImg) {
      setImgModal(imgEl.dataset.pixImg)
      return
    }
    const fileEl = el.closest<HTMLElement>('[data-pix-filepath]')
    const fp = fileEl?.dataset.pixFilepath
    if (fp) {
      event?.preventDefault()
      event?.stopPropagation?.()
      openLocalPath(fp, event?.shiftKey === true)
    }
  }

  return <>
    <div
      ref={hostRef}
      className={className}
      dangerouslySetInnerHTML={{ __html: html }}
      onClick={e => handleActivate(e.target, e)}
      onKeyDown={e => {
        if (e.key === 'Enter' || e.key === ' ') {
          const el = e.target instanceof Element ? e.target.closest('a[href],[data-pix-video],[data-pix-filepath]') : null
          if (el) {
            e.preventDefault()
            handleActivate(el, e)
          }
        }
      }}
    />
    {videoModal && (
      <PixDialog title={videoModal.title} onClose={() => setVideoModal(null)}>
        <div className="pix-video-lightbox">
          <video src={videoModal.src} controls autoPlay style={{ maxWidth: '100%', maxHeight: '72vh', borderRadius: 8 }} />
        </div>
      </PixDialog>
    )}
    {imgModal && (
      <PixDialog title={tr('查看原图', 'Full image preview')} onClose={() => setImgModal(null)}>
        <div className="pix-img-lightbox"><img src={imgModal} alt={tr('图片附件', 'Image attachment')} /></div>
      </PixDialog>
    )}
  </>
})

export function ReplyBody({ text, busy, endedAt, summaryTurn, totalTokens, project, onFork, onToast }: {
  text: string; busy: boolean; endedAt?: number; summaryTurn?: ChatTurn; totalTokens?: number; project?: string
  onFork?: () => void; onToast?: (msg: string) => void
}) {
  const [copy, setCopy] = useState<'idle' | 'done' | 'failed'>('idle')
  const lang = useLanguage()
  useEffect(() => {
    if (copy === 'idle') return
    const timer = window.setTimeout(() => setCopy('idle'), 1500)
    return () => window.clearTimeout(timer)
  }, [copy])
  const label = tr('复制整段回答 (保留 Markdown 与表格)')
  const end = endedAt === undefined ? undefined : new Date(endedAt)
  const modelLabel = summaryTurn ? turnModelLabel(summaryTurn) : ''
  const elapsed = summaryTurn ? formatElapsed(turnElapsed(summaryTurn)) : ''
  const forkLabel = tr('从此回复分叉', 'Fork from this reply')
  return <>
    <MarkdownBlock text={text} project={project} onToast={onToast} />
    {!busy && <footer className="reply-footer">
      <button type="button" className="dsw-icon-btn reply-copy" title={label} aria-label={label}
        onClick={async () => {
          try { await navigator.clipboard.writeText(text); setCopy('done') }
          catch { setCopy('failed') }
        }}>{copy === 'done' ? <Check size={14}/> : <Copy size={14}/>}</button>
      {copy !== 'idle' && <span role="status">{copy === 'done' ? tr('已复制') : tr('复制失败')}</span>}
      {onFork && <button type="button" className="dsw-icon-btn reply-fork" title={forkLabel} aria-label={forkLabel} onClick={onFork}><GitFork size={14}/></button>}
      {end && <time dateTime={end.toISOString()}>{end.toLocaleString(lang === 'en' ? 'en' : 'zh-CN', {
        month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
      })}</time>}
      {elapsed && <span>{elapsed}</span>}
      {modelLabel && <span className="work-model"><span className="work-model-name">{modelLabel}</span>
        {summaryTurn?.thinkingLevel && <span className="work-model-tier">{summaryTurn.thinkingLevel}</span>}</span>}
      {totalTokens !== undefined && totalTokens > 0 && (
        <span className="reply-tokens" title={`${tr('总消耗', 'Total')}: ${Math.round(totalTokens).toLocaleString()} tok`}>
          {end ? '· ' : ''}⇅ {formatTokens(totalTokens)}
        </span>
      )}
    </footer>}
  </>
}
