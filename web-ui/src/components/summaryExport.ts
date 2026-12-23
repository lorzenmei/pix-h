import DOMPurify from 'dompurify'
import { marked } from 'marked'
import type { conversationTimeline } from '../api/turns'

export type SummaryFormat = 'md' | 'html'
export interface SummaryExportFile {
  format: SummaryFormat
  content: string
}

export function exportableSummaryTurns(timeline: ReturnType<typeof conversationTimeline>, activeTurn?: string) {
  return timeline.flatMap(turn => turn.kind === 'turn' && turn.reply && turn.id !== activeTurn && turn.error === undefined
    ? [{ id: turn.id, prompt: turn.user?.text || '', at: turn.user?.at ?? turn.startedAt, reply: turn.reply }]
    : []).reverse()
}

export function formatSummary(reply: string, format: SummaryFormat, language: 'zh' | 'en'): SummaryExportFile {
  if (format === 'md') return { format, content: reply.endsWith('\n') ? reply : `${reply}\n` }
  const body = DOMPurify.sanitize(marked.parse(reply, { async: false }), {
    USE_PROFILES: { html: true },
    FORBID_TAGS: ['style', 'form', 'meta', 'link'],
    FORBID_ATTR: ['style', 'target'],
  })
  return { format, content: `<!doctype html>
<html lang="${language === 'en' ? 'en' : 'zh-CN'}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">
<title>${language === 'en' ? 'Pix-H Summary' : 'Pix-H 对话总结'}</title>
<style>
:root { color-scheme: light dark; }
body { max-width: 52rem; margin: 2rem auto; padding: 0 1rem; font: 16px/1.65 system-ui,sans-serif; overflow-wrap: anywhere; }
img { max-width: 100%; } pre { overflow: auto; padding: 1rem; background: #8882; border-radius: 6px; }
code { font-family: ui-monospace,monospace; } blockquote { border-left: 3px solid #8887; margin-left: 0; padding-left: 1rem; }
table { border-collapse: collapse; } td,th { padding: .3rem .6rem; border: 1px solid #8887; }
</style>
</head>
<body><main>
${body}
</main></body>
</html>
` }
}
