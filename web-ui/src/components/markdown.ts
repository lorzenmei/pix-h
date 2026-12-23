import DOMPurify from 'dompurify'
import katex from 'katex'
import { Marked, type TokenizerAndRendererExtension } from 'marked'

const escapeHtml = (text: string) => text.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
const escapeAttr = (text: string) => escapeHtml(text).replaceAll('"', '&quot;')

function mathExtension(display: boolean): TokenizerAndRendererExtension {
  const name = display ? 'pixDisplayMath' : 'pixInlineMath'
  return {
    name,
    level: display ? 'block' : 'inline',
    start: src => {
      const i = src.search(display ? /(?:^|\n) {0,3}(?:\$\$|\\\[)/ : /\$(?![\s$])|\\\(/)
      if (i >= 0) return display && src[i] === '\n' ? i + 1 : i
    },
    tokenizer(src) {
      const match = display
        ? /^ {0,3}\$\$([\s\S]{1,4096}?)\$\$[^\S\n]*(?:\n|$)/.exec(src)
          ?? /^ {0,3}\\\[([\s\S]{1,4096}?)\\\][^\S\n]*(?:\n|$)/.exec(src)
        : /^\$((?!\s)(?:\\[^\n]|[^$\\\n]){1,2048}?)\$(?![\d$])/.exec(src)
          ?? /^\\\(([^\n]{1,2048}?)\\\)/.exec(src)
      if (!match || !match[1].trim() || (!display && src[0] === '$' && /\s$/.test(match[1]))) return
      return { type: name, raw: match[0], text: match[1].trim() }
    },
    renderer(token) {
      try {
        // Native MathML in Chromium: no CDN, remote fonts, or executable LaTeX commands.
        return katex.renderToString(token.text, { output: 'mathml', displayMode: display,
          trust: false, maxExpand: 100, maxSize: 20, strict: 'ignore' })
      } catch {
        return escapeHtml(token.raw)
      }
    },
  }
}

export function diffClass(line: string): string {
  if (/^(?:diff |index |\+\+\+ |--- |@@)/.test(line)) return 'pix-diff-meta'
  if (line.startsWith('+')) return 'pix-diff-add'
  if (line.startsWith('-')) return 'pix-diff-remove'
  return ''
}

const LOCAL_PATH_RE = /^(?:[A-Za-z]:[/\\]|\/(?!\/))/
const IMAGE_EXT_RE = /\.(?:png|jpe?g|gif|webp|bmp|svg)(?:$|[?#])/i
const VIDEO_EXT_RE = /\.(?:mp4|mov|webm|mkv|avi|m4v|3gp)(?:$|[?#])/i
const FILE_EXT_RE = /\.(?:py|pyi|c|h|cc|cpp|cxx|hpp|hh|rs|go|js|mjs|cjs|ts|tsx|jsx|java|kt|cs|swift|rb|php|lua|sh|bash|zsh|ps1|bat|cmd|json|jsonc|jsonl|ya?ml|toml|xml|html?|css|scss|less|md|markdown|txt|log|csv|tsv|ini|cfg|conf|env|cmake|mk|spec|ui|svg|png|jpe?g|gif|webp|bmp|ico|pdf|docx?|xlsx?|pptx?|step|stp|stl|dxf|exe|msi|msix|appx|dll|sys|scr|lnk|com|apk|app|deb|rpm|iso|img|bin|jar|zip|7z|rar|tar|gz|tgz|bz2|xz|mp3|wav|flac|m4a|aac|ogg|mp4|mov|avi|mkv|webm|wmv|flv|psd|ai|ttf|otf|woff2?)(?:(?::\d+(?:[:\-]\d+)?)|(?:#[Ll]\d+(?:-[Ll]?\d+)?))?$/i

function resolveMediaHref(raw: string): string {
  const s = (raw || '').trim()
  if (!s) return s
  if (LOCAL_PATH_RE.test(s) && (IMAGE_EXT_RE.test(s) || VIDEO_EXT_RE.test(s))) {
    return `/api/media?path=${encodeURIComponent(s)}`
  }
  if (/^file:\/\/\//i.test(s)) {
    const clean = decodeURIComponent(s.replace(/^file:\/\/\/+/i, '')).replace(/^\/([A-Za-z]:)/, '$1')
    if (IMAGE_EXT_RE.test(clean) || VIDEO_EXT_RE.test(clean)) {
      return `/api/media?path=${encodeURIComponent(clean)}`
    }
  }
  return s
}

function looksLikeFilePath(raw: string): boolean {
  const s = (raw || '').trim()
  if (!s || s.length < 3 || s.length > 260 || /\s/.test(s) || s.startsWith('-')) return false
  if (/^(?:https?:|mailto:|data:|pix:|codex:|pix-)/i.test(s)) return false
  if (/^[A-Za-z]:[/\\]/.test(s) || /^file:\/\/\//i.test(s)) return true
  if ((s.includes('/') || s.includes('\\')) && FILE_EXT_RE.test(s)) {
    return /^(?:\.{1,2}[/\\]|[A-Za-z0-9_.-]+[/\\]|\/[^/])/.test(s)
  }
  return false
}

export function localFileLinkTarget(raw: string): string {
  const path = raw.trim().replace(/^<(.*)>$/, '$1')
  if (!path || /[\u0000-\u001f]/.test(path)) return ''
  if (/^(?:\/?[A-Za-z]:[\\/]|file:\/\/|pix-file:\/\/\/|sandbox:\/mnt\/data\/|\\\\)/i.test(path)) return path
  if (path.startsWith('//') || path.startsWith('#') || /^www\./i.test(path)) return ''
  const base = path.replace(/(?::\d+(?::\d+|-\d+)?|#L\d+(?:[C:]\d+)?(?:-L?\d+)?)$/i, '')
  if (/[?:#]/.test(base)) return ''
  if (/^(?:\.{1,2}[\\/]|\/[^/]|[^\\/]+[\\/])/.test(base) ||
      /^[^\\/]+\.[A-Za-z0-9]{1,12}$/.test(base)) return path
  return ''
}

const UML_LANG_RE = /^(?:mermaid|mmd|plantuml|puml|uml|dot|graphviz)$/i
const UML_STREAM_PREFIX = '__pix_streaming_uml__'
const MERMAID_HINT_RE = /^(?:%%\{|sequenceDiagram|classDiagram|stateDiagram(?:-v2)?|erDiagram|flowchart\b|graph\s+(?:TD|TB|BT|LR|RL)|gantt|pie|mindmap|gitGraph|timeline|quadrantChart|sankey-beta|xychart-beta|block-beta|packet-beta|kanban|architecture-beta|journey|requirementDiagram|C4Context|C4Container|C4Component|C4Dynamic|C4Deployment)\b/i
const DOT_HINT_RE = /^(?:strict\s+)?(?:di)?graph\b/i

function looksLikeUmlBlock(code: string, lang: string): string {
  const norm = (lang || '').trim().toLowerCase().split(/\s+/)[0] || ''
  if (norm.startsWith(UML_STREAM_PREFIX)) return ''
  if (UML_LANG_RE.test(norm)) return norm
  const body = (code || '').trim()
  if (/^@startuml\b/i.test(body)) return 'plantuml'
  if (MERMAID_HINT_RE.test(body)) return 'mermaid'
  if (DOT_HINT_RE.test(body)) return 'dot'
  return ''
}

function preprocessUmlFences(src: string): string {
  // 1. Wrap bare @startuml ... @enduml outside fenced blocks so marked parses them cleanly.
  const lines = src.split('\n')
  const out: string[] = []
  let openFenceChar = ''
  let openFenceLen = 0
  let openFenceLineIdx = -1
  let inBarePuml = false

  for (let i = 0; i < lines.length; i++) {
    const ln = lines[i]
    const fm = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(ln)
    if (!inBarePuml && fm) {
      const ch = fm[1][0]
      const flen = fm[1].length
      if (!openFenceChar) {
        openFenceChar = ch
        openFenceLen = flen
        openFenceLineIdx = out.length
        out.push(ln)
        continue
      } else if (ch === openFenceChar && flen >= openFenceLen && fm[2].trim() === '') {
        openFenceChar = ''
        openFenceLen = 0
        openFenceLineIdx = -1
        out.push(ln)
        continue
      }
    }
    if (!openFenceChar) {
      if (!inBarePuml && /^ {0,3}@startuml\b/i.test(ln)) {
        const hasEnd = lines.slice(i + 1).some(rest => /^ {0,3}@enduml\b/i.test(rest))
        if (hasEnd) {
          inBarePuml = true
          out.push('```plantuml', ln)
          continue
        }
      }
      if (inBarePuml) {
        out.push(ln)
        if (/^ {0,3}@enduml\b/i.test(ln)) {
          out.push('```')
          inBarePuml = false
        }
        continue
      }
    }
    out.push(ln)
  }

  // If the trailing fence is still unclosed during streaming, keep it as raw code until closed.
  if (openFenceChar && openFenceLineIdx >= 0) {
    const openLine = out[openFenceLineIdx]
    const fm = /^( {0,3}(?:`{3,}|~{3,}))(.*)$/.exec(openLine)
    if (fm) {
      const info = fm[2].trim().split(/\s+/)[0] || ''
      if (UML_LANG_RE.test(info)) {
        out[openFenceLineIdx] = `${fm[1]}${UML_STREAM_PREFIX}${info}`
      }
    }
  }
  return out.join('\n')
}

const markdown = new Marked({ gfm: true, breaks: true, extensions: [mathExtension(true), mathExtension(false)],
  renderer: {
    code({ text, lang }) {
      if ((lang || '').startsWith(UML_STREAM_PREFIX)) {
        const realLang = (lang || '').slice(UML_STREAM_PREFIX.length)
        return `<pre><code class="language-${escapeHtml(realLang)}">${escapeHtml(text)}</code></pre>\n`
      }
      const umlLang = looksLikeUmlBlock(text, lang || '')
      if (umlLang) {
        return `<div class="pix-uml-block" data-uml-lang="${escapeHtml(umlLang)}" data-uml-code="${encodeURIComponent(text)}">`
          + `<div class="pix-uml-pending">${escapeHtml(umlLang.toUpperCase())}</div>`
          + `<pre><code>${escapeHtml(text)}</code></pre>`
          + `</div>\n`
      }
      if (!/^(diff|patch)(\s|$)/i.test(lang || '')) return false
      const lines = text.split('\n').map(line => `<span class="${diffClass(line)}">${escapeHtml(line)}</span>`)
      return `<pre class="pix-diff"><code>${lines.join('\n')}</code></pre>\n`
    },
    image({ href, title, text }) {
      const src = resolveMediaHref(href || '')
      if (VIDEO_EXT_RE.test(href || '')) {
        const label = escapeHtml(text || title || 'Video')
        return `<span class="pix-video-card" role="button" tabindex="0" data-pix-video="${escapeHtml(src)}" data-pix-video-title="${label}">`
          + `<span class="pix-video-play" aria-hidden="true">▶</span>`
          + `<span class="pix-video-label">${label}</span>`
          + `</span>`
      }
      const alt = escapeHtml(text || '')
      const ttl = title ? ` title="${escapeHtml(title)}"` : ''
      return `<img src="${escapeHtml(src)}" alt="${alt}"${ttl} loading="lazy" data-pix-img="${escapeHtml(src)}" />`
    },
    link({ href, title, tokens }) {
      const label = this.parser.parseInline(tokens)
      const raw = (href || '').trim()
      const ttl = title ? ` title="${escapeAttr(title)}"` : ''
      if (/^(?:https?:\/\/|mailto:)/i.test(raw)) {
        return `<a href="${escapeAttr(raw)}"${ttl} target="_blank" rel="noopener noreferrer">${label}</a>`
      }
      // Resolve local links against the owning chat rather than navigating the app.
      const localPath = localFileLinkTarget(raw)
      if (localPath) {
        const clean = escapeAttr(localPath)
        return `<a role="button" tabindex="0" class="pix-filepath-link" data-pix-filepath="${clean}"${ttl || ` title="${clean}"`}>${label}</a>`
      }
      return `<a href="${escapeAttr(raw)}"${ttl}>${label}</a>`
    },
    codespan({ text }) {
      if (looksLikeFilePath(text)) {
        const clean = escapeHtml(text.trim())
        const attr = escapeAttr(text.trim())
        return `<code class="pix-filepath-code" role="button" tabindex="0" data-pix-filepath="${attr}" title="${attr}">${clean}</code>`
      }
      return `<code>${escapeHtml(text)}</code>`
    },
  },
})

export function parseMarkdownRaw(text: string): string {
  return markdown.parse(preprocessUmlFences(text), { async: false })
}

export function renderMarkdown(text: string): string {
  return DOMPurify.sanitize(parseMarkdownRaw(text), {
    USE_PROFILES: { html: true, mathMl: true },
    ADD_ATTR: [
      'data-pix-video', 'data-pix-video-title', 'data-pix-img', 'data-pix-filepath',
      'data-uml-lang', 'data-uml-code', 'tabindex', 'role', 'loading', 'target', 'rel',
    ],
    FORBID_ATTR: ['style'],
  })
}
