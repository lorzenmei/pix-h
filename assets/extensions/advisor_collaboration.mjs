// Task-local helpers. Nothing here executes a command or grants tool permissions.
import { clean, clip } from './advisor_evidence.mjs';

export function capabilities(pi) {
  let names = [], nested = [];
  try {
    names = pi.getActiveTools?.() ?? [];
    if (names.includes('codemode')) {
      nested = (pi.getAllTools?.() ?? []).filter(t => ['codemode', 'deferred'].includes(t.exposure)
        && !names.includes(t.name)).map(t => t.name);
    }
  } catch { /* Do not assume stock Pi tools on older runtimes. */ }
  const available = list => list.filter(n => typeof n === 'string' && /^[\w.-]{1,96}$/.test(n)
    && !/^(?:subagent|worker|blueprint)(?:_|$)/.test(n));
  const tools = available(names);
  const core = tools.filter(n => !n.startsWith('mcp__'));
  const mcp = tools.filter(n => n.startsWith('mcp__'));
  return { platform: process.platform, shellTool: tools.includes('bash') || nested.includes('bash') ? 'bash' : null,
    direct: core.slice(0, 32), viaCodemode: available(nested).slice(0, 16),
    mcp: mcp.slice(0, 8), partial: core.length > 32 || nested.length > 16 || mcp.length > 8 };
}

// A hint for *requesting* a separate inspection review, never a Bash allowlist.
// In particular find can execute programs. Do not route arbitrary shell here.
export function searchProposal(event) {
  const cmd = event.input?.command;
  return event.toolName === 'bash' && typeof cmd === 'string' && cmd.length <= 650
    && /^(?:rg|grep|ls|find)\s/.test(cmd) && !/[\r\n$`;|&<>\\(){}!]/.test(cmd)
    && !/(?:^|\s)-+(?:exec\w*|ok\w*|delete|fprint\w*|fprintf|fls|pre|hostname-bin|files-from|config)(?:\s|=|$)/i.test(cmd);
}

export const collaborationRules = `Use only the executor's listed capabilities. Never insist on standalone grep/find/ls if absent. Let the executor choose available tools, including targeted reads or a separately reviewed Bash search. An inspectionOnly preflight asks whether to run that exact search, NOT whether its results are known. Never approve a mutating command as inspection. Approval is not permission to edit.
Focus on outcome, constraints and acceptance, not line numbers or commands. Do not confuse an investigation report with completed implementation. When sufficient to start implementing but the milestone is not complete, use correct and state the next change, NOT checkpoint execute. Return optional confirmed: string[] with concise facts directly supported by observed evidence, and gap: string naming one unresolved fact. Do not re-request verified facts absent conflicts or changes. Prior notes are not proof of current file contents. For autonomous file preflight you may include scope: string[] of additional exact, already inspected file paths approved for edits within this milestone only. Do not authorize unrelated files. On recovery change the approach; name the minimum genuinely missing evidence, or explicitly approve if satisfied. Never relax acceptance just to escape a loop.`;

export function createProgress() {
  const memory = new Map();
  let attempts = 0, previous = '', repeated = 0;
  function reset() { attempts = repeated = 0; previous = ''; }
  function record(step, decision, passed) {
    for (const value of decision.confirmed) {
      const text = clip(clean(value), 200);
      memory.set(text, step);
    }
    if (passed) memory.set(clip(clean(decision.text), 200), step);
    while (memory.size > 10) memory.delete(memory.keys().next().value);
  }
  function stall(decision) {
    const key = (decision.gap || decision.text).toLowerCase().replace(/[\s\p{P}]+/gu, '');
    repeated = key === previous ? repeated + 1 : 1;
    previous = key;
    attempts++;
    return repeated >= 2 || attempts >= 3;
  }
  return { record, reset, stall, forget: () => memory.clear(),
    notes: () => [...memory].map(([text, step]) => ({ step, text })) };
}

// Retain only a bounded, redacted middle excerpt from a clipped read. If the
// lead asks for missing evidence, supply the omitted part before another read.
export function rememberExcerpt(cache, fact, content) {
  if (fact.tool !== 'read' || fact.failed || !fact.path || !fact.result.includes('…[truncated]…')) return;
  const body = clean(content);
  if (body.length <= 2400) return;
  const start = Math.max(1008, Math.floor((body.length - 1200) / 2));
  const key = JSON.stringify([fact.path, fact.offset, fact.limit]);
  cache.delete(key);
  cache.set(key, { path: fact.path, offset: fact.offset || 1, startChar: start,
    excerpt: body.slice(start, Math.min(body.length - 1392, start + 1200)) });
  if (cache.size > 6) cache.delete(cache.keys().next().value);
}

export async function recoveryChoice(ctx, step, reason, signal) {
  if (ctx.hasUI === false || !ctx.ui?.select || ctx.signal?.aborted || signal?.aborted) return 'cancelled';
  const options = ['停止任务 / Stop', '重新核验 / Review again', '重新规划 / Replan',
    '仅本轮授权主模型独立接管（不再由顾问核验） / Continue without advisor this turn'];
  try {
    const choice = await ctx.ui.select(`智能指挥 · ${step || '—'} · ${reason} / Guidance stalled`, options,
      { timeout: 120_000, signal: signal || ctx.signal });
    return ['stop', 'retry', 'replan', 'handoff'][options.indexOf(choice)] || 'cancelled';
  } catch { return 'cancelled'; }
}
