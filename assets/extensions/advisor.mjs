// Pix Advisor Mode: a read-only flagship model reviews the main model's conversation
// at key checkpoints. The main model keeps every execution tool; the advisor has none.
//
// Modes (persisted in Pix config under `advisor`, read live on every turn):
//   off        - tool hidden, no automatic reviews
//   on_demand  - `advisor()` tool active; the main model asks at four checkpoints
//   periodic   - the runtime reviews every N substantive tool rounds
//
// The extension is loaded even while off so the composer can switch modes without
// restarting Pi. It never receives or writes credentials itself: model calls use
// Pi's existing provider registry and authentication.

import { readFileSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { convertToLlm, serializeConversation } from "@earendil-works/pi-coding-agent";
import {
  ADVISOR_SYSTEM_PROMPT,
  NO_CONCERNS,
  advisorScopeAllows,
  closeTranscriptPrompt,
  effectiveAdvisorMode,
  normalizeAdvice,
  normalizeAdvisorConfig,
  pickAdvisorModel,
  reviewInstruction,
} from "./advisor_core.mjs";

const CONFIG_PATH = process.env.PIX_CONFIG_FILE || join(homedir(), ".pi", "pix", "config.json");
const ADVISOR_PROJECT = process.env.PIX_ADVISOR_PROJECT || "";
const TOOL_NAME = "advisor";
const MAX_REVIEW_CHARS = 120_000;
const MAX_ADVICE_TOKENS = 800;
const ADVICE_TTL_MS = 30 * 60 * 1000;

let cachedConfig = { key: "0:0", value: normalizeAdvisorConfig(null) };

export function readAdvisorConfig(configPath = CONFIG_PATH) {
  let key = "0:0";
  try {
    const st = statSync(configPath);
    key = `${st.mtimeMs}:${st.size}`;
  } catch {
    key = "0:0";
  }
  if (key === cachedConfig.key) return cachedConfig.value;
  let raw = {};
  try {
    raw = JSON.parse(readFileSync(configPath, "utf8")) || {};
  } catch {
    raw = {};
  }
  cachedConfig = { key, value: normalizeAdvisorConfig(raw.advisor) };
  return cachedConfig.value;
}

function textFromResponse(response) {
  if (typeof response?.content === "string") return response.content;
  if (!response || !Array.isArray(response.content)) return "";
  return response.content
    .filter(block => block && block.type === "text" && typeof block.text === "string")
    .map(block => block.text)
    .join("\n");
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

function usageTotal(usage) {
  const value = usage && typeof usage === "object" ? usage : {};
  const explicit = Number(value.totalTokens ?? value.total ?? 0);
  if (Number.isFinite(explicit) && explicit > 0) return explicit;
  return ["input", "output", "cacheRead", "cacheWrite"].reduce((sum, key) => {
    const n = Number(value[key] ?? 0);
    return sum + (Number.isFinite(n) && n > 0 ? n : 0);
  }, 0);
}

function recordUsage(pi, model, usage, kind) {
  if (typeof pi.appendEntry !== "function") return;
  const tokens = usageTotal(usage);
  if (!tokens) return;
  try {
    pi.appendEntry("pix-advisor-usage", {
      model: model ? `${model.provider}/${model.id}` : "",
      tokens: Math.round(tokens),
      kind,
      at: Date.now(),
    });
  } catch {
    // Usage display must never break the main turn.
  }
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
  let reviewing = false;
  let warnedMissing = false;
  let advisorCalls = 0;
  let initialReviewed = false;
  let checkedMilestones = new Set();
  let lastAdvisorModel = "";
  let lastAdviceAt = 0;
  const MAX_ADVISOR_CALLS = 6;

  function syncTools() {
    if (typeof pi.getActiveTools !== "function" || typeof pi.setActiveTools !== "function") return;
    try {
      const cfg = readAdvisorConfig();
      const current = pi.getActiveTools() || [];
      const next = current.filter(name => name !== TOOL_NAME);
      const mode = effectiveAdvisorMode(cfg, ADVISOR_PROJECT);
      if (mode === "on_demand") next.push(TOOL_NAME);
      if (mode === "periodic") next.push("advisor_checkpoint");
      if (mode !== "off") next.push("advisor_adopted");
      const changed = next.length !== current.length || next.some(name => !current.includes(name));
      if (changed) pi.setActiveTools([...new Set(next)]);
    } catch {
      // A tool-selection failure must not break the main turn.
    }
  }

  async function review(ctx, kind, milestone = "") {
    const cfg = readAdvisorConfig();
    if (!advisorScopeAllows(cfg, ADVISOR_PROJECT) || cfg.mode === "off") {
      return { ok: false, error: "顾问模式未对当前工程开启", disabled: true };
    }
    if (reviewing) return { ok: false, error: "顾问正在审阅上一条快照" };
    reviewing = true;
    try {
      const models = ctx.modelRegistry.getAvailable();
      const picked = pickAdvisorModel(models, ctx.model, cfg);
      if (!picked.model) {
        const message = picked.reason === "configured_model_unavailable"
          ? "已配置的顾问模型当前不可用，请在顾问设置中重新选择。"
          : "没有可用的顾问模型，请在顾问设置中选择一个文本模型。";
        if (!warnedMissing) {
          warnedMissing = true;
          record(pi, { text: message, model: null }, kind, cfg);
        }
        return { ok: false, error: message, model: null };
      }
      warnedMissing = false;
      const snapshot = serializeConversation(convertToLlm(ctx.sessionManager.buildSessionContext().messages));
      const budget = Math.max(16_000, Math.min(MAX_REVIEW_CHARS,
        Math.floor((picked.model.contextWindow || 64_000) * 2.5)));
      const prompt = `${reviewInstruction(kind, milestone)}\n${closeTranscriptPrompt(snapshot, budget)}`;
      const response = await ctx.modelRegistry.complete(picked.model, {
        systemPrompt: ADVISOR_SYSTEM_PROMPT,
        messages: [{ role: "user", content: [{ type: "text", text: prompt }], timestamp: Date.now() }],
      }, {
        signal: ctx.signal,
        maxTokens: Math.min(MAX_ADVICE_TOKENS, picked.model.maxTokens || MAX_ADVICE_TOKENS),
        // Periodic reviews reuse most of the previous snapshot; let the provider
        // cache the stable prefix, matching MiniMax's cache-locality optimization.
        cacheRetention: "short",
      });
      if (response?.stopReason === "aborted") return { ok: false, error: "顾问审阅已取消", aborted: true };
      const text = normalizeAdvice(textFromResponse(response));
      if (!text) return { ok: false, error: "顾问返回了空建议", model: picked.model };
      try {
        pi.appendUsage({
          kind: "advisor",
          provider: picked.model.provider,
          model: picked.model.id,
          usage: response.usage,
          note: kind,
        });
      } catch {
        // Older Pi may not expose usage records; advice is still valid.
      }
      recordUsage(pi, picked.model, response.usage, kind);
      return { ok: true, text, model: picked.model };
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      if (error?.name === "AbortError" || /\babort(?:ed)?\b/i.test(message)) {
        return { ok: false, error: "顾问审阅已取消", aborted: true };
      }
      const safe = message.replace(/\b(sk|ak|key)[-_][A-Za-z0-9_-]{8,}/gi, "$1-***");
      return { ok: false, error: `顾问审阅失败: ${safe}`.slice(0, 500), model: null };
    } finally {
      reviewing = false;
    }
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
      const currentConfig = readAdvisorConfig();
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
      const result = await review(ctx, "on_demand");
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
    description: "Ask the read-only advisor to verify the effect of a completed important milestone. Use it after finishing a milestone from the task plan, not after every small step.",
    promptSnippet: "Verify a completed milestone with the read-only advisor.",
    promptGuidelines: [
      "Call advisor_checkpoint after completing a material milestone from the initial plan, with its stable plan ID and a one-line milestone description.",
      "Reuse the same milestone id when re-reporting; do not call advisor_checkpoint twice for the same plan node.",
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
      const cfg = readAdvisorConfig();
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
      checkedMilestones.add(milestoneId);
      const result = await review(ctx, "checkpoint", milestone);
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
      const cfg = readAdvisorConfig();
      if (effectiveAdvisorMode(cfg, ADVISOR_PROJECT) === "off") {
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

  pi.on("session_start", () => {
    steps = 0;
    advisorCalls = 0;
    initialReviewed = false;
    checkedMilestones = new Set();
    lastAdviceAt = 0;
    syncTools();
  });

  pi.on("before_agent_start", event => {
    if (event?.messageType === "user") {
      steps = 0;
        advisorCalls = 0;
      initialReviewed = false;
      checkedMilestones = new Set();
      lastAdviceAt = 0;
    }
    syncTools();
  });

  pi.on("turn_end", async (event, ctx) => {
    const cfg = readAdvisorConfig();
    const mode = effectiveAdvisorMode(cfg, ADVISOR_PROJECT);
    // Checklist updates remain journaled but do not represent a round of work.
    if (!Array.isArray(event.toolResults) || !event.toolResults.some(result => result?.toolName !== "pix_update_plan")) return;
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
