// Bound and sanitize before transmission, independently of the main provider's hooks.
import { redactSensitiveText } from './privacy_filter.mjs';

export const profiles = {
  economy:  { maxCalls: 3,  maxTokens: 15000,  chars: 12000, output: 800 },
  balanced: { maxCalls: 8,  maxTokens: 100000, chars: 32000, output: 1500 },
  strict:   { maxCalls: 15, maxTokens: 300000, chars: 64000, output: 3000 },
};

export function limits(cfg) {
  const defaults = profiles[cfg.strategy] ?? profiles.balanced;
  return { ...defaults, maxCalls: cfg.maxCalls || defaults.maxCalls, maxTokens: cfg.maxTokens || defaults.maxTokens };
}

// Always redact complete strings *before* truncating them. Avoid forwarding binary data.
export function clean(value) {
  const text = String(value ?? '').replace(/data:[^\s,]{0,128};base64,[a-z0-9+/=]+/gi, '[media]');
  return redactSensitiveText(text);
}

export function clip(value, length) {
  if (value.length <= length) return value;
  const left = Math.floor(length * 0.42);
  return value.slice(0, left) + '\n…[truncated]…\n' + value.slice(left - length);
}

export function plain(content) {
  if (typeof content === 'string') return content;
  if (!Array.isArray(content)) return '';
  return content.filter(v => v?.type === 'text' && typeof v.text === 'string').map(v => v.text).join('\n');
}

export function messagesOf(ctx) {
  const sm = ctx.sessionManager;
  return (sm?.buildSessionProjection?.() ?? sm?.buildSessionContext?.())?.messages ?? [];
}

export function proposal(name, args) {
  const fields = { tool: name };
  // Never include arbitrary MCP argument objects, attachments or tool credentials.
  for (const key of ['path', 'command', 'pattern', 'query', 'code', 'content', 'oldText', 'newText']) {
    if (typeof args?.[key] === 'string') fields[key] = clip(clean(args[key]), 700);
  }
  if (name === 'read') {
    for (const key of ['offset', 'limit']) if (Number.isSafeInteger(args?.[key])) fields[key] = args[key];
  }
  if (name === 'edit' && Array.isArray(args?.edits)) {
    fields.edits = args.edits.slice(0, 4).map(e => ({
      before: clip(clean(e?.oldText), 360), after: clip(clean(e?.newText), 360),
    }));
  }
  return fields;
}

export function evidence(event) {
  const exit = event.details?.exitCode ?? event.details?.exit_code ?? event.structuredContent?.exitCode;
  const failed = Boolean(event.isError || (Number.isInteger(exit) && exit !== 0));
  return { ...proposal(event.toolName, event.input), failed,
    ...(Number.isInteger(exit) ? { exit } : {}),
    result: clip(clean(plain(event.content)), 2400) };
}

export function recentEvidence(messages, budget) {
  const rows = [];
  for (let i = messages.length - 1; i >= 0 && budget > 0; i--) {
    const m = messages[i];
    // Runtime stop notices and discarded draft placeholders are not task evidence.
    if (!m || m.pixGuidedNotice || m.pixGuidedInterim) continue;
    let text = '';
    if (m.role === 'toolResult') {
      text = JSON.stringify(evidence(m));
    } else if (['assistant', 'user', 'compactionSummary', 'branchSummary'].includes(m.role)) {
      text = clip(clean(m.summary || plain(m.content)), 3000);
      if (m.role === 'assistant' && Array.isArray(m.content)) {
        for (const b of m.content) if (b?.type === 'toolCall') text += '\n' + JSON.stringify(proposal(b.name, b.arguments));
      }
    } else if (m.role === 'custom' && m.customType === 'pix-advisor') text = clip(clean(plain(m.content)), 1000);
    if (!text) continue;
    const row = `[${m.role}] ${clip(text, Math.max(64, budget))}`;
    rows.unshift(row);
    budget -= row.length;
  }
  return rows.join('\n');
}
