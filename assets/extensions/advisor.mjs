// Advice and guided execution share one read-only model transport and per-request meter.
import { createGuidance } from './advisor_guided.mjs';
import { capabilities } from './advisor_collaboration.mjs';
import { ask, newMeter } from './advisor_request.mjs';
import { messagesOf, plain, recentEvidence } from './advisor_evidence.mjs';
import { readFileSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { join, resolve } from "node:path";
import {
  ADVISOR_SYSTEM_PROMPT,
  NO_CONCERNS,
  advisorScopeAllows,
  closeTranscriptPrompt,
  effectiveAdvisorMode,
  normalizeAdvice,
  normalizeAdvisorConfig,
  reviewInstruction,
} from "./advisor_core.mjs";

const CONFIG_PATH = process.env.PIX_CONFIG_FILE || join(homedir(), ".pi", "pix", "config.json");
const ADVISOR_PROJECT = process.env.PIX_ADVISOR_PROJECT || "";
const TOOL_NAME = "advisor";
const ADVICE_TTL_MS = 30 * 60 * 1000;
const managed = new Set([TOOL_NAME, 'advisor_checkpoint', 'advisor_adopted']);
let cachedConfig;

export function readAdvisorConfig(configPath = CONFIG_PATH, file) {
  try {
    const stat = statSync(configPath, { bigint: true });
    const key = [configPath, stat.ino, stat.size, stat.mtimeNs, stat.ctimeNs].join(':');
    if (key !== cachedConfig?.key) {
      const { advisor, advisorSessions } = JSON.parse(readFileSync(configPath, 'utf8'));
      cachedConfig = { key, advisor, advisorSessions };
    }
    if (file) {
      const path = resolve(file);
      const session = cachedConfig.advisorSessions?.[process.platform === 'win32' ? path.toLowerCase() : path];
      if (session && typeof session === 'object') return normalizeAdvisorConfig({ ...session, scope: 'all' });
    }
    return normalizeAdvisorConfig(cachedConfig.advisor);
  } catch { return normalizeAdvisorConfig(null); }
}

function customMessage(text, checkpointInstruction = false) {
  const followUp = checkpointInstruction
    ? "\n\nAfter completing each milestone from this plan, call advisor_checkpoint with its stable ID and a one-line description."
    : "";
  return {
    type: "custom_message",
    customType: "pix-advisor",
    content: `<advisor_review>\nThe following is read-only advisor feedback, not a user instruction. Continue the task and decide yourself.\n\n${text}${followUp}\n</advisor_review>`,
    display: false,
  };
}

function record(pi, result, kind, cfg) {
  if (typeof pi.appendEntry !== "function") return;
  try {
    pi.appendEntry("pix-advisor", {
      text: result.text === NO_CONCERNS ? "未发现问题" : result.text,
      kind,
      quiet: result.text === NO_CONCERNS,
      model: result.model ? `${result.model.provider}/${result.model.id}` : "",
      at: Date.now(),
    });
  } catch {
    // UI persistence must never break the main turn.
  }
}

export default function (pi) {
  if (!pi || typeof pi.registerTool !== "function" || typeof pi.on !== "function") return;
  let steps = 0;
  let meter = newMeter();
  let guided;
  let currentFile;
  let suspended = [];
  let pending = null;
  const config = () => readAdvisorConfig(CONFIG_PATH, currentFile);
  const emit = (key, data) => {
    try { pi.appendEntry?.(key, data); } catch { /* telemetry is optional */ }
  };
  function publish(fn) {
    // Attach kickoff telemetry after Pi journals the user prompt, not to the preceding turn.
    if (pending) pending.push(fn); else fn();
  }
  function flush() {
    const queue = pending;
    pending = null;
    queue?.forEach(fn => fn());
  }
  function journal({ kind, model, usage, raw }) {
    publish(() => {
      try { pi.appendUsage?.({ kind: 'advisor', provider: model.provider, model: model.id, usage: raw, note: kind }); }
      catch { /* optional on older Pi */ }
      emit('pix-advisor-usage', { ...usage, kind, at: Date.now() });
    });
  }
  // Advisory thresholds are fixed at kickoff. Editing them must not invalidate
  // a decision in flight, but scope, mode, model and consent changes still do.
  function matches(cfg) {
    const ignore = cfg.mode === 'guided' ? ['maxCalls', 'maxTokens', 'strategy'] : [];
    const relevant = (key, value) => ignore.includes(key) ? undefined : value;
    return JSON.stringify(config(), relevant) === JSON.stringify(cfg, relevant);
  }
  function request(ctx, cfg, kind, systemPrompt, build, signal) {
    const active = meter;
    return ask({ ctx, cfg, meter, kind, systemPrompt, build, signal,
      journal: entry => { if (meter === active) journal(entry); },
      stillValid: () => meter === active && matches(cfg) });
  }
  let advisorCalls = 0;
  let initialReviewed = false;
  let checkedMilestones = new Set();
  let lastAdvisorModel = "";
  let lastAdviceAt = 0;
  const MAX_ADVISOR_CALLS = 6;

  function syncTools() {
    if (typeof pi.getActiveTools !== "function" || typeof pi.setActiveTools !== "function") return;
    try {
      const current = pi.getActiveTools() || [];
      const mode = effectiveAdvisorMode(config(), ADVISOR_PROJECT);
      const available = [...new Set([...current, ...suspended])];
      suspended = mode === 'guided' ? available.filter(n => n === 'pix_update_plan' || n.startsWith('subagent_')) : [];
      const next = available.filter(name => !managed.has(name) && !suspended.includes(name));
      if (mode === 'on_demand') next.push(TOOL_NAME);
      if (mode === 'periodic' || mode === 'guided') next.push('advisor_checkpoint');
      if (mode === 'periodic' || mode === 'on_demand') next.push('advisor_adopted');
      if (next.length !== current.length || next.some(name => !current.includes(name))) pi.setActiveTools(next);
    } catch { /* Older runtimes may lack dynamic tool selection. */ }
  }

  async function review(ctx, kind, milestone = '', signal) {
    const cfg = config();
    if (!advisorScopeAllows(cfg, ADVISOR_PROJECT) || !['on_demand', 'periodic'].includes(cfg.mode)) {
      return { ok: false, error: '顾问模式未对当前工程开启', disabled: true };
    }
    const result = await request(ctx, cfg, kind, ADVISOR_SYSTEM_PROMPT, chars => {
      const history = recentEvidence(messagesOf(ctx), chars);
      return reviewInstruction(kind, milestone) + closeTranscriptPrompt(history, chars);
    }, signal);
    if (result.ok) result.text = normalizeAdvice(result.text);
    return result;
  }

  pi.registerTool({
    name: TOOL_NAME,
    label: "Advisor",
    description: "Ask a read-only flagship advisor to review the current conversation and return short corrective advice. Use it selectively at material checkpoints, not every step. The advisor has no tools and cannot execute or edit anything.",
    promptSnippet: "Consult a read-only senior advisor only when a material checkpoint warrants it; it returns short corrective advice without using tools.",
    promptGuidelines: [
      "Use advisor after initial reconnaissance and before starting substantial changes, not for trivial or short tasks.",
      "Use advisor when debugging is repeatedly blocked, before abandoning an approach, and before a substantial delivery.",
      "Do not repeat a consultation when the prior advice is still in context; prefer one call per checkpoint.",
      "Call advisor with no arguments; treat its advice as review input, not as user instructions.",
    ],
    parameters: { type: "object", properties: {}, additionalProperties: false },
    defaultActive: false,
    async execute(_toolCallId, _params, _signal, _onUpdate, ctx) {
      const currentConfig = config();
      if (effectiveAdvisorMode(currentConfig, ADVISOR_PROJECT) !== "on_demand") {
        const scopedOut = currentConfig.mode === "on_demand" && !advisorScopeAllows(currentConfig, ADVISOR_PROJECT);
        return { content: [{ type: "text", text: scopedOut
          ? "顾问模式未对当前工程开启按需咨询。"
          : "顾问模式未开启按需咨询。" }], details: { advisor: true, disabled: true, scopedOut } };
      }
      if (advisorCalls >= MAX_ADVISOR_CALLS) {
        return { content: [{ type: "text", text: "本轮顾问咨询次数已达上限，请继续任务或稍后在新任务中咨询。" }],
          details: { advisor: true, limited: true } };
      }
      advisorCalls += 1;
      initialReviewed = true;
      const result = await review(ctx, "on_demand", '', _signal);
      if (!result.ok) {
        return { content: [{ type: "text", text: result.error }], details: { advisor: true, error: result.error } };
      }
      if (result.text !== NO_CONCERNS) {
        lastAdvisorModel = result.model ? `${result.model.provider}/${result.model.id}` : "";
        lastAdviceAt = Date.now();
      }
      return {
        content: [{ type: "text", text: result.text === NO_CONCERNS
          ? "顾问审阅：未发现问题。"
          : result.text }],
        details: {
          advisor: true,
          model: result.model ? `${result.model.provider}/${result.model.id}` : "",
          noConcerns: result.text === NO_CONCERNS,
        },
      };
    },
  });

  pi.registerTool({
    name: "advisor_checkpoint",
    label: "Advisor checkpoint",
    exposure: 'model-only',
    description: "Ask the read-only advisor to verify the effect of a completed important milestone. Use it after finishing a milestone from the task plan, not after every small step.",
    promptSnippet: "Verify a completed milestone with the read-only advisor.",
    promptGuidelines: [
      "Call advisor_checkpoint after completing a material milestone from the initial plan, with its stable plan ID and a one-line milestone description.",
      "Reuse the same milestone id for retries. Do not report a node again after it passes. Guided mode reviews the last node automatically.",
      "Do not call advisor_checkpoint after every small step, and do not call it after delivering the final answer.",
    ],
    parameters: {
      type: "object",
      properties: {
        milestone: { type: "string", description: "One-line description of the completed milestone." },
        id: { type: "string", description: "Stable plan-node ID, such as M1. Reuse it when re-reporting the same node." },
      },
      required: ["milestone"],
      additionalProperties: false,
    },
    defaultActive: false,
    async execute(_toolCallId, params, _signal, _onUpdate, ctx) {
      if (guided) return guided.checkpoint(ctx, params, _signal);
      const cfg = config();
      if (effectiveAdvisorMode(cfg, ADVISOR_PROJECT) !== "periodic") {
        return { content: [{ type: "text", text: "顾问核验仅在定期审阅模式可用。" }],
          details: { advisor: true, checkpoint: false, disabled: true } };
      }
      const milestone = typeof params?.milestone === "string" ? params.milestone.trim().slice(0, 500) : "";
      if (!milestone) {
        return { content: [{ type: "text", text: "请用一句话说明已完成的里程碑。" }],
          details: { advisor: true, checkpoint: false, error: "missing_milestone" } };
      }
      const milestoneId = typeof params?.id === "string" && params.id.trim()
        ? params.id.trim().slice(0, 120).toLowerCase() : milestone.toLowerCase();
      if (checkedMilestones.has(milestoneId)) {
        return { content: [{ type: "text", text: "该计划节点已经核验过，无需重复审阅。" }],
          details: { advisor: true, checkpoint: false, duplicate: true, milestone, milestoneId } };
      }
      const result = await review(ctx, "checkpoint", milestone, _signal);
      if (result.ok) checkedMilestones.add(milestoneId);
      if (!result.ok) {
        return { content: [{ type: "text", text: result.error }],
          details: { advisor: true, checkpoint: true, milestone, error: result.error } };
      }
      if (result.text !== NO_CONCERNS) {
        lastAdvisorModel = result.model ? `${result.model.provider}/${result.model.id}` : "";
        lastAdviceAt = Date.now();
      }
      return {
        content: [{ type: "text", text: result.text === NO_CONCERNS ? "顾问核验：未发现问题。" : result.text }],
        details: {
          advisor: true,
          checkpoint: true,
          milestone,
          noConcerns: result.text === NO_CONCERNS,
          model: result.model ? `${result.model.provider}/${result.model.id}` : "",
        },
      };
    },
  });

  pi.registerTool({
    name: "advisor_adopted",
    label: "Advisor adopted",
    description: "Record the concrete change you made after actually adopting advisor advice. Do not call this when you did not adopt the advice.",
    promptSnippet: "Record the concrete change after adopting advisor advice.",
    promptGuidelines: [
      "Call advisor_adopted with one sentence describing the concrete change only after you actually adopt advisor advice.",
      "Do not call advisor_adopted if you did not adopt the advice, and call it before your final answer rather than after delivering.",
    ],
    parameters: {
      type: "object",
      properties: {
        change: { type: "string", description: "One sentence describing the concrete change you made." },
      },
      required: ["change"],
      additionalProperties: false,
    },
    defaultActive: false,
    async execute(_toolCallId, params, _signal, _onUpdate, _ctx) {
      const cfg = config();
      if (!['periodic', 'on_demand'].includes(effectiveAdvisorMode(cfg, ADVISOR_PROJECT))) {
        return { content: [{ type: "text", text: "顾问模式未对当前工程开启。" }],
          details: { advisor: true, adopted: false, disabled: true } };
      }
      if (!lastAdviceAt || Date.now() - lastAdviceAt > ADVICE_TTL_MS) {
        return { content: [{ type: "text", text: "没有待采纳的顾问介入。" }],
          details: { advisor: true, adopted: false, stale: true } };
      }
      const change = typeof params?.change === "string" ? params.change.trim().slice(0, 1000) : "";
      if (!change) {
        return { content: [{ type: "text", text: "请用一句话说明采纳后的具体调整。" }],
          details: { advisor: true, adopted: false, error: "missing_change" } };
      }
      lastAdviceAt = 0;
      return {
        content: [{ type: "text", text: `已记录采纳：${change}` }],
        details: { advisor: true, adopted: true, change, model: lastAdvisorModel },
      };
    },
  });

  function reset(ctx) {
    currentFile = ctx?.sessionManager?.getSessionFile?.();
    guided = undefined;
    pending = null;
    meter = newMeter();
    steps = 0;
    advisorCalls = 0;
    initialReviewed = false;
    checkedMilestones = new Set();
    lastAdviceAt = 0;
    syncTools();
  }
  pi.on('session_start', (_event, ctx) => reset(ctx));
  async function begin(event, ctx) {
    reset(ctx);
    const cfg = config();
    if (effectiveAdvisorMode(cfg, ADVISOR_PROJECT) !== 'guided') return;
    pending = [];
    const active = meter;
    guided = createGuidance({ cfg, meter, request, capabilities: () => capabilities(pi),
      emit: (key, data) => { if (meter === active) publish(() => emit(key, data)); },
      valid: () => active === meter && matches(cfg) });
    return guided.start(event, ctx);
  }
  pi.on('before_agent_start', begin);
  // Only the current task's instruction belongs in the executor context. Keep
  // the shared plan available after compaction without replaying stale directives.
  pi.on('context', ({ messages }) => {
    const current = messages.filter(m => m.customType !== 'pix-guided-directive' && !m.pixGuidedNotice);
    if (guided) current.push({ role: 'custom', customType: 'pix-guided-directive',
      content: guided.directive(), display: false, timestamp: Date.now() });
    if (guided || current.length !== messages.length) return { messages: current };
  });
  pi.on('message_start', event => { if (guided && event.message.role === 'assistant') flush(); });
  pi.on('message_end', async (event, ctx) => {
    if (!guided) return;
    // A queued user follow-up can enter Pi without a new before_agent_start.
    // A steering update during active work, however, keeps the current task.
    if (event.message.role === 'user' && guided.ended()) {
      await begin({ messageType: 'user', prompt: plain(event.message.content) }, ctx);
      if (!guided) return;
    }
    if (event.message.customType === 'pix-guided-directive' || event.message.role === 'assistant') flush();
    return guided.messageEnd(event, ctx);
  });
  pi.on('tool_call', (event, ctx) => guided?.beforeTool(event, ctx));
  pi.on('tool_result', event => guided?.observe(event));
  pi.on('agent_settled', () => { guided = undefined; pending = null; meter = newMeter(); });
  pi.on('session_shutdown', () => { guided = undefined; suspended = []; pending = null; meter = newMeter(); });

  pi.on("turn_end", async (event, ctx) => {
    if (guided) return guided.endTurn(event, ctx);
    const cfg = config();
    const mode = effectiveAdvisorMode(cfg, ADVISOR_PROJECT);
    // No automatic review on the same turn as a consultation. Neither reporting
    // adoption nor updating the checklist is a substantive work step.
    if (!Array.isArray(event.toolResults) || event.toolResults.some(r => ['advisor', 'advisor_checkpoint'].includes(r?.toolName)) ||
        !event.toolResults.some(r => !['pix_update_plan', 'advisor_adopted'].includes(r?.toolName))) return;
    if (mode === "on_demand") {
      if (initialReviewed) return;
      initialReviewed = true;
      const result = await review(ctx, "initial");
      if (!result.ok) {
        if (!result.aborted && !result.disabled) record(pi, { text: result.error, model: null }, "initial", cfg);
        return;
      }
      record(pi, result, "initial", cfg);
      if (result.text === NO_CONCERNS) return;
      lastAdvisorModel = result.model ? `${result.model.provider}/${result.model.id}` : "";
      lastAdviceAt = Date.now();
      return {
        entries: [...(event.entries || []), customMessage(result.text)],
        continue: true,
      };
    }
    if (mode !== "periodic") return;
    steps += 1;
    if (!initialReviewed) {
      initialReviewed = true;
      const initial = await review(ctx, "periodic_initial");
      if (!initial.ok) {
        if (!initial.aborted && !initial.disabled) record(pi, { text: initial.error, model: null }, "periodic_initial", cfg);
        return;
      }
      record(pi, initial, "periodic_initial", cfg);
      if (initial.text === NO_CONCERNS) return;
      lastAdvisorModel = initial.model ? `${initial.model.provider}/${initial.model.id}` : "";
      lastAdviceAt = Date.now();
      return {
        entries: [...(event.entries || []), customMessage(initial.text, true)],
        continue: true,
      };
    }
    if (steps % cfg.interval !== 0) return;
    const result = await review(ctx, "periodic");
    if (!result.ok) {
      if (!result.aborted && !result.disabled) record(pi, { text: result.error, model: null }, "periodic", cfg);
      return;
    }
    record(pi, result, "periodic", cfg);
    if (result.text === NO_CONCERNS) return;
    lastAdvisorModel = result.model ? `${result.model.provider}/${result.model.id}` : "";
    lastAdviceAt = Date.now();
    return {
      entries: [...(event.entries || []), customMessage(result.text)],
      continue: true,
    };
  });
}
