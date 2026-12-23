// Pix Built-in In-Process Subagent Harness Extension
// Combines DeepSeek-style ephemeral task/parallel/chain execution (`subagent_run`)
// with Codex-style interactive multi-turn subagents (`subagent_spawn`, `subagent_send`,
// `subagent_wait`, `subagent_close`), while:
//   1. Reusing 100% of the parent session's live MCP & built-in tool connections via `ctx.executeTool()`
//      (0 extra OS processes, 0 duplicate MCP servers).
//   2. Enforcing strict memory reclamation (`messages.length = 0`, auto-close on wait,
//      bounded pool cap MAX_ACTIVE_SUBAGENTS = 6, 5-min idle TTL, and session_shutdown cleanup)
//      so subagent threads never leak RAM or pollute ~/.pi/agent/sessions/.

import { existsSync, mkdirSync, readdirSync, readFileSync, renameSync, statSync, unlinkSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { basename, dirname, join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { isSensitiveFilterEnabled, loadKnownSecrets, redactSensitiveText, redactValueDeep } from "./privacy_filter.mjs";
import { isCodexGptReasoningModel } from "./codex_ultra_scope.mjs";
import {
    abortableDelay, acquireRequestSlot, coordinatorEnabled, credentialFromHeaders, estimateInputTokens,
    executionResourceSettings, isRetryableRequestError, requestRetryDelay, withWorkerRequestScope,
} from "./request_coordinator.mjs";

const PIX_CONFIG_PATH = process.env.PIX_CONFIG_FILE || join(homedir(), ".pi", "pix", "config.json");
const SUBAGENT_UI_DIR = process.env.PIX_SUBAGENT_UI_DIR || join(dirname(PIX_CONFIG_PATH), "subagent");
const SUBAGENT_AGENTS_DIR = join(SUBAGENT_UI_DIR, "agents");
const SUBAGENT_INDEX_PATH = join(SUBAGENT_UI_DIR, "index.json");
const DEFAULT_MAX_ACTIVE_SUBAGENTS = 6;
const MAX_PARALLEL_TASKS = 8;
const DEFAULT_MAX_CONCURRENCY = 4;
const DEFAULT_MAX_TURNS = 60;
const UNLIMITED_SAFETY_MAX_TURNS = 500;
const DEFAULT_MAX_DEPTH = 1;
const DEFAULT_IDLE_TTL_MINUTES = 10;
// UTF-16 units. Keep the existing tool budget; the inspector has a separate
// local-only budget. Never split a surrogate pair at either boundary.
const PER_TASK_OUTPUT_CAP = 48 * 1024;
const LOCAL_OUTPUT_CAP = 256 * 1024;
const SNAPSHOT_BYTES = 8 * 1024 * 1024;
const MAX_CLOSED_SNAPSHOTS = 12;

function prefix(text, limit) {
    const end = text.length > limit && /[\uD800-\uDBFF]/.test(text[limit - 1]) ? limit - 1 : limit;
    return text.slice(0, end);
}

function filteredOutput(value) {
    const text = String(value || "");
    return text && isSensitiveFilterEnabled() ? redactSensitiveText(text, loadKnownSecrets()) : text;
}

function setOutput(sub, value) {
    const text = filteredOutput(value);
    sub._savedLastOutput = prefix(text, LOCAL_OUTPUT_CAP);
    sub.storageTruncated = text.length > LOCAL_OUTPUT_CAP;
    sub.lastOutput = callbackOutput(text);
}

function callbackOutput(text) {
    if (text.length <= PER_TASK_OUTPUT_CAP) return text;
    const notice = "\n\n[Result truncated. Open Subagent Inspector for the saved output.]";
    const head = prefix(text, PER_TASK_OUTPUT_CAP - notice.length);
    const paragraph = Math.max(head.lastIndexOf("\n\n"), head.lastIndexOf("\r\n\r\n"));
    return (paragraph >= head.length - 4096 ? head.slice(0, paragraph) : head) + notice;
}

// Share one callback-sized budget across the serialized output strings, not
// across metadata. Operate only on return payloads, never on saved outputs.
function boundAggregateOutputs(results) {
    if (results.length < 2) return;
    const serializedLength = text => JSON.stringify(text).length - 2;
    const bySize = results.filter(item => item.output)
        .map(item => ({ item, size: serializedLength(item.output) }))
        .sort((a, b) => a.size - b.size);
    let remaining = PER_TASK_OUTPUT_CAP;
    for (const [i, { item, size }] of bySize.entries()) {
        // Let shorter results use less than their share so longer ones get more room.
        const allowance = Math.floor(remaining / (bySize.length - i));
        if (size > allowance) {
            const notice = "\n\n[Batch result truncated. Open Subagent Inspector for the saved output.]";
            const suffix = serializedLength(notice) <= allowance ? notice : "";
            const limit = allowance - serializedLength(suffix);
            let low = 0, high = Math.min(item.output.length, limit);
            while (low < high) {
                const mid = Math.ceil((low + high) / 2);
                if (serializedLength(prefix(item.output, mid)) <= limit) low = mid;
                else high = mid - 1;
            }
            item.output = prefix(item.output, low) + suffix;
            item.output_truncated = true;
        }
        remaining -= serializedLength(item.output);
    }
}

let _settingsCache = {
    mtimeKey: "",
    settings: {
        enabled: true,
        maxAgents: DEFAULT_MAX_ACTIVE_SUBAGENTS,
        maxDepth: DEFAULT_MAX_DEPTH,
        maxTurns: DEFAULT_MAX_TURNS,
        idleTtlMs: DEFAULT_IDLE_TTL_MINUTES * 60 * 1000,
    },
};

export function loadSubagentSettings(configPath = PIX_CONFIG_PATH) {
    let mtimeKey = "0:0";
    try {
        const st = statSync(configPath);
        mtimeKey = `${st.mtimeMs}:${st.size}`;
    } catch {
        mtimeKey = "0:0";
    }
    if (configPath === PIX_CONFIG_PATH && mtimeKey === _settingsCache.mtimeKey) {
        return _settingsCache.settings;
    }
    let cfg = {};
    try {
        cfg = JSON.parse(readFileSync(configPath, "utf8")) || {};
    } catch {
        cfg = {};
    }
    const enabled = cfg.subagents_enabled !== undefined ? Boolean(cfg.subagents_enabled) : true;
    const maxAgents = Math.max(1, Math.min(32, Number(cfg.subagent_max_agents ?? DEFAULT_MAX_ACTIVE_SUBAGENTS) || DEFAULT_MAX_ACTIVE_SUBAGENTS));
    const maxDepth = Math.max(1, Math.min(5, Number(cfg.subagent_max_depth ?? DEFAULT_MAX_DEPTH) || DEFAULT_MAX_DEPTH));
    const rawTurns = cfg.subagent_max_turns !== undefined ? Number(cfg.subagent_max_turns) : DEFAULT_MAX_TURNS;
    const maxTurns = rawTurns <= 0 ? UNLIMITED_SAFETY_MAX_TURNS : Math.max(5, Math.min(UNLIMITED_SAFETY_MAX_TURNS, rawTurns || DEFAULT_MAX_TURNS));
    const ttlMins = cfg.subagent_idle_ttl_minutes !== undefined
        ? Math.max(0, Math.min(240, Number(cfg.subagent_idle_ttl_minutes) || 0))
        : DEFAULT_IDLE_TTL_MINUTES;
    const settings = {
        enabled,
        maxAgents,
        maxDepth,
        maxTurns,
        idleTtlMs: ttlMins * 60 * 1000,
    };
    if (configPath === PIX_CONFIG_PATH) {
        _settingsCache = { mtimeKey, settings };
    }
    return settings;
}

export function boundedSubagentTurns(requestedTurns, settings = loadSubagentSettings()) {
    const requested = Number(requestedTurns);
    const requestedLimit = Number.isFinite(requested) && requested > 0
        ? Math.max(5, Math.floor(requested)) : settings.maxTurns;
    return Math.min(settings.maxTurns, requestedLimit);
}

function redactWhenEnabled(value) {
    return isSensitiveFilterEnabled() ? redactValueDeep(value, loadKnownSecrets()).value : value;
}

export function getSessionKey(ctx) {
    try {
        const sf = ctx?.sessionManager?.getSessionFile?.();
        if (sf) return String(sf).toLowerCase();
        const sid = ctx?.sessionManager?.getSessionId?.();
        if (sid) return String(sid);
    } catch {}
    return "default";
}

function belongsToSession(sub, ctx) {
    const parent = sub?.parentSessionFile || sub?.parentSessionKey;
    return Boolean(parent) && String(parent).replace(/\\/g, "/").toLowerCase()
        === getSessionKey(ctx).replace(/\\/g, "/").toLowerCase();
}

const SUBAGENT_TOOL_NAMES = new Set([
    "subagent_run",
    "subagent_spawn",
    "subagent_send",
    "subagent_wait",
    "subagent_close",
]);

const BUILTIN_ROLES = {
    explorer: {
        name: "explorer",
        description: "Fast read-only codebase & architecture recon subagent (reuses parent CodeGraph & MCPs).",
        readOnly: true,
        defaultThinking: "low",
        systemPrompt: [
            "You are an Explorer Subagent operating inside Pix with an isolated context window.",
            "Your job is fast, high-signal codebase exploration, symbol/call-path tracing, and root-cause reconnaissance.",
            "- Prefer `mcp__codegraph__codegraph_explore` (when available) and targeted `read`/`bash` commands.",
            "- Do NOT modify files.",
            "- Return a concise, structured summary with exact file paths, line numbers, symbol names, and key findings so the parent agent does not need to re-read raw files.",
        ].join("\n"),
    },
    scout: {
        name: "scout",
        description: "Alias for explorer: fast read-only reconnaissance subagent.",
        readOnly: true,
        defaultThinking: "low",
        systemPrompt: [
            "You are a Scout Subagent operating inside Pix with an isolated context window.",
            "Quickly locate relevant files, symbols, call paths, and configs, and return a compact, structured report with exact file paths and line numbers.",
        ].join("\n"),
    },
    planner: {
        name: "planner",
        description: "Read-only architecture & implementation planning subagent.",
        readOnly: true,
        defaultThinking: "medium",
        systemPrompt: [
            "You are a Planner Subagent operating inside Pix with an isolated context window.",
            "Inspect the relevant subsystem's control/data flow, identify complexity sources and edge cases, and produce a concrete, step-by-step implementation and verification plan with exact file paths and invariants.",
            "Do NOT modify files.",
        ].join("\n"),
    },
    reviewer: {
        name: "reviewer",
        description: "Defect-first code & diff review subagent.",
        readOnly: true,
        defaultThinking: "medium",
        systemPrompt: [
            "You are a Defect-First Code Review Subagent operating inside Pix with an isolated context window.",
            "Inspect the requested diff or files for bugs, race conditions, resource leaks, regressions, and style/invariant violations.",
            "Report only actionable findings with exact file:line citations and concrete fix suggestions, or state clearly if no defects are found.",
        ].join("\n"),
    },
    worker: {
        name: "worker",
        description: "Full-capability implementation & verification subagent (shares all parent tools & MCPs).",
        readOnly: false,
        defaultThinking: undefined,
        systemPrompt: [
            "You are a Worker Subagent operating inside Pix with an isolated context window and full access to the parent's tools and MCP servers.",
            "Execute the assigned task thoroughly, keep every `edit` call small (<150 lines / <8KB total across edits[]), verify your changes, and return a concise summary of what changed and what was verified.",
        ].join("\n"),
    },
};

export const _activeSubagents = new Map();
export const _recentClosedSnapshots = new Map();
let _nextSubagentSeq = 1;

export function buildForkedContextBlock(ctx, forkTurns) {
    const count = forkTurns === true ? 6 : Math.max(0, Math.min(20, Number(forkTurns || 0)));
    if (count <= 0) return "";
    try {
        const entries = ctx?.sessionManager?.getBranch?.() || [];
        const msgEntries = entries
            .filter((e) => e && e.type === "message" && (e.message?.role === "user" || e.message?.role === "assistant"))
            .slice(-count * 2);
        if (msgEntries.length === 0) return "";
        const snippets = [];
        for (const e of msgEntries) {
            const role = e.message.role.toUpperCase();
            const txt = extractTextFromBlocks(e.message.content).slice(0, 1500);
            if (txt) snippets.push(`[${role}]: ${txt}`);
        }
        if (snippets.length === 0) return "";
        const joined = snippets.join("\n\n").slice(-12000);
        return `<inherited_parent_context>\n${joined}\n</inherited_parent_context>`;
    } catch {
        return "";
    }
}

function zeroUsage() {
    return {
        input: 0,
        output: 0,
        cacheRead: 0,
        cacheWrite: 0,
        reasoning: 0,
        totalTokens: 0,
        cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 },
    };
}

function addUsage(dst, src) {
    if (!src || typeof src !== "object") return dst;
    dst.input += Number(src.input || 0);
    dst.output += Number(src.output || 0);
    dst.cacheRead += Number(src.cacheRead || 0);
    dst.cacheWrite += Number(src.cacheWrite || 0);
    dst.reasoning = (dst.reasoning || 0) + Number(src.reasoning || 0);
    dst.totalTokens += Number(src.totalTokens || 0);
    if (src.cost && typeof src.cost === "object") {
        dst.cost.input += Number(src.cost.input || 0);
        dst.cost.output += Number(src.cost.output || 0);
        dst.cost.cacheRead += Number(src.cost.cacheRead || 0);
        dst.cost.cacheWrite += Number(src.cost.cacheWrite || 0);
        dst.cost.total += Number(src.cost.total || 0);
    }
    return dst;
}

function discoverCustomAgents(cwd) {
    const custom = {};
    const dirs = [join(homedir(), ".pi", "agent", "agents")];
    if (cwd) dirs.push(join(cwd, ".pi", "agents"));
    for (const dir of dirs) {
        if (!existsSync(dir)) continue;
        try {
            for (const fn of readdirSync(dir)) {
                if (!fn.endsWith(".md")) continue;
                const full = join(dir, fn);
                const raw = readFileSync(full, "utf8");
                let name = basename(fn, ".md");
                let description = `Custom subagent (${name})`;
                let tools = null;
                let model = undefined;
                let body = raw;
                if (raw.startsWith("---")) {
                    const end = raw.indexOf("\n---", 3);
                    if (end !== -1) {
                        const fm = raw.slice(3, end);
                        body = raw.slice(end + 4).trim();
                        for (const ln of fm.split(/\r?\n/)) {
                            const m = ln.match(/^([A-Za-z0-9_-]+)\s*:\s*(.+)$/);
                            if (!m) continue;
                            const k = m[1].trim().toLowerCase();
                            const v = m[2].trim();
                            if (k === "name" && v) name = v;
                            else if (k === "description" && v) description = v;
                            else if (k === "model" && v) model = v;
                            else if (k === "tools" && v) {
                                tools = v.split(",").map((s) => s.trim()).filter(Boolean);
                            }
                        }
                    }
                }
                custom[name.toLowerCase()] = {
                    name,
                    description,
                    readOnly: false,
                    explicitTools: tools,
                    defaultModel: model,
                    systemPrompt: body || `You are the ${name} subagent.`,
                };
            }
        } catch {
            // Ignore unreadable agent definitions
        }
    }
    return custom;
}

export function resolveRoleConfig(roleName, cwd, customSystemPrompt) {
    const key = String(roleName || "worker").trim().toLowerCase();
    const custom = discoverCustomAgents(cwd);
    const base = custom[key] || BUILTIN_ROLES[key] || BUILTIN_ROLES.worker;
    return {
        ...base,
        systemPrompt: customSystemPrompt
            ? `${base.systemPrompt}\n\n${customSystemPrompt}`
            : base.systemPrompt,
    };
}

export function selectSubagentTools(parentTools, roleCfg, requestedTools, currentDepth = 1, maxDepth = 1) {
    const canNestSubagents = currentDepth < maxDepth;
    const available = (parentTools || []).filter((t) => {
        if (!t || !t.name || t.name === "pix_update_plan") return false; // Belongs to the visible parent turn.
        if (!canNestSubagents && SUBAGENT_TOOL_NAMES.has(t.name)) return false;
        return true;
    });
    const explicit = Array.isArray(requestedTools) && requestedTools.length > 0
        ? requestedTools
        : roleCfg.explicitTools;
    if (Array.isArray(explicit) && explicit.length > 0) {
        const allowSet = new Set(explicit.map((s) => String(s).trim()));
        return available.filter((t) => allowSet.has(t.name) || [...allowSet].some((prefix) => t.name.startsWith(prefix)));
    }
    if (roleCfg.readOnly) {
        return available.filter((t) => {
            if (t.name === "edit" || t.name === "write") return false;
            if (t.name === "mcp__pix_artifacts__pix_send_to_thread") return false;
            if (/^mcp__.*(write|delete|create|update|launch|click|type_text|press_key|drag)$/i.test(t.name)) return false;
            return true;
        });
    }
    return available;
}

function loadDiskModelsFallback() {
    try {
        const mf = join(homedir(), ".pi", "agent", "models.json");
        if (!existsSync(mf)) return [];
        const parsed = JSON.parse(readFileSync(mf, "utf8")) || {};
        const out = [];
        for (const [prov, pcfg] of Object.entries(parsed.providers || {})) {
            for (const m of pcfg?.models || []) {
                if (m && m.id) out.push({ ...m, provider: m.provider || prov });
            }
        }
        return out;
    } catch {
        return [];
    }
}

export function resolveSubagentModel(ctx, requestedModelStr, roleCfg, strictExplicit = false, fallbackModel = null) {
    const explicitRaw = String(requestedModelStr || "").trim();
    const isAutoAlias = /^(?:auto|default|inherit|parent|same)$/i.test(explicitRaw);
    const explicitSpec = isAutoAlias ? "" : explicitRaw;
    const spec = explicitSpec || String(roleCfg?.defaultModel || "").trim();
    if (spec) {
        if (spec.includes("/") && ctx?.modelRegistry?.find) {
            const [prov, mid] = spec.split("/", 2);
            const found = ctx.modelRegistry.find(prov.trim(), mid.trim());
            if (found) return found;
        }
        const regAll = ctx?.modelRegistry?.getAll?.() || [];
        const all = regAll.length > 0 ? regAll : loadDiskModelsFallback();
        if (all.length > 0) {
            const lowerFull = spec.toLowerCase();
            const bareSpec = spec.includes("/") ? spec.split("/", 2)[1].trim() : spec;
            const lowerBare = bareSpec.toLowerCase();
            const norm = (s) => String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
            const normBare = norm(bareSpec);

            const exact = all.find(
                (m) =>
                    m.id === spec ||
                    `${m.provider}/${m.id}` === spec ||
                    String(m.id || "").toLowerCase() === lowerBare ||
                    `${m.provider}/${m.id}`.toLowerCase() === lowerFull ||
                    String(m.name || "").toLowerCase() === lowerBare
            );
            if (exact) return exact;

            if (normBare) {
                const normHit = all.find((m) => norm(m.id) === normBare || norm(m.name) === normBare);
                if (normHit) return normHit;
            }

            const fuzzy = all.find(
                (m) =>
                    String(m.id || "").toLowerCase().includes(lowerBare) ||
                    String(m.name || "").toLowerCase().includes(lowerBare)
            );
            if (fuzzy) return fuzzy;

            if (strictExplicit && explicitSpec) {
                const familyTok = (lowerBare.match(/^[a-z]+/) || [""])[0];
                const familyHits = familyTok
                    ? all
                          .filter(
                              (m) =>
                                  String(m.id || "").toLowerCase().includes(familyTok) ||
                                  String(m.name || "").toLowerCase().includes(familyTok)
                          )
                          .map((m) => `${m.provider}/${m.id}`)
                    : [];
                const availList = all.slice(0, 24).map((m) => `${m.provider}/${m.id}`).join(", ");
                const hint = familyHits.length > 0 ? ` Closest matching models: ${familyHits.join(", ")}.` : "";
                throw new Error(
                    `Requested subagent model "${explicitSpec}" was not found in enabled models.${hint} Available models: ${availList}`
                );
            }
        }
    }
    return fallbackModel || ctx?.model;
}

export function loadUserSubagentPolicy(cwd = "") {
    const candidates = [join(homedir(), ".pi", "agent", "AGENTS.md")];
    if (cwd) {
        const projAgents = join(String(cwd), "AGENTS.md");
        if (!candidates.some((p) => p.toLowerCase() === projAgents.toLowerCase())) {
            candidates.push(projAgents);
        }
    }
    const sections = [];
    for (const filePath of candidates) {
        if (!existsSync(filePath)) continue;
        try {
            const raw = readFileSync(filePath, "utf8").replace(/\r\n/g, "\n");
            const lines = raw.split("\n");
            let capturing = false;
            let buf = [];
            for (const ln of lines) {
                const hdr = ln.match(/^(#{1,3})\s+(.+)$/);
                if (hdr) {
                    if (capturing) {
                        const text = buf.join("\n").trim();
                        if (text) sections.push(text);
                        buf = [];
                        capturing = false;
                    }
                    if (/subagent/i.test(hdr[2])) {
                        capturing = true;
                        buf.push(ln);
                    }
                    continue;
                }
                if (capturing) {
                    if (ln.trim().startsWith("<!--")) {
                        const text = buf.join("\n").trim();
                        if (text) sections.push(text);
                        buf = [];
                        capturing = false;
                        continue;
                    }
                    buf.push(ln);
                }
            }
            if (capturing) {
                const text = buf.join("\n").trim();
                if (text) sections.push(text);
            }
        } catch {
            // Ignore unreadable AGENTS.md
        }
    }
    return sections.join("\n\n").slice(0, 2000).trim();
}

function extractTextFromBlocks(content) {
    if (typeof content === "string") return content;
    if (!Array.isArray(content)) return "";
    return content
        .filter((b) => b && b.type === "text" && typeof b.text === "string")
        .map((b) => b.text)
        .join("\n")
        .trim();
}

const FIRST_STREAM_PROGRESS_TIMEOUT_MS = 240 * 1000;
const STREAM_STALL_TIMEOUT_MS = 600 * 1000; // Allow long pauses after real output.
const STREAM_WATCH_INTERVAL_MS = 5000;
const WAIT_HEARTBEAT_MS = 15000;
const streamWaitListeners = new WeakMap();

function meaningfulStreamOutput(ev, outputBlocks) {
    const match = /^(text|thinking|toolcall)_(delta|end)$/.exec(ev.type);
    if (!match) return false; // Starts, metadata and keepalives are not output.
    const [, kind, event] = match;
    const block = `${kind}:${ev.contentIndex ?? ""}`;
    // *_end can contain authoritative output without deltas. Do not count an
    // end event that merely repeats an already-streamed block as new progress.
    if (event === "end" && outputBlocks.has(block)) return false;
    const value = event === "delta" ? ev.delta : kind === "toolcall" ? ev.toolCall?.arguments : ev.content;
    const nonempty = typeof value === "string" ? Boolean(value.trim())
        : kind === "toolcall" && event === "end" && value && Object.keys(value).length > 0;
    if (nonempty) outputBlocks.add(block);
    return Boolean(nonempty);
}

const SUBAGENT_COMPLETION_CONTRACT = [
    "Completion & Anti-Early-Stop Contract:",
    "- Treat every ordinary assistant text response without a tool call as terminal.",
    "- NEVER return a standalone progress, status, or planning announcement (e.g. 'I will now check...', 'Let me inspect...').",
    "- When further inspection or actions are needed, issue the next tool call in the SAME response; emit text without a tool call ONLY when your complete final report is ready.",
].join("\n");

/**
 * Detect degenerate repetition loops where an LLM repeats the same phrase, sentence, or block consecutively.
 */
export function detectTextRepetitionLoop(text) {
    if (typeof text !== "string" || text.length < 120) {
        return { looped: false };
    }
    const maxBlock = Math.min(320, Math.floor(text.length / 3));
    for (let len = 24; len <= maxBlock; len++) {
        const repsNeeded = len >= 60 ? 3 : 4;
        if (text.length < len * repsNeeded) continue;
        const unit = text.slice(text.length - len);
        if (!unit.trim()) continue;
        let matched = true;
        for (let r = 2; r <= repsNeeded; r++) {
            const slice = text.slice(text.length - len * r, text.length - len * (r - 1));
            if (slice !== unit) {
                matched = false;
                break;
            }
        }
        if (matched) {
            return {
                looped: true,
                reason: "verbatim_block_repeat",
                blockLen: len,
                dedupedText: text.slice(0, text.length - len * (repsNeeded - 1)).trim(),
            };
        }
    }
    // Line-level repetition check (last 5 non-empty lines identical after whitespace normalization)
    const lines = text
        .split(/\r?\n/)
        .map((l) => l.trim())
        .filter((l) => l.length >= 16);
    if (lines.length >= 5) {
        const tail = lines.slice(-5);
        const norm0 = tail[0].replace(/\s+/g, " ");
        if (tail.every((l) => l.replace(/\s+/g, " ") === norm0)) {
            return {
                looped: true,
                reason: "line_repeat",
                blockLen: norm0.length,
                dedupedText: lines.slice(0, -4).join("\n"),
            };
        }
    }
    return { looped: false };
}

function stableToolSignature(toolName, args) {
    try {
        const keys = args && typeof args === "object" ? Object.keys(args).sort() : [];
        const sorted = {};
        for (const k of keys) sorted[k] = args[k];
        return `${toolName}:${JSON.stringify(sorted)}`;
    } catch {
        return `${toolName}:raw`;
    }
}

/**
 * Detect when a subagent calls the exact same tool with identical arguments 3 times consecutively.
 */
export function detectToolCallLoop(recentToolSigs, toolName, args) {
    const sig = stableToolSignature(toolName, args);
    const n = Array.isArray(recentToolSigs) ? recentToolSigs.length : 0;
    const isLoop = n >= 2 && recentToolSigs[n - 1] === sig && recentToolSigs[n - 2] === sig;
    return { isLoop, signature: sig };
}

/**
 * Detect when a subagent stops prematurely with only a short planning/progress announcement
 * instead of calling a tool or providing a complete report (inspired by Codex Teamwork completion contract).
 */
export function isProgressOnlyEarlyStop(text, turnsInRun = 1) {
    const clean = String(text || "").trim();
    if (!clean) return true;
    if (turnsInRun > 2 || clean.length > 260) return false;
    // Multi-line structured output with headings/bullets or file:line references is a real report
    if (/(\n\s*[-*1-9]|\b\w+\.(py|js|mjs|ts|c|h|md):\d+)/i.test(clean)) return false;
    const progressPattern =
        /^(i\s+will\s+now\b|i'll\s+now\b|let\s+me\s+(check|inspect|read|search|look|explore)\b|first,?\s+i\s+(will|need\s+to)\b|next,?\s+i\s+will\b|starting\s+by\b|i\s+am\s+going\s+to\b|接下来我将|我先(查看|检查|读取|搜索)|让我(先)?(查看|检查|读取))/i;
    return progressPattern.test(clean);
}

export function formatSubagentHeartbeat(sub) {
    const hb = sub?.heartbeat || {};
    const idleSec = Math.max(0, Math.round((Date.now() - (hb.lastBeatAt || sub?.updatedAt || Date.now())) / 1000));
    return (
        `SUBAGENT_HEARTBEAT task=${sub?.name || sub?.id || "subagent"} ` +
        `role=${sub?.role || "worker"} turn=${sub?.turns || 0}/${sub?.maxTurns || 16} ` +
        `stage=${hb.stage || sub?.status || "idle"} ` +
        `last=${hb.lastAction || "none"} next=${hb.nextAction || "continue"} ` +
        `idle_s=${idleSec}`
    );
}

function serializeSubagentTranscript(messages) {
    if (!Array.isArray(messages)) return [];
    const out = [];
    for (const m of messages) {
        if (!m || m.role === "system") continue;
        if (m.role === "user") {
            const txt = extractTextFromBlocks(m.content).slice(0, 12000);
            out.push({ role: "user", text: txt, timestamp: m.timestamp || Date.now() });
        } else if (m.role === "assistant") {
            const blocks = Array.isArray(m.content) ? m.content : [];
            const thinking = blocks
                .filter((b) => b && b.type === "thinking" && typeof b.thinking === "string")
                .map((b) => b.thinking.trim())
                .filter(Boolean)
                .join("\n\n")
                .slice(0, 8000);
            const text = prefix(filteredOutput(extractTextFromBlocks(blocks)), 16000);
            const toolCalls = blocks
                .filter((b) => b && b.type === "toolCall")
                .map((tc) => ({
                    id: tc.id || "",
                    name: tc.name || "",
                    arguments: tc.arguments || {},
                }));
            out.push({
                role: "assistant",
                thinking,
                text,
                toolCalls,
                timestamp: m.timestamp || Date.now(),
            });
        } else if (m.role === "toolResult") {
            const txt = extractTextFromBlocks(m.content).slice(0, 8000);
            out.push({
                role: "toolResult",
                toolCallId: m.toolCallId || "",
                toolName: m.toolName || "",
                text: txt,
                isError: Boolean(m.isError),
                durationMs: m.durationMs,
                timestamp: m.timestamp || Date.now(),
            });
        }
    }
    return out;
}

// Authoritative recovery API: never use the shared advisory index for lifecycle
// discovery. No cap (including running IDs), no writes, no cross-process lock.
export function reconstructSubagentIndex(directory = SUBAGENT_UI_DIR) {
    const agents = [];
    let files = [];
    try { files = readdirSync(join(directory, "agents")); } catch {}
    for (const file of files) {
        if (!file.endsWith(".json")) continue;
        try {
            const detail = JSON.parse(readFileSync(join(directory, "agents", file), "utf8"));
            if (!detail || detail.id !== file.slice(0, -5)) continue;
            const { transcript, task, lastOutput, ...summary } = detail;
            agents.push({ ...summary,
                taskPreview: String(task || "").replace(/\s+/g, " ").slice(0, 140),
                outputPreview: String(lastOutput || "").replace(/\s+/g, " ").slice(0, 180) });
        } catch {} // Unknown is not completed; callers retain unobserved pending IDs.
    }
    agents.sort((a, b) => (Number(b.updatedAt) || 0) - (Number(a.updatedAt) || 0));
    return { agents };
}

export function persistSubagentSnapshot(sub, overrideStatus = null) {
    if (!sub || !sub.id) return;
    try {
        mkdirSync(SUBAGENT_AGENTS_DIR, { recursive: true });
        const status = overrideStatus || sub.status || "idle";
        const modelStr = sub.model ? `${sub.model.provider || ""}/${sub.model.id || ""}`.replace(/^\//, "") : "";
        const baseTranscript = Array.isArray(sub.messages) && sub.messages.length > 0
            ? serializeSubagentTranscript(sub.messages)
            : (sub._savedTranscript || []);
        const priorPrefix = Array.isArray(sub._priorTranscript) && sub._priorTranscript.length > 0
            ? sub._priorTranscript
            : [];
        const mergedBase = priorPrefix.length > 0 ? [...priorPrefix, ...baseTranscript.slice(2)] : baseTranscript;
        if (mergedBase.length > 0) {
            sub._savedTranscript = mergedBase;
        }
        const pendingEntries = [];
        for (const st of sub.pendingSteers || []) {
            const txt = typeof st === "string" ? st : String(st?.text || "");
            if (txt.trim()) {
                pendingEntries.push({ role: "user", text: txt.slice(0, 12000), timestamp: st?.timestamp || Date.now(), pending: true, mode: "steer" });
            }
        }
        for (const fu of sub.pendingFollowUps || []) {
            const txt = typeof fu === "string" ? fu : String(fu?.text || "");
            if (txt.trim()) {
                pendingEntries.push({ role: "user", text: txt.slice(0, 12000), timestamp: fu?.timestamp || Date.now(), pending: true, mode: "followup" });
            }
        }
        const transcript = pendingEntries.length > 0 ? [...mergedBase, ...pendingEntries] : mergedBase;
        const output = filteredOutput(sub._savedLastOutput ?? sub.lastOutput);
        const detail = redactWhenEnabled({
            id: sub.id,
            name: sub.name || sub.id,
            role: sub.role || "worker",
            depth: sub.depth || 1,
            model: modelStr,
            thinkingLevel: sub.thinkingLevel || "low",
            status,
            turns: sub.turns || 0,
            maxTurns: sub.maxTurns || 60,
            toolCallsCount: sub.toolCallsCount || 0,
            recentTools: [...new Set(sub.recentTools || [])],
            heartbeat: formatSubagentHeartbeat(sub),
            retry: status === "running" ? sub.retry : undefined,
            task: String(sub.task || "").slice(0, 8000),
            callbackTruncated: output.length > PER_TASK_OUTPUT_CAP,
            storageTruncated: Boolean(sub.storageTruncated) || output.length > LOCAL_OUTPUT_CAP,
            error: sub.error || undefined,
            lastStopReason: sub.lastStopReason || undefined,
            usage: sub.usage || zeroUsage(),
            createdAt: sub.createdAt || Date.now(),
            updatedAt: status === "running" ? Date.now() : (sub.lastActiveAt || sub.updatedAt || Date.now()),
            elapsedMs: sub.activeDurationMs || 0,
            transcript,
        });
        detail.lastOutput = prefix(output, LOCAL_OUTPUT_CAP);
        // Keep local routing metadata intact; inspector payloads never expose it.
        detail.parentSessionFile = sub.parentSessionFile || "";
        detail.parentSessionKey = sub.parentSessionKey || "default";
        detail.cwd = sub.cwd || "";
        const agentFile = join(SUBAGENT_AGENTS_DIR, `${sub.id}.json`);
        const tmpAgent = `${agentFile}.tmp.${process.pid}`;
        // Large tool arguments must not push the final result beyond the API's
        // per-file read bound. Drop oldest transcript entries first.
        let json = JSON.stringify(detail);
        while (Buffer.byteLength(json) > SNAPSHOT_BYTES && detail.transcript.length) {
            detail.transcript = detail.transcript.slice(Math.ceil(detail.transcript.length / 2));
            json = JSON.stringify(detail);
        }
        if (Buffer.byteLength(json) > SNAPSHOT_BYTES) return;
        writeFileSync(tmpAgent, json, "utf8");
        renameSync(tmpAgent, agentFile);

        // Legacy UI hint only. Concurrent writers may lose entries here; all
        // lifecycle readers must reconstruct from agents/*.json instead.
        let idxData = { agents: [] };
        try {
            if (existsSync(SUBAGENT_INDEX_PATH)) {
                idxData = JSON.parse(readFileSync(SUBAGENT_INDEX_PATH, "utf8")) || { agents: [] };
            }
        } catch {
            idxData = { agents: [] };
        }
        const list = Array.isArray(idxData.agents) ? idxData.agents : [];
        const summary = {
            id: detail.id,
            name: detail.name,
            role: detail.role,
            depth: detail.depth,
            parentSessionFile: detail.parentSessionFile,
            parentSessionKey: detail.parentSessionKey,
            cwd: detail.cwd,
            model: detail.model,
            status: detail.status,
            turns: detail.turns,
            maxTurns: detail.maxTurns,
            toolCallsCount: detail.toolCallsCount,
            recentTools: detail.recentTools,
            heartbeat: detail.heartbeat,
            taskPreview: detail.task.replace(/\s+/g, " ").slice(0, 140),
            outputPreview: detail.lastOutput.replace(/\s+/g, " ").slice(0, 180),
            error: detail.error,
            createdAt: detail.createdAt,
            updatedAt: detail.updatedAt,
            elapsedMs: detail.elapsedMs,
        };
        const filtered = list.filter((item) => item && item.id !== detail.id);
        filtered.unshift(summary);
        idxData.agents = filtered.slice(0, 40);
        const tmpIdx = `${SUBAGENT_INDEX_PATH}.tmp.${process.pid}`;
        writeFileSync(tmpIdx, JSON.stringify(idxData, null, 2), "utf8");
        renameSync(tmpIdx, SUBAGENT_INDEX_PATH);
    } catch {}
}

export function closeSubagent(agentId, reason = "closed") {
    const sub = _activeSubagents.get(agentId);
    if (!sub) return false;
    _activeSubagents.delete(agentId);
    // Snapshot resume creates a NEW object; pending work on this one is canceled.
    sub.closed = true;
    sub.lifecycleGeneration = (sub.lifecycleGeneration || 0) + 1;
    sub.pendingSteers?.splice(0);
    sub.pendingFollowUps?.splice(0);
    if (sub.ttlTimer) {
        clearTimeout(sub.ttlTimer);
        sub.ttlTimer = null;
    }
    if (sub.abortController) {
        try {
            sub.abortController.abort(reason);
        } catch {}
        sub.abortController = null;
    }
    const settledStatus = ["completed", "error", "aborted"].includes(sub.status) ? sub.status : "closed";
    persistSubagentSnapshot(sub, settledStatus);
    // Retain only the bounded tool result, not the larger local copy.
    _recentClosedSnapshots.set(agentId, {
        id: sub.id,
        name: sub.name,
        role: sub.role,
        depth: sub.depth,
        parentSessionKey: sub.parentSessionKey,
        turns: sub.turns,
        toolCallsCount: sub.toolCallsCount,
        recentTools: [...new Set(sub.recentTools || [])],
        lastOutput: callbackOutput(filteredOutput(sub.lastOutput)),
        error: sub.error,
        closedReason: reason,
        closedAt: Date.now(),
    });
    while (_recentClosedSnapshots.size > MAX_CLOSED_SNAPSHOTS) {
        const oldestKey = _recentClosedSnapshots.keys().next().value;
        _recentClosedSnapshots.delete(oldestKey);
    }
    // Explicitly wipe conversation history array to release all memory immediately
    if (Array.isArray(sub.messages)) {
        sub.messages.length = 0;
    }
    sub.lastOutput = "";
    sub._savedLastOutput = undefined;
    sub.status = "closed";
    for (const waiter of sub.waiters || []) {
        try {
            waiter();
        } catch {}
    }
    if (sub.waiters) sub.waiters.length = 0;
    return true;
}

export function closeAllSubagents(reason = "session_cleanup") {
    const ids = [..._activeSubagents.keys()];
    for (const id of ids) {
        closeSubagent(id, reason);
    }
    return ids.length;
}

function armSubagentIdleTtl(sub) {
    if (sub.ttlTimer) {
        clearTimeout(sub.ttlTimer);
        sub.ttlTimer = null;
    }
    const { idleTtlMs } = loadSubagentSettings();
    if (idleTtlMs <= 0) {
        return; // 0 = manual close only
    }
    sub.ttlTimer = setTimeout(() => {
        if (isActiveSubagent(sub) && sub.status !== "running") {
            closeSubagent(sub.id, "idle_ttl_expired");
        }
    }, idleTtlMs);
    if (typeof sub.ttlTimer.unref === "function") {
        sub.ttlTimer.unref();
    }
}

function enforceSubagentPoolCap(sessionKey = "default") {
    const { maxAgents } = loadSubagentSettings();
    const forSession = () => [..._activeSubagents.values()].filter((s) => s.parentSessionKey === sessionKey);
    if (forSession().length < maxAgents) return;
    // First evict oldest completed/errored subagents belonging to this thread
    const idleList = forSession()
        .filter((s) => s.status !== "running")
        .sort((a, b) => a.updatedAt - b.updatedAt);
    while (forSession().length >= maxAgents && idleList.length > 0) {
        const victim = idleList.shift();
        closeSubagent(victim.id, "pool_cap_evicted");
    }
    if (forSession().length >= maxAgents) {
        throw new Error(
            `Active subagent limit for this thread reached (${maxAgents}). Call subagent_wait or subagent_close before spawning more.`
        );
    }
}

let _piApiRef = null;
const _localToolsMap = new Map();
let _cachedPiSdk = null;
const _builtinToolsByCwd = new Map();

async function ensurePiSdkLoaded() {
    if (_cachedPiSdk) return _cachedPiSdk;
    let streamSimpleFn = null;
    let createAllToolsFn = null;
    try {
        const aiMod = await import("@earendil-works/pi-ai");
        streamSimpleFn = aiMod?.streamSimple || null;
    } catch {}
    try {
        const caMod = await import("@earendil-works/pi-coding-agent");
        createAllToolsFn = caMod?.createAllTools || null;
    } catch {}
    if ((!streamSimpleFn || !createAllToolsFn) && process.argv[1]) {
        const cliDir = dirname(resolve(process.argv[1]));
        if (!createAllToolsFn) {
            for (const rel of ["index.js", "../index.js"]) {
                const cand = resolve(cliDir, rel);
                if (existsSync(cand)) {
                    try {
                        const caMod = await import(pathToFileURL(cand).href);
                        if (caMod?.createAllTools) {
                            createAllToolsFn = caMod.createAllTools;
                            break;
                        }
                    } catch {}
                }
            }
        }
        if (!streamSimpleFn) {
            for (const rel of [
                "../node_modules/@earendil-works/pi-ai/dist/index.js",
                "../../node_modules/@earendil-works/pi-ai/dist/index.js",
                "../../@earendil-works/pi-ai/dist/index.js",
                "../../pi-ai/dist/index.js",
            ]) {
                const cand = resolve(cliDir, rel);
                if (existsSync(cand)) {
                    try {
                        const aiMod = await import(pathToFileURL(cand).href);
                        if (aiMod?.streamSimple) {
                            streamSimpleFn = aiMod.streamSimple;
                            break;
                        }
                    } catch {}
                }
            }
        }
    }
    if (streamSimpleFn || createAllToolsFn) {
        _cachedPiSdk = { streamSimple: streamSimpleFn, createAllTools: createAllToolsFn };
    }
    return _cachedPiSdk;
}

async function ensurePiSdkLoadedIfNeeded(ctx) {
    if (
        typeof ctx?.modelRegistry?.streamSimple === "function" &&
        typeof ctx?.executeTool === "function" &&
        Array.isArray(ctx?.tools)
    ) {
        return;
    }
    await ensurePiSdkLoaded();
}

function getBuiltinToolsForCwdSync(cwd) {
    const key = String(cwd || process.cwd());
    if (_builtinToolsByCwd.has(key)) return _builtinToolsByCwd.get(key);
    if (typeof _cachedPiSdk?.createAllTools !== "function") return null;
    try {
        const tools = _cachedPiSdk.createAllTools(key);
        _builtinToolsByCwd.set(key, tools);
        return tools;
    } catch {
        return null;
    }
}

function discoverParentTools(ctx, cwd) {
    if (Array.isArray(ctx?.tools) && ctx.tools.length > 0) {
        return ctx.tools;
    }
    const merged = new Map();
    const allFromPi = _piApiRef?.getAllTools?.() || [];
    for (const t of allFromPi) {
        if (t?.name) merged.set(t.name, t);
    }
    const builtins = getBuiltinToolsForCwdSync(cwd);
    if (builtins && typeof builtins === "object") {
        for (const [name, tool] of Object.entries(builtins)) {
            if (!merged.has(name) && tool) {
                merged.set(name, {
                    name,
                    description: tool.description || "",
                    parameters: tool.parameters || { type: "object", properties: {} },
                });
            }
        }
    }
    for (const [name, def] of _localToolsMap.entries()) {
        if (!merged.has(name) && def) {
            merged.set(name, {
                name,
                description: def.description || "",
                parameters: def.parameters || { type: "object", properties: {} },
            });
        }
    }
    return [...merged.values()];
}

async function executeSubagentTool(tcName, tcId, tcArgs, sub, ctx, signal, onProgress) {
    const onUpdate = onProgress ? (update) => {
        const text = extractTextFromBlocks(update?.content);
        if (text) onProgress(text);
    } : undefined;
    if (typeof ctx?.executeTool === "function") {
        return await ctx.executeTool(tcName, tcArgs, { signal, onUpdate });
    }
    const t0 = Date.now();
    if (_localToolsMap.has(tcName)) {
        try {
            const res = await _localToolsMap.get(tcName).execute(tcId, tcArgs, signal, onUpdate, ctx);
            return { isError: Boolean(res?.isError), result: res, durationMs: Date.now() - t0 };
        } catch (err) {
            return {
                isError: true,
                durationMs: Date.now() - t0,
                result: { content: [{ type: "text", text: err instanceof Error ? err.message : String(err) }] },
            };
        }
    }
    await ensurePiSdkLoaded();
    const builtins = getBuiltinToolsForCwdSync(sub.cwd);
    if (builtins && builtins[tcName] && typeof builtins[tcName].execute === "function") {
        try {
            const res = await builtins[tcName].execute(tcId, tcArgs, signal);
            return { isError: Boolean(res?.isError), result: res, durationMs: Date.now() - t0 };
        } catch (err) {
            return {
                isError: true,
                durationMs: Date.now() - t0,
                result: { content: [{ type: "text", text: err instanceof Error ? err.message : String(err) }] },
            };
        }
    }
    return {
        isError: true,
        durationMs: Date.now() - t0,
        result: { content: [{ type: "text", text: `Tool '${tcName}' is not available in this subagent runtime.` }] },
    };
}

export function streamModelWithWatchdog(sub, ctx, parentAbortSignal, onProgress) {
    return withWorkerRequestScope(() => streamModelWithWatchdogImpl(sub, ctx, parentAbortSignal, onProgress));
}

async function streamModelWithWatchdogImpl(sub, ctx, parentAbortSignal, onProgress) {
    const streamAbort = new AbortController();
    const onParent = () => {
        try {
            streamAbort.abort(parentAbortSignal.reason || "parent_aborted");
        } catch {}
    };
    parentAbortSignal?.addEventListener("abort", onParent, { once: true });
    if (parentAbortSignal?.aborted) onParent();

    const generation = sub.lifecycleGeneration || 0;
    let lease, evStream, responseReport = {}, finalUsage;
    let finalMsg = null;
    let phase, streamStartedAt, lastOutputAt, lastWaitUpdateAt;
    let streamedText = "";
    let loopDetected = null;
    let stallTimeoutMs = 0;
    const outputBlocks = new Set();
    const assertNotAborted = () => {
        if (streamAbort.signal.aborted || !isActiveSubagent(sub, generation)) {
            throw Object.assign(new Error("Subagent was aborted"), { name: "AbortError" });
        }
    };

    const watchdog = setInterval(() => {
        if (!phase || phase === "terminal" || !isActiveSubagent(sub, generation) || streamAbort.signal.aborted) return;
        const now = performance.now();
        const timeout = lastOutputAt === undefined ? FIRST_STREAM_PROGRESS_TIMEOUT_MS : STREAM_STALL_TIMEOUT_MS;
        if (lease && now - (lastOutputAt ?? streamStartedAt) >= timeout) {
            stallTimeoutMs = timeout;
            streamAbort.abort("stream_stall_timeout");
            return;
        }
        if (now - lastWaitUpdateAt >= WAIT_HEARTBEAT_MS) {
            lastWaitUpdateAt = now;
            // Keep the outer tool informed, but do not touch stream idle time or
            // the inspector's last real progress (including persisted snapshots).
            const msg = `SUBAGENT_WAIT phase=${phase} agent=${sub.id}`;
            try { onProgress?.(msg); } catch {}
            for (const listener of streamWaitListeners.get(sub) || []) {
                if (streamAbort.signal.aborted || !isActiveSubagent(sub, generation)) break;
                try { listener(msg); } catch {}
            }
        }
    }, STREAM_WATCH_INTERVAL_MS);
    watchdog.unref?.();

    try {
        assertNotAborted();
        const registry = ctx?.modelRegistry;
        const registryStream = typeof registry?.streamSimple === "function";
        let physicalModel = sub.model, thinkingLevel = sub.thinkingLevel;
        if (physicalModel?.api === "pi-virtual") {
            const router = typeof registry?.resolveModel === "function" ? registry : registry?.runtime;
            if (typeof router?.resolveModel !== "function") throw new Error("Subagent virtual model routing unavailable");
            const route = await router.resolveModel(physicalModel, sub.messages, {
                reason: "direct", thinkingLevel: thinkingLevel || "off", signal: streamAbort.signal,
            });
            physicalModel = route.model;
            thinkingLevel = route.thinkingLevel;
            if (!physicalModel || physicalModel.api === "pi-virtual") throw new Error("Subagent routing requires a physical model");
        }
        // Route exactly once, then authenticate, admit and send that SAME physical
        // model. Worker request scope prevents registry/native double admission.
        const auth = (!registryStream || coordinatorEnabled())
            ? await registry?.getApiKeyAndHeaders?.(physicalModel) : undefined;
        if (auth?.ok === false) throw new Error("Subagent provider authentication failed");
        const requestModel = auth?.baseUrl ? { ...physicalModel, baseUrl: auth.baseUrl } : physicalModel;
        phase = "admission";
        lastWaitUpdateAt = performance.now();
        lease = await acquireRequestSlot({
            baseUrl: requestModel?.baseUrl,
            apiKey: credentialFromHeaders(auth?.headers) ?? auth?.apiKey ?? "",
            provider: requestModel?.provider, model: requestModel, purpose: "worker",
            signal: streamAbort.signal,
            estimatedTokens: estimateInputTokens({ systemPrompt: sub.systemPrompt, messages: sub.messages, tools: sub.toolDefs }),
        });
        assertNotAborted();
        phase = "stream";
        lastWaitUpdateAt = streamStartedAt = performance.now(); // Queue time is not provider inactivity.
        const settings = _piApiRef?.getSettings?.() || {};
        const retrySettings = executionResourceSettings();
        const transport = sub.transport || ctx?.transport || process.env.PIX_EXECUTION_TRANSPORT || settings.transport;
        const requestOptions = {
            signal: streamAbort.signal, sessionId: sub.sessionId,
            ...(auth?.apiKey ? { apiKey: auth.apiKey } : {}),
            ...(auth?.headers ? { headers: auth.headers } : {}),
            ...(auth?.env ? { env: auth.env } : {}),
            ...(transport ? { transport } : {}),
            // runSubagentTurn owns request retries; never stack SDK retry loops.
            maxRetries: 0, maxRetryDelayMs: retrySettings.capMs,
            ...(settings.providerRetry?.timeoutMs ? { timeoutMs: settings.providerRetry.timeoutMs } : {}),
            ...(settings.websocketConnectTimeoutMs ? { websocketConnectTimeoutMs: settings.websocketConnectTimeoutMs } : {}),
            onResponse: async response => {
                responseReport = { status: response.status, headers: response.headers };
                // Response headers are not proof that the producer has terminated.
                // The owner finally reports/releases after iterator/result completion.
            },
        };
        // Direct SDK fallback does not run the foreground's privacy extension.
        const safeContext = redactWhenEnabled({ messages: sub.messages, systemPrompt: sub.systemPrompt || "" });
        if (registryStream) {
            evStream = ctx.modelRegistry.streamSimple(
                requestModel,
                { messages: safeContext.messages },
                { ...requestOptions, reasoning: thinkingLevel === "off" ? undefined : thinkingLevel }
            );
        } else {
            const sdk = await ensurePiSdkLoaded();
            assertNotAborted();
            if (typeof sdk?.streamSimple !== "function") {
                throw new Error("Subagent runtime could not resolve @earendil-works/pi-ai streamSimple.");
            }
            const apiMessages = (safeContext.messages || []).filter((m) => m && m.role !== "system");
            const reasoningOpt = requestModel?.reasoning && thinkingLevel && thinkingLevel !== "off"
                ? thinkingLevel
                : undefined;
            evStream = sdk.streamSimple(
                requestModel,
                {
                    systemPrompt: safeContext.systemPrompt || "",
                    messages: apiMessages,
                    ...(Array.isArray(sub.toolDefs) && sub.toolDefs.length > 0 ? { tools: sub.toolDefs } : {}),
                },
                {
                    ...requestOptions,
                    ...(reasoningOpt ? { reasoning: reasoningOpt } : {}),
                }
            );
        }

        let lastSnapFlushAt = streamStartedAt;
        for await (const ev of evStream) {
            assertNotAborted();
            const meaningful = phase === "stream" && meaningfulStreamOutput(ev, outputBlocks);
            if (meaningful) {
                lastOutputAt = performance.now();
                sub.updatedAt = Date.now();
                if (sub.heartbeat) {
                    sub.heartbeat.lastBeatAt = sub.updatedAt;
                    sub.heartbeat.streamEvents = (sub.heartbeat.streamEvents || 0) + 1;
                    sub.heartbeat.stage = ev.type.startsWith("thinking_") ? "thinking" : "streaming";
                }
            }
            if (ev.type === "text_delta" && typeof ev.delta === "string") {
                streamedText += ev.delta;
                if (streamedText.length >= 140 && streamedText.length % 32 < ev.delta.length + 1) {
                    const check = detectTextRepetitionLoop(streamedText);
                    if (check.looped) {
                        loopDetected = check;
                        try {
                            streamAbort.abort("text_repetition_loop");
                        } catch {}
                        break;
                    }
                }
            } else if (ev.type === "done") {
                const reasons = [ev.message?.stopReason, ev.reason];
                const stopReason = reasons.includes("aborted") ? "aborted"
                    : reasons.includes("error") ? "error"
                    : reasons.includes("failed") ? "failed" : (ev.message?.stopReason || ev.reason);
                sub.lastStopReason = stopReason;
                if (stopReason === "error" || stopReason === "failed" || stopReason === "aborted") {
                    const failure = new Error(ev.message?.errorMessage || `Subagent model ${stopReason}`);
                    failure.stopReason = stopReason;
                    throw failure;
                }
                finalMsg = ev.message;
                finalUsage = finalMsg?.usage;
                if (finalMsg) {
                    // The final message is authoritative. Iterator/producer cleanup
                    // is not provider inactivity, and must not replay a valid turn.
                    phase = "terminal";
                    clearInterval(watchdog);
                    break;
                }
            } else if (ev.type === "error") {
                const failure = new Error(ev.error?.errorMessage || ev.error?.message || ev.message?.errorMessage || (typeof ev.error === "string" ? ev.error : "Subagent model stream error"));
                failure.stopReason = ev.error?.stopReason || "error";
                sub.lastStopReason = failure.stopReason;
                throw failure;
            }
            if (meaningful && lastOutputAt - lastSnapFlushAt >= 4000) {
                lastSnapFlushAt = lastOutputAt;
                persistSubagentSnapshot(sub, "running");
                onProgress?.(formatSubagentHeartbeat(sub));
            }
        }
        if (!loopDetected) assertNotAborted();
        return { finalMsg, loopDetected, stallDetected: false };
    } catch (err) {
        if (phase === "terminal" && !parentAbortSignal?.aborted && isActiveSubagent(sub, generation)) {
            // A failing iterator.return() cannot invalidate a valid done event.
            // The finally still waits on the producer's separate terminal promise.
            return { finalMsg, loopDetected: null, stallDetected: false };
        }
        // Preserve response metadata for Retry-After and permanent-error classification.
        if (err && typeof err === "object") {
            responseReport.status ??= err.status || err.statusCode || String(err.message || "").match(/\b(429|5\d\d)\b/)?.[1];
            responseReport.headers ??= err.headers;
            err.status ??= responseReport.status;
            err.headers ??= responseReport.headers;
        }
        if (loopDetected) {
            return { finalMsg: null, loopDetected, stallDetected: false };
        }
        if (stallTimeoutMs && !parentAbortSignal?.aborted && isActiveSubagent(sub, generation)) {
            return { finalMsg: null, loopDetected: null, stallDetected: true, stallTimeoutMs };
        }
        throw err;
    } finally {
        clearInterval(watchdog);
        // Breaking iteration does not stop an EventStream's producer. Cancel and
        // await its independent terminal promise before returning provider capacity.
        // Async-generator fallback paths have already awaited iterator.return().
        if (evStream?.result) {
            streamAbort.abort();
            try { await evStream.result(); } catch {}
        }
        // Release before any tool execution/approval and on every stream exit path.
        await lease?.release({
            ...responseReport,
            usage_tokens: finalUsage?.totalTokens ?? (finalUsage ? (finalUsage.input || 0) + (finalUsage.output || 0) : undefined),
        });
        parentAbortSignal?.removeEventListener("abort", onParent);
    }
}

function isActiveSubagent(sub, generation = sub.lifecycleGeneration || 0) {
    return !sub.closed && _activeSubagents.get(sub.id) === sub
        && (sub.lifecycleGeneration || 0) === generation;
}

async function runSubagentTurn(sub, ctx, parentSignal, onProgress) {
    const generation = sub.lifecycleGeneration || 0;
    const assertActive = () => {
        if (!isActiveSubagent(sub, generation)) throw new Error("Subagent was closed");
    };
    assertActive();
    const emitProgress = onProgress;
    onProgress = emitProgress ? (message) => {
        if (isActiveSubagent(sub, generation) && !parentSignal?.aborted) emitProgress(message);
    } : undefined;
    const turnWallStartMs = Date.now();
    sub.status = "running";
    setOutput(sub, "");
    sub.error = undefined;
    sub.lastStopReason = undefined;
    sub.updatedAt = turnWallStartMs;
    sub.lastActiveAt = turnWallStartMs;
    if (!sub.heartbeat) {
        sub.heartbeat = { stage: "starting", lastAction: "init", nextAction: "inference", lastBeatAt: Date.now(), streamEvents: 0, loopRecoveries: 0 };
    } else {
        sub.heartbeat.stage = "starting";
        sub.heartbeat.lastBeatAt = Date.now();
    }
    if (sub.ttlTimer) {
        clearTimeout(sub.ttlTimer);
        sub.ttlTimer = null;
    }

    const turnAbort = new AbortController();
    sub.abortController = turnAbort;
    const onParentAbort = () => {
        try {
            turnAbort.abort("parent_aborted");
        } catch {}
    };
    parentSignal?.addEventListener("abort", onParentAbort, { once: true });
    if (parentSignal?.aborted) onParentAbort();

    try {
        let turnsInRun = 0;
        let finalReply = "";
        let earlyStopRetried = false;
        let stallRetried = false;
        let textLoopRetried = false;
        let transientErrRetries = 0;

        onProgress?.(formatSubagentHeartbeat(sub));
        persistSubagentSnapshot(sub, "running");

        while (turnsInRun < sub.maxTurns) {
            assertActive();
            if (turnAbort.signal.aborted || parentSignal?.aborted) {
                throw new Error("Subagent was aborted");
            }
            turnsInRun++;
            sub.heartbeat.stage = "inference";
            sub.heartbeat.nextAction = `turn_${turnsInRun}`;

            let finalMsg = null;
            let loopDetected = null;
            let stallTimeoutMs = 0;
            try {
                const res = await streamModelWithWatchdog(sub, ctx, turnAbort.signal, onProgress);
                assertActive();
                if (turnAbort.signal.aborted) throw new Error("Subagent was aborted");
                finalMsg = res.finalMsg;
                loopDetected = res.loopDetected;
                stallTimeoutMs = res.stallTimeoutMs || 0;
            } catch (streamErr) {
                const errStr = String(streamErr?.message || streamErr || "");
                const errLow = errStr.toLowerCase();
                const isContentFilter = errLow.includes("content_filter") || errLow.includes("response incomplete");
                const maxAttempts = executionResourceSettings().maxAttempts;
                // Retry only the failed inference, before committing assistant/tool calls.
                // This retains WS 1006/chunk recovery, without replaying executed tools.
                if (isRetryableRequestError(streamErr) && transientErrRetries < maxAttempts - 1 && !turnAbort.signal.aborted && !parentSignal?.aborted) {
                    transientErrRetries++;
                    sub.heartbeat.loopRecoveries++;
                    turnsInRun--;
                    if (isContentFilter) {
                        sub.messages.push({
                            role: "user",
                            content: [{
                                type: "text",
                                text: "Your previous response was cut off by an upstream content filter (`Response incomplete: content_filter`). Continue immediately using concise, plain technical wording and avoid quoting raw hex/token blocks verbatim.",
                            }],
                            timestamp: Date.now(),
                        });
                    }
                    const delayMs = requestRetryDelay(streamErr, transientErrRetries);
                    const now = Date.now();
                    sub.retry = { attempt: transientErrRetries, maxRetries: maxAttempts - 1, nextAt: now + delayMs };
                    Object.assign(sub.heartbeat, { stage: "retrying", lastAction: "transient_error_retry", nextAction: "backoff", lastBeatAt: now });
                    try {
                        persistSubagentSnapshot(sub, "running");
                        onProgress?.(`[${sub.role}] Retrying (${transientErrRetries}/${maxAttempts - 1}) in ${Math.ceil(delayMs / 1000)}s...`);
                        await abortableDelay(delayMs, turnAbort.signal);
                        assertActive();
                    } finally {
                        delete sub.retry;
                        sub.heartbeat.stage = "inference";
                        sub.heartbeat.nextAction = `turn_${turnsInRun + 1}`;
                        sub.heartbeat.lastBeatAt = Date.now();
                        if (isActiveSubagent(sub, generation) && !turnAbort.signal.aborted) persistSubagentSnapshot(sub, "running");
                    }
                    continue;
                }
                throw streamErr;
            }

            transientErrRetries = 0;

            // 1. Handle silent stream stall (watchdog recovery)
            if (stallTimeoutMs) {
                if (!stallRetried) {
                    stallRetried = true;
                    sub.heartbeat.loopRecoveries++;
                    turnsInRun--;
                    persistSubagentSnapshot(sub, "running");
                    onProgress?.(`[${sub.role}] No meaningful stream output for ${stallTimeoutMs / 1000}s; auto-retrying turn...`);
                    continue;
                }
                throw new Error("Subagent model stream timed out due to prolonged inactivity (silent stall).");
            }

            // 2. Handle mid-stream degenerate text repetition loop
            let effectiveLoop = loopDetected;
            if (!effectiveLoop && finalMsg) {
                const candidateText = extractTextFromBlocks(finalMsg.content);
                const postCheck = detectTextRepetitionLoop(candidateText);
                if (postCheck.looped) effectiveLoop = postCheck;
            }
            if (effectiveLoop) {
                sub.heartbeat.loopRecoveries++;
                if (!textLoopRetried && turnsInRun < sub.maxTurns) {
                    textLoopRetried = true;
                    sub.messages.push({
                        role: "assistant",
                        content: [{ type: "text", text: effectiveLoop.dedupedText || "(aborted repetitive output)" }],
                        timestamp: Date.now(),
                    });
                    sub.messages.push({
                        role: "user",
                        content: [{
                            type: "text",
                            text: "LOOP_RECOVERY: Your response entered a repetitive text loop and was truncated. Do NOT repeat phrases; proceed directly to the next tool call or provide a concise final report.",
                        }],
                        timestamp: Date.now(),
                    });
                    onProgress?.(`[${sub.role}] Detected repetitive text loop; recovering automatically...`);
                    continue;
                }
                finalReply = effectiveLoop.dedupedText || finalReply;
                break;
            }

            if (!finalMsg) {
                throw new Error("Subagent stream ended without a message");
            }
            finalMsg.timestamp = Date.now();

            // Count only accepted inferences. Discarded attempts never replay tools or inflate the UI count.
            sub.turns++;
            sub.messages.push(finalMsg);
            addUsage(sub.usage, finalMsg.usage);

            const textPart = extractTextFromBlocks(finalMsg.content);
            if (textPart) {
                finalReply = textPart;
                setOutput(sub, textPart);
            }

            const toolCalls = (finalMsg.content || []).filter((b) => b && b.type === "toolCall");
            if (toolCalls.length === 0 || finalMsg.stopReason !== "toolUse") {
                if (sub.pendingSteers.length > 0) {
                    const steered = sub.pendingSteers
                        .splice(0, sub.pendingSteers.length)
                        .map((s) => (typeof s === "string" ? s : String(s?.text || "")))
                        .filter(Boolean)
                        .join("\n\n");
                    if (steered) {
                        setOutput(sub, "");
                        sub.messages.push({
                            role: "user",
                            content: [{ type: "text", text: steered }],
                            timestamp: Date.now(),
                        });
                        persistSubagentSnapshot(sub, "running");
                        continue;
                    }
                }
                // 3. Anti-Early-Stop Guard (Codex Teamwork completion contract)
                if (!earlyStopRetried && isProgressOnlyEarlyStop(textPart, turnsInRun)) {
                    earlyStopRetried = true;
                    sub.heartbeat.lastAction = "early_stop_nudge";
                    sub.messages.push({
                        role: "user",
                        content: [{
                            type: "text",
                            text: "CONTINUATION REQUIRED: You emitted a standalone progress/planning announcement without calling a tool or completing the final report. Resume immediately at the next required tool call or output the complete final report.",
                        }],
                        timestamp: Date.now(),
                    });
                    onProgress?.(`[${sub.role}] Nudge after progress-only response...`);
                    continue;
                }
                break;
            }

            for (const tc of toolCalls) {
                if (turnAbort.signal.aborted || parentSignal?.aborted) {
                    throw new Error("Subagent was aborted");
                }
                sub.toolCallsCount++;
                sub.recentTools.push(tc.name);
                if (sub.recentTools.length > 12) sub.recentTools.shift();
                sub.heartbeat.stage = `tool:${tc.name}`;
                sub.heartbeat.lastAction = tc.name;
                sub.heartbeat.lastBeatAt = Date.now();
                onProgress?.(`[${sub.role}] Turn ${sub.turns}: running ${tc.name}...`);

                // 4. Consecutive Identical Tool-Call Loop Guard
                if (!Array.isArray(sub.recentToolSigs)) sub.recentToolSigs = [];
                const loopCheck = detectToolCallLoop(sub.recentToolSigs, tc.name, tc.arguments || {});
                sub.recentToolSigs.push(loopCheck.signature);
                if (sub.recentToolSigs.length > 12) sub.recentToolSigs.shift();

                let outcome;
                if (loopCheck.isLoop) {
                    sub.heartbeat.loopRecoveries++;
                    outcome = {
                        isError: true,
                        result: {
                            content: [{
                                type: "text",
                                text: `LOOP_DETECTED: You have called '${tc.name}' with identical arguments 3 times in a row. Stop repeating this call; either use different arguments or synthesize your final report from the evidence already gathered.`,
                            }],
                        },
                    };
                } else if (SUBAGENT_TOOL_NAMES.has(tc.name)) {
                    const { maxDepth } = loadSubagentSettings();
                    if ((sub.depth || 1) >= maxDepth) {
                        outcome = {
                            isError: true,
                            result: {
                                content: [{ type: "text", text: `Error: Subagent max nesting depth (${maxDepth}) reached; cannot spawn deeper subagents.` }],
                            },
                        };
                    } else {
                        outcome = await executeSubagentTool(
                            tc.name,
                            tc.id,
                            { ...(tc.arguments || {}), _parentDepth: sub.depth || 1, _parentModel: sub.model },
                            sub,
                            ctx,
                            turnAbort.signal,
                            onProgress
                        );
                    }
                } else {
                    outcome = await executeSubagentTool(
                        tc.name,
                        tc.id,
                        tc.arguments || {},
                        sub,
                        ctx,
                        turnAbort.signal,
                        onProgress
                    );
                }
                assertActive();
                sub.heartbeat.lastBeatAt = Date.now();

                const resContent = Array.isArray(outcome?.result?.content) && outcome.result.content.length > 0
                    ? outcome.result.content
                    : [{ type: "text", text: "(no output)" }];

                sub.messages.push({
                    role: "toolResult",
                    toolCallId: tc.id,
                    toolName: tc.name,
                    content: redactWhenEnabled(resContent),
                    isError: Boolean(outcome?.isError || outcome?.result?.isError),
                    timestamp: Date.now(),
                    ...(outcome?.durationMs !== undefined ? { durationMs: outcome.durationMs } : {}),
                });
                persistSubagentSnapshot(sub, "running");

                // Emit Cooperative Heartbeat beacon every 3 tool calls
                if (sub.toolCallsCount % 3 === 0) {
                    sub.heartbeat.stage = "working";
                    sub.heartbeat.nextAction = "next_step";
                    onProgress?.(formatSubagentHeartbeat(sub));
                }

                // Apply any queued steering messages right after tool execution
                if (sub.pendingSteers.length > 0) {
                    const steered = sub.pendingSteers
                        .splice(0, sub.pendingSteers.length)
                        .map((s) => (typeof s === "string" ? s : String(s?.text || "")))
                        .filter(Boolean)
                        .join("\n\n");
                    if (steered) {
                        sub.messages.push({
                            role: "user",
                            content: [{ type: "text", text: steered }],
                            timestamp: Date.now(),
                        });
                        persistSubagentSnapshot(sub, "running");
                    }
                }
            }

            // 5. Graceful Wrap-Up when Max Turns is reached while still calling tools
            if (turnsInRun >= sub.maxTurns) {
                sub.heartbeat.stage = "wrapping_up";
                sub.messages.push({
                    role: "user",
                    content: [{
                        type: "text",
                        text: "MAX_TURNS_REACHED: You have reached the maximum tool-call turn budget for this run. Do NOT call any more tools; synthesize and return your complete final report now based on all evidence gathered so far.",
                    }],
                    timestamp: Date.now(),
                });
                const { finalMsg: wrapMsg } = await streamModelWithWatchdog(sub, ctx, turnAbort.signal, onProgress);
                assertActive();
                if (turnAbort.signal.aborted) throw new Error("Subagent was aborted");
                if (wrapMsg) {
                    sub.messages.push(wrapMsg);
                    addUsage(sub.usage, wrapMsg.usage);
                    const wrapText = extractTextFromBlocks(wrapMsg.content);
                    if (wrapText) {
                        finalReply = wrapText;
                        setOutput(sub, wrapText);
                    }
                }
            }
        }

        assertActive();
        setOutput(sub, finalReply);
        sub.status = "completed";
        sub.heartbeat.stage = "completed";
        sub.heartbeat.nextAction = "done";
        sub.error = undefined;
        const doneMs = Date.now();
        sub.activeDurationMs = (sub.activeDurationMs || 0) + Math.max(0, doneMs - turnWallStartMs);
        sub.lastActiveAt = doneMs;
        sub.updatedAt = doneMs;
        persistSubagentSnapshot(sub, "completed");
        armSubagentIdleTtl(sub);
        return sub.lastOutput;
    } catch (err) {
        if (!isActiveSubagent(sub, generation)) throw err;
        const msg = err instanceof Error ? err.message : String(err);
        sub.status = turnAbort.signal.aborted || err?.stopReason === "aborted" ? "aborted" : "error";
        sub.error = msg;
        const errMs = Date.now();
        sub.activeDurationMs = (sub.activeDurationMs || 0) + Math.max(0, errMs - turnWallStartMs);
        sub.lastActiveAt = errMs;
        sub.updatedAt = errMs;
        persistSubagentSnapshot(sub, sub.status);
        armSubagentIdleTtl(sub);
        throw err;
    } finally {
        parentSignal?.removeEventListener("abort", onParentAbort);
        if (sub.abortController === turnAbort) sub.abortController = null;
        for (const w of sub.waiters || []) {
            try {
                w();
            } catch {}
        }
        if (sub.waiters) sub.waiters.length = 0;
    }
}

function createInProcessSubagentState(ctx, spec) {
    const settings = loadSubagentSettings();
    if (!settings.enabled) {
        throw new Error("Subagents are currently disabled in Pix Advanced settings.");
    }
    const depth = Math.max(1, Number(spec._parentDepth || 0) + 1);
    if (depth > settings.maxDepth) {
        throw new Error(`Subagent nesting depth (${depth}) exceeds configured max depth (${settings.maxDepth}).`);
    }
    const roleCfg = resolveRoleConfig(spec.role || spec.agent || "worker", ctx?.cwd, spec.system_prompt);
    const strictModel = Boolean(spec.model && !spec._resumedFromSnapshot);
    const model = resolveSubagentModel(ctx, spec.model, roleCfg, strictModel, spec._parentModel || null);
    if (!model) {
        throw new Error("No active model available for subagent execution.");
    }
    const effectiveCwd = String(ctx?.cwd || process.cwd());
    const parentTools = discoverParentTools(ctx, effectiveCwd);
    const allowedTools = selectSubagentTools(parentTools, roleCfg, spec.tools, depth, settings.maxDepth);
    const toolDefs = allowedTools.map((t) => ({
        name: t.name,
        description: t.description || "",
        parameters: t.parameters || { type: "object", properties: {} },
    }));
    const id = spec.id || `sub_${_nextSubagentSeq++}_${Math.random().toString(36).slice(2, 7)}`;
    const thinkingLevel = spec.thinking_level || roleCfg.defaultThinking || ctx?.thinkingLevel || "low";
    const maxTurns = boundedSubagentTurns(spec.max_turns, settings);
    const parentSessionKey = getSessionKey(ctx);
    let parentSessionFile = "";
    try {
        parentSessionFile = String(ctx?.sessionManager?.getSessionFile?.() || "");
    } catch {}
    const forkedCtx = buildForkedContextBlock(ctx, spec.fork_turns ?? spec.fork_context);
    const taskBody = String(spec.task || spec.prompt || "").trim();
    const initialUserText = forkedCtx ? `${forkedCtx}\n\n${taskBody}` : taskBody;

    const nestedPolicy = depth < settings.maxDepth ? loadUserSubagentPolicy(effectiveCwd) : "";
    const sysPromptParts = [
        roleCfg.systemPrompt,
        SUBAGENT_COMPLETION_CONTRACT,
    ];
    if (nestedPolicy) {
        sysPromptParts.push(nestedPolicy);
    }
    sysPromptParts.push(`Working directory: ${ctx?.cwd || process.cwd()}`);
    const sysPrompt = sysPromptParts.join("\n\n");

    const messages = [
        {
            role: "system",
            content: sysPrompt,
            toolsAdded: toolDefs,
            timestamp: Date.now(),
        },
        {
            role: "user",
            content: [{ type: "text", text: initialUserText }],
            timestamp: Date.now(),
        },
    ];

    const state = {
        id,
        name: String(spec.name || `${roleCfg.name}-${id.slice(0, 8)}`),
        role: roleCfg.name,
        depth,
        parentSessionKey,
        parentSessionFile,
        cwd: String(ctx?.cwd || process.cwd()),
        task: taskBody,
        model,
        thinkingLevel,
        maxTurns,
        sessionId: `pix-subagent-${id}`,
        systemPrompt: sysPrompt,
        toolDefs,
        messages,
        pendingSteers: [],
        pendingFollowUps: [],
        closed: false,
        lifecycleGeneration: 0,
        status: "idle",
        turns: 0,
        toolCallsCount: 0,
        recentTools: [],
        recentToolSigs: [],
        heartbeat: {
            stage: "idle",
            lastAction: "created",
            nextAction: "start",
            lastBeatAt: Date.now(),
            streamEvents: 0,
            loopRecoveries: 0,
        },
        lastOutput: "",
        error: undefined,
        usage: zeroUsage(),
        createdAt: Date.now(),
        updatedAt: Date.now(),
        abortController: null,
        runPromise: null,
        waiters: [],
        ttlTimer: null,
    };
    persistSubagentSnapshot(state, "idle");
    return state;
}

async function runEphemeralTask(ctx, spec, signal, onProgress) {
    await ensurePiSdkLoadedIfNeeded(ctx);
    const keepAlive = Boolean(spec.keep_alive);
    if (keepAlive) {
        enforceSubagentPoolCap(getSessionKey(ctx));
    }
    const sub = createInProcessSubagentState(ctx, spec);
    // One-shot workers also need active identity during execution; otherwise
    // lifecycle guards reject them before their very first inference.
    _activeSubagents.set(sub.id, sub);
    const wrappedProgress = onProgress ? (p) => onProgress(`[${sub.id}] ${p}`) : undefined;
    try {
        const reply = await runSubagentTurn(sub, ctx, signal, wrappedProgress);
        return {
            ok: true,
            agent_id: sub.id,
            ...(keepAlive ? { kept_alive: true } : {}),
            role: sub.role,
            depth: sub.depth,
            model: `${sub.model.provider}/${sub.model.id}`,
            turns: sub.turns,
            tool_calls: sub.toolCallsCount,
            tools_used: [...new Set(sub.recentTools)],
            output: reply,
            usage: sub.usage,
        };
    } catch (err) {
        return {
            ok: false,
            agent_id: sub.id,
            ...(keepAlive ? { kept_alive: true } : {}),
            role: sub.role,
            depth: sub.depth,
            model: `${sub.model.provider}/${sub.model.id}`,
            turns: sub.turns,
            tool_calls: sub.toolCallsCount,
            tools_used: [...new Set(sub.recentTools)],
            error: err instanceof Error ? err.message : String(err),
            output: sub.lastOutput || "",
            usage: sub.usage,
        };
    } finally {
        if (!keepAlive && isActiveSubagent(sub)) {
            // Remove only this object, never an explicitly resumed replacement.
            closeSubagent(sub.id, "ephemeral_complete");
        }
    }
}

export default function (pi) {
    _piApiRef = pi;
    const registerSubagentTool = (def) => {
        _localToolsMap.set(def.name, def);
        pi.registerTool(def);
    };

    // Ultra is a local delegation preset, not a provider wire effort.
    pi.on("before_agent_start", (event, ctx) => {
        const sections = event.systemPromptOptions?.sections;
        if (!sections) return;
        if (pi.getThinkingLevel?.() === "ultra" && isCodexGptReasoningModel(ctx?.model)
            && pi.getActiveTools?.().includes("subagent_run")) {
            sections.pix_codex_ultra = "Ultra mode: proactively use subagent_run for independent research, "
                + "implementation, or verification when delegation materially helps. Keep overall decisions and "
                + "integration in the main thread. Handle small or tightly coupled tasks directly.";
        } else {
            delete sections.pix_codex_ultra;
        }
    });

    // Only clean up all subagents when the actual Node.js process shuts down.
    // Do NOT wipe subagents on `session_before_switch` so that clicking another thread in Pix
    // to inspect it and clicking back preserves the thread's spawned subagents!
    pi.on("session_shutdown", () => {
        closeAllSubagents("session_shutdown");
    });

    // Cascade-abort running background subagents for this thread when the user aborts the parent run.
    pi.on("agent_end", (event, ctx) => {
        const msgs = Array.isArray(event?.messages) ? event.messages : [];
        const wasAborted = msgs.some((m) => m?.role === "assistant" && m?.stopReason === "aborted");
        if (!wasAborted) return;
        const sk = getSessionKey(ctx);
        for (const [id, sub] of [..._activeSubagents.entries()]) {
            if (sub.parentSessionKey === sk && sub.status === "running") {
                closeSubagent(id, "parent_aborted");
            }
        }
    });

    // -------------------------------------------------------------------------
    // 1. subagent_run: DeepSeek-style Ephemeral One-Shot / Parallel / Chain Tool
    // -------------------------------------------------------------------------
    registerSubagentTool({
        name: "subagent_run",
        label: "Subagent Run",
        description:
            "Run one or more specialized in-process subagents (roles: 'explorer'/'scout', 'planner', 'reviewer', 'worker') " +
            "with isolated context windows while sharing 100% of the parent's connected MCP servers and tools. " +
            "Automatically frees all subagent context memory immediately upon completion (zero RAM or session file leak). " +
            "Supports 3 modes: (1) Single task `{ role, task }`, (2) Parallel fan-out `{ tasks: [...] }`, " +
            "(3) Sequential pipeline `{ chain: [{ role, task: '... {previous} ...' }] }`. " +
            "Multi-result replies share an output budget; use Subagent Inspector for the saved output of each agent.",
        parameters: {
            type: "object",
            properties: {
                role: {
                    type: "string",
                    description: "Subagent role for single mode: 'explorer' (fast read-only recon), 'planner', 'reviewer', or 'worker' (full tools). Default: 'explorer'.",
                },
                task: {
                    type: "string",
                    description: "Task instructions for single subagent mode.",
                },
                tools: {
                    type: "array",
                    items: { type: "string" },
                    description: "Optional explicit list of tool names or prefixes (e.g. ['read', 'mcp__codegraph']) to grant.",
                },
                model: {
                    type: "string",
                    description: "Optional model override (provider/model_id). Omit to inherit the parent model unless user instructions specify a model policy.",
                },
                thinking_level: {
                    type: "string",
                    enum: ["minimal", "low", "medium", "high", "xhigh"],
                    description: "Optional reasoning depth override.",
                },
                max_turns: {
                    type: "integer",
                    description: "Max tool-use turns per subagent (default 16).",
                },
                keep_alive: {
                    type: "boolean",
                    default: false,
                    description: "If true, keeps the subagent alive in memory and returns `agent_id` so you can ask follow-up questions via `subagent_send` and later close it via `subagent_close`. Default false (auto-deletes immediately on return).",
                },
                tasks: {
                    type: "array",
                    description: "Parallel mode: array of subagent tasks to execute concurrently (max 8).",
                    items: {
                        type: "object",
                        properties: {
                            role: { type: "string" },
                            name: { type: "string" },
                            task: { type: "string" },
                            tools: { type: "array", items: { type: "string" } },
                            model: { type: "string" },
                            thinking_level: { type: "string" },
                            max_turns: { type: "integer" },
                        },
                        required: ["task"],
                    },
                },
                chain: {
                    type: "array",
                    description: "Sequential chain mode: array of steps where `{previous}` in `task` is replaced with the prior step's output.",
                    items: {
                        type: "object",
                        properties: {
                            role: { type: "string" },
                            task: { type: "string" },
                            tools: { type: "array", items: { type: "string" } },
                            model: { type: "string" },
                            thinking_level: { type: "string" },
                            max_turns: { type: "integer" },
                        },
                        required: ["task"],
                    },
                },
                max_concurrency: {
                    type: "integer",
                    description: "Max concurrent tasks in parallel mode (default 4).",
                },
            },
        },
        reachesTools: () => "all",
        async execute(_toolCallId, params, signal, onUpdate, ctx) {
            if (!loadSubagentSettings().enabled) {
                throw new Error("Subagents are currently disabled in Pix Advanced settings.");
            }
            const totalUsage = zeroUsage();
            const emitProgress = (msg) => {
                onUpdate?.({
                    content: [{ type: "text", text: msg }],
                    details: undefined,
                });
            };

            // Mode A: Sequential Chain
            if (Array.isArray(params?.chain) && params.chain.length > 0) {
                const steps = [];
                let prevOutput = "";
                for (let i = 0; i < params.chain.length; i++) {
                    const stepSpec = params.chain[i];
                    const expandedTask = String(stepSpec.task || "").replace(/\{previous\}/g, prevOutput);
                    emitProgress(`Chain step ${i + 1}/${params.chain.length} (${stepSpec.role || "worker"})...`);
                    const res = await runEphemeralTask(
                        ctx,
                        {
                            role: stepSpec.role || "worker",
                            task: expandedTask,
                            tools: stepSpec.tools ?? params.tools,
                            model: stepSpec.model ?? params.model,
                            thinking_level: stepSpec.thinking_level ?? params.thinking_level,
                            max_turns: stepSpec.max_turns ?? params.max_turns,
                            _parentDepth: params?._parentDepth,
                            _parentModel: params?._parentModel,
                        },
                        signal,
                        emitProgress
                    );
                    addUsage(totalUsage, res.usage);
                    const { usage: _u, ...cleanRes } = res;
                    steps.push({ step: i + 1, ...cleanRes });
                    if (!res.ok) {
                        boundAggregateOutputs(steps);
                        return {
                            content: [{ type: "text", text: JSON.stringify({ ok: false, mode: "chain", failed_step: i + 1, steps }, null, 2) }],
                            details: undefined,
                            usage: totalUsage,
                            isError: true,
                        };
                    }
                    prevOutput = res.output;
                }
                boundAggregateOutputs(steps);
                const { output: finalOutput, ...lastStep } = steps.at(-1);
                steps[steps.length - 1] = { ...lastStep, output_in: "final_output" };
                return {
                    content: [{ type: "text", text: JSON.stringify({ ok: true, mode: "chain", final_output: finalOutput, steps }, null, 2) }],
                    details: undefined,
                    usage: totalUsage,
                };
            }

            // Mode B: Parallel Fan-Out
            if (Array.isArray(params?.tasks) && params.tasks.length > 0) {
                if (params.tasks.length > MAX_PARALLEL_TASKS) {
                    throw new Error(`Too many parallel tasks (${params.tasks.length}); max is ${MAX_PARALLEL_TASKS}.`);
                }
                const concurrency = Math.max(1, Math.min(MAX_PARALLEL_TASKS, Number(params.max_concurrency || DEFAULT_MAX_CONCURRENCY)));
                const results = new Array(params.tasks.length);
                let nextIdx = 0;
                let completed = 0;
                const totalTasks = params.tasks.length;
                const latestTaskMsg = new Array(totalTasks).fill("starting...");

                const formatParallelBanner = (focusIdx) => {
                    const activeSummaries = [];
                    const spawnedIds = [];
                    for (let i = 0; i < totalTasks; i++) {
                        const mId = String(latestTaskMsg[i] || "").match(/\bsub_\d+_[a-z0-9]+\b/);
                        if (mId && !spawnedIds.includes(mId[0])) spawnedIds.push(mId[0]);
                        if (!results[i]) {
                            activeSummaries.push(`#${i + 1}: ${latestTaskMsg[i]}`);
                        }
                    }
                    const tail = activeSummaries.length > 0
                        ? activeSummaries.join(" | ")
                        : `Task #${focusIdx + 1} ${results[focusIdx]?.ok ? "finished" : "failed"} (${spawnedIds.join(", ")})`;
                    const failed = results.filter((r) => r && !r.ok).length;
                    return `Parallel [${completed}/${totalTasks} done${failed ? `, ${failed} failed` : ""}] ${tail}`;
                };

                const workers = Array.from({ length: Math.min(concurrency, totalTasks) }, async () => {
                    while (true) {
                        const idx = nextIdx++;
                        if (idx >= totalTasks) break;
                        const tSpec = params.tasks[idx];
                        const res = await runEphemeralTask(
                            ctx,
                            {
                                role: tSpec.role || params.role || "explorer",
                                name: tSpec.name,
                                task: tSpec.task,
                                tools: tSpec.tools ?? params.tools,
                                model: tSpec.model ?? params.model,
                                thinking_level: tSpec.thinking_level ?? params.thinking_level,
                                max_turns: tSpec.max_turns ?? params.max_turns,
                                _parentDepth: params?._parentDepth,
                                _parentModel: params?._parentModel,
                            },
                            signal,
                            (p) => {
                                latestTaskMsg[idx] = p;
                                emitProgress(formatParallelBanner(idx));
                            }
                        );
                        completed++;
                        addUsage(totalUsage, res.usage);
                        const { usage: _u, ...cleanRes } = res;
                        results[idx] = { task_index: idx + 1, ...cleanRes };
                        latestTaskMsg[idx] = `[${res.agent_id || "done"}] ${res.ok ? "✓ completed" : "failed"}`;
                        emitProgress(formatParallelBanner(idx));
                    }
                });

                await Promise.all(workers);
                const allOk = results.every((r) => r?.ok);
                boundAggregateOutputs(results);
                return {
                    content: [{ type: "text", text: JSON.stringify({ ok: allOk, mode: "parallel", count: results.length, results }, null, 2) }],
                    details: undefined,
                    usage: totalUsage,
                    isError: !allOk,
                };
            }

            // Mode C: Single Ephemeral Task
            const singleTask = String(params?.task || "").trim();
            if (!singleTask) {
                throw new Error("Provide `task` (single mode), `tasks` (parallel mode), or `chain` (sequential mode).");
            }
            const res = await runEphemeralTask(
                ctx,
                {
                    role: params.role || "explorer",
                    task: singleTask,
                    tools: params.tools,
                    model: params.model,
                    thinking_level: params.thinking_level,
                    max_turns: params.max_turns,
                    keep_alive: params.keep_alive,
                    _parentDepth: params?._parentDepth,
                    _parentModel: params?._parentModel,
                },
                signal,
                emitProgress
            );
            addUsage(totalUsage, res.usage);
            const { usage: _u, ...cleanRes } = res;
            return {
                content: [{ type: "text", text: JSON.stringify(cleanRes, null, 2) }],
                details: undefined,
                usage: totalUsage,
                isError: !res.ok,
            };
        },
    });

    // -------------------------------------------------------------------------
    // 2. subagent_spawn: Codex-style Interactive / Background Subagent Spawn
    // -------------------------------------------------------------------------
    registerSubagentTool({
        name: "subagent_spawn",
        label: "Subagent Spawn",
        description:
            "Spawn a stateful in-process subagent (reusing parent's MCP connections with zero extra OS processes) " +
            "that can run in the background while you do other work, or be interacted with across multiple turns via " +
            "`subagent_send`, `subagent_wait`, and `subagent_close`.",
        parameters: {
            type: "object",
            properties: {
                role: {
                    type: "string",
                    description: "Subagent role: 'explorer', 'planner', 'reviewer', or 'worker'. Default: 'worker'.",
                },
                task: {
                    type: "string",
                    description: "Initial task or prompt for the subagent.",
                },
                name: {
                    type: "string",
                    description: "Optional human-readable nickname for this subagent.",
                },
                tools: {
                    type: "array",
                    items: { type: "string" },
                    description: "Optional tool name/prefix allowlist.",
                },
                model: {
                    type: "string",
                    description: "Optional model override (provider/model_id). Omit to inherit the parent model unless user instructions specify a model policy.",
                },
                thinking_level: {
                    type: "string",
                    enum: ["minimal", "low", "medium", "high", "xhigh"],
                },
                max_turns: {
                    type: "integer",
                    description: "Max tool-call turns per run (default 60; pass 0 for unlimited loop-guarded turns).",
                },
                fork_turns: {
                    type: "integer",
                    default: 0,
                    description: "Number of recent parent conversation turns to inherit as context (0 = fresh isolated context, 1..20 = inherit last N turns).",
                },
                fork_context: {
                    type: "boolean",
                    default: false,
                    description: "If true, inherits recent parent conversation turns as context (equivalent to fork_turns: 6).",
                },
                run_in_background: {
                    type: "boolean",
                    default: true,
                    description: "If true (default), starts running in background and returns agent_id immediately; call subagent_wait to collect results.",
                },
                auto_close: {
                    type: "boolean",
                    default: false,
                    description: "If true and run_in_background is false, automatically closes and frees the subagent right after returning.",
                },
            },
            required: ["task"],
        },
        reachesTools: () => "all",
        async execute(_toolCallId, params, signal, onUpdate, ctx) {
            if (!loadSubagentSettings().enabled) {
                throw new Error("Subagents are currently disabled in Pix Advanced settings.");
            }
            await ensurePiSdkLoadedIfNeeded(ctx);
            enforceSubagentPoolCap(getSessionKey(ctx));
            const sub = createInProcessSubagentState(ctx, {
                role: params.role || "worker",
                task: params.task,
                name: params.name,
                tools: params.tools,
                model: params.model,
                thinking_level: params.thinking_level,
                max_turns: params.max_turns,
                fork_turns: params.fork_turns,
                fork_context: params.fork_context,
                _parentDepth: params?._parentDepth,
                _parentModel: params?._parentModel,
            });
            _activeSubagents.set(sub.id, sub);

            const runInBg = params.run_in_background !== false;
            const p = runSubagentTurn(sub, ctx, runInBg ? undefined : signal, (msg) => {
                if (!runInBg) {
                    onUpdate?.({ content: [{ type: "text", text: msg }], details: undefined });
                }
            }).catch(() => {});
            sub.runPromise = p;

            if (runInBg) {
                return {
                    content: [{
                        type: "text",
                        text: JSON.stringify({
                            ok: true,
                            agent_id: sub.id,
                            name: sub.name,
                            role: sub.role,
                            model: sub.model ? `${sub.model.provider}/${sub.model.id}` : "default",
                            status: sub.status,
                            active_subagents: _activeSubagents.size,
                            note:
                                "Subagent is working in the background. DO NOT sleep or poll in a bash loop; " +
                                "work on non-overlapping tasks and call `subagent_wait` to collect its result " +
                                "(kept alive by default for follow-ups via `subagent_send`; call `subagent_close` when done).",
                        }, null, 2),
                    }],
                    details: undefined,
                };
            }

            await p;
            const snapshotUsage = { ...sub.usage, cost: { ...sub.usage.cost } };
            const payload = {
                ok: sub.status === "completed",
                agent_id: sub.id,
                name: sub.name,
                role: sub.role,
                status: sub.status,
                turns: sub.turns,
                tool_calls: sub.toolCallsCount,
                tools_used: [...new Set(sub.recentTools)],
                output: sub.lastOutput,
                error: sub.error,
                closed: false,
            };
            if (params.auto_close && isActiveSubagent(sub)) {
                closeSubagent(sub.id, "auto_close");
                payload.closed = true;
            }
            return {
                content: [{ type: "text", text: JSON.stringify(payload, null, 2) }],
                details: undefined,
                usage: snapshotUsage,
                isError: !payload.ok,
            };
        },
    });

    // -------------------------------------------------------------------------
    // 3. subagent_send: Follow-Up or Live Steer to a Spawned Subagent
    // -------------------------------------------------------------------------
    registerSubagentTool({
        name: "subagent_send",
        label: "Subagent Send",
        description:
            "Send a follow-up prompt or live 'steer' instruction to an existing spawned subagent (`agent_id`).",
        parameters: {
            type: "object",
            properties: {
                agent_id: { type: "string", description: "Target subagent ID from subagent_spawn." },
                message: { type: "string", description: "Follow-up instruction or steer message." },
                mode: {
                    type: "string",
                    enum: ["send", "steer"],
                    default: "send",
                    description: "'steer' injects into an active run; 'send' starts a new turn once idle.",
                },
                wait: {
                    type: "boolean",
                    default: true,
                    description: "Wait for the turn to complete and return the subagent's reply.",
                },
                auto_close: {
                    type: "boolean",
                    default: false,
                    description: "Close and free the subagent after this turn completes.",
                },
            },
            required: ["agent_id", "message"],
        },
        reachesTools: () => "all",
        async execute(_toolCallId, params, signal, onUpdate, ctx) {
            if (!loadSubagentSettings().enabled) {
                throw new Error("Subagents are currently disabled in Pix Advanced settings.");
            }
            await ensurePiSdkLoadedIfNeeded(ctx);
            const targetId = String(params.agent_id || "").trim();
            // MCP's sa-* inspector snapshots cannot be resumed as JS workers.
            if (!/^sub_[a-zA-Z0-9_-]{1,128}$/.test(targetId)) {
                throw new Error("Invalid subagent ID");
            }
            let sub = _activeSubagents.get(targetId);
            if (sub && !belongsToSession(sub, ctx)) throw new Error(`Subagent not found in this session: ${targetId}`);
            if (!sub) {
                let snap = _recentClosedSnapshots.get(targetId);
                let originalTask = "";
                let diskTranscript = null;
                const diskPath = join(SUBAGENT_AGENTS_DIR, `${targetId}.json`);
                if (existsSync(diskPath)) {
                    try {
                        const d = JSON.parse(readFileSync(diskPath, "utf8"));
                        if (d.id !== targetId || !belongsToSession(d, ctx)) {
                            throw new Error("Snapshot belongs to another session");
                        }
                        originalTask = d.task || "";
                        if (Array.isArray(d.transcript) && d.transcript.length > 0) {
                            diskTranscript = d.transcript.filter((e) => e && !e.pending);
                        }
                        if (!snap) {
                            snap = {
                                id: d.id || targetId,
                                name: d.name || targetId,
                                role: d.role || "worker",
                                depth: d.depth || 1,
                                parentSessionKey: d.parentSessionKey,
                                parentSessionFile: d.parentSessionFile,
                                model: d.model,
                                thinkingLevel: d.thinkingLevel,
                                lastOutput: callbackOutput(filteredOutput(d.lastOutput)),
                            };
                        }
                    } catch {}
                }
                if (!snap || !belongsToSession(snap, ctx)) {
                    throw new Error(`Subagent not found in this session: ${targetId}`);
                }
                // Transparently resume closed/TTL-evicted or post-restart subagent from its snapshot
                enforceSubagentPoolCap(getSessionKey(ctx));
                sub = createInProcessSubagentState(ctx, {
                    id: snap.id,
                    name: snap.name,
                    role: snap.role,
                    model: snap.model,
                    thinking_level: snap.thinkingLevel,
                    task: originalTask || "Resume the previous subagent task.",
                    _parentDepth: Math.max(0, (snap.depth || 1) - 1),
                    _resumedFromSnapshot: true,
                });
                if (diskTranscript && diskTranscript.length > 0) {
                    sub._priorTranscript = diskTranscript;
                }
                // The assistant seed is the only model copy of the prior conclusion.
                // The inspector merges the saved transcript instead of these two seed messages.
                sub.messages.push({
                    role: "assistant",
                    content: [{ type: "text", text: snap.lastOutput || "(ready for follow-up)" }],
                    timestamp: Date.now(),
                });
                _activeSubagents.set(sub.id, sub);
                _recentClosedSnapshots.delete(targetId);
            }
            const msg = String(params.message || "").trim();
            if (!msg) {
                throw new Error("Message cannot be empty.");
            }

            const generation = sub.lifecycleGeneration || 0;
            const assertSendActive = () => {
                if (!isActiveSubagent(sub, generation)) throw new Error("Subagent was closed");
            };
            const awaitExistingRun = async () => {
                const listeners = streamWaitListeners.get(sub) || new Set();
                const listener = (text) => {
                    if (!signal?.aborted) onUpdate?.({ content: [{ type: "text", text }], details: undefined });
                };
                listeners.add(listener);
                streamWaitListeners.set(sub, listeners);
                try {
                    await sub.runPromise;
                } finally {
                    listeners.delete(listener);
                    if (!listeners.size) streamWaitListeners.delete(sub);
                }
                assertSendActive();
                if (signal?.aborted) throw new Error("Subagent was aborted");
            };
            const drainQueuedFollowUps = () => {
                assertSendActive();
                if (!Array.isArray(sub.pendingFollowUps) || sub.pendingFollowUps.length === 0) return null;
                const items = sub.pendingFollowUps.splice(0, sub.pendingFollowUps.length);
                for (const it of items) {
                    const t = typeof it === "string" ? it : String(it?.text || "");
                    if (t.trim()) {
                        sub.messages.push({
                            role: "user",
                            content: [{ type: "text", text: t }],
                            timestamp: it?.timestamp || Date.now(),
                        });
                    }
                }
                return items;
            };

            if (sub.status === "running") {
                if (params.mode === "steer") {
                    sub.pendingSteers.push({ text: msg, timestamp: Date.now() });
                    persistSubagentSnapshot(sub, "running");
                    if (params.wait === false) {
                        return {
                            content: [{ type: "text", text: JSON.stringify({ ok: true, agent_id: sub.id, status: "steered" }, null, 2) }],
                            details: undefined,
                        };
                    }
                    await awaitExistingRun();
                    // Safety fallback if the run settled right as steer arrived before being drained
                    if (sub.pendingSteers.length > 0 && sub.status !== "running") {
                        const leftover = sub.pendingSteers
                            .splice(0, sub.pendingSteers.length)
                            .map((s) => (typeof s === "string" ? s : String(s?.text || "")))
                            .filter(Boolean)
                            .join("\n\n");
                        if (leftover) {
                            sub.messages.push({ role: "user", content: [{ type: "text", text: leftover }], timestamp: Date.now() });
                            const p2 = runSubagentTurn(sub, ctx, signal, (prog) => {
                                onUpdate?.({ content: [{ type: "text", text: prog }], details: undefined });
                            }).catch(() => {});
                            sub.runPromise = p2;
                            await p2;
                        }
                    }
                } else {
                    sub.pendingFollowUps.push({ text: msg, timestamp: Date.now() });
                    persistSubagentSnapshot(sub, "running");
                    if (params.wait === false) {
                        const prevPromise = Promise.resolve(sub.runPromise).catch(() => {});
                        const chained = prevPromise.then(async () => {
                            if (!isActiveSubagent(sub, generation)) return;
                            if (!drainQueuedFollowUps()) return;
                            await runSubagentTurn(sub, ctx, undefined, undefined).catch(() => {});
                            if (params.auto_close && isActiveSubagent(sub, generation) && sub.pendingFollowUps.length === 0) {
                                closeSubagent(sub.id, "auto_close");
                            }
                        });
                        sub.runPromise = chained;
                        return {
                            content: [{ type: "text", text: JSON.stringify({ ok: true, agent_id: sub.id, status: "running", queued: true }, null, 2) }],
                            details: undefined,
                        };
                    }
                    await awaitExistingRun();
                }
            }

            assertSendActive();
            if (sub.status !== "running") {
                if (!drainQueuedFollowUps()) {
                    sub.messages.push({
                        role: "user",
                        content: [{ type: "text", text: msg }],
                        timestamp: Date.now(),
                    });
                }
                const p = runSubagentTurn(sub, ctx, params.wait === false ? undefined : signal, (prog) => {
                    if (params.wait !== false) {
                        onUpdate?.({ content: [{ type: "text", text: prog }], details: undefined });
                    }
                }).catch(() => {});
                sub.runPromise = p;
                if (params.wait === false) {
                    return {
                        content: [{ type: "text", text: JSON.stringify({ ok: true, agent_id: sub.id, status: "running" }, null, 2) }],
                        details: undefined,
                    };
                }
                await p;
            }

            const payload = {
                ok: sub.status === "completed",
                agent_id: sub.id,
                name: sub.name,
                role: sub.role,
                status: sub.status,
                turns: sub.turns,
                tool_calls: sub.toolCallsCount,
                output: sub.lastOutput,
                error: sub.error,
                closed: false,
            };
            if (params.auto_close && isActiveSubagent(sub, generation)) {
                closeSubagent(sub.id, "auto_close");
                payload.closed = true;
            }
            return {
                content: [{ type: "text", text: JSON.stringify(payload, null, 2) }],
                details: undefined,
                isError: !payload.ok,
            };
        },
    });

    // -------------------------------------------------------------------------
    // 4. subagent_wait: Wait for Spawned Subagents (Preserves Context for Follow-Ups by Default)
    // -------------------------------------------------------------------------
    registerSubagentTool({
        name: "subagent_wait",
        label: "Subagent Wait",
        description:
            "Wait for one or more spawned subagents (or all active subagents if `agent_ids` is omitted) to finish " +
            "and return their outputs (awaits in-memory Promises; supports `timeout_seconds` up to 3600). " +
            "Multi-result replies share an output budget. Wait on one agent ID for its individual result, or use Subagent Inspector for the saved output. " +
            "By default (`auto_close: false`), keeps the subagent alive in memory after returning so you can ask follow-up questions " +
            "via `subagent_send(agent_id, ...)`; call `subagent_close` (or pass `auto_close: true`) when done. " +
            "IMPORTANT: Always use `subagent_wait` to wait for in-process subagents — NEVER create a scheduled task (`schedule_task_create`) " +
            "to poll or monitor in-process subagents (if your turn ends while background subagents are still running, Pix automatically wakes your thread when they finish).",
        parameters: {
            type: "object",
            properties: {
                agent_ids: {
                    type: "array",
                    items: { type: "string" },
                    description: "Optional list of subagent IDs to wait for (defaults to all active subagents).",
                },
                timeout_seconds: {
                    type: "integer",
                    default: 600,
                    description: "Maximum seconds to wait (default 600 / 10 minutes, max 3600 / 60 minutes).",
                },
                wait_mode: {
                    type: "string",
                    enum: ["all", "any"],
                    default: "all",
                    description: "'all' (default) waits for all specified subagents to finish; 'any' returns as soon as the first one finishes.",
                },
                auto_close: {
                    type: "boolean",
                    default: false,
                    description: "If true, immediately closes and frees completed subagents upon returning. Default false (keeps subagent alive for follow-up questions via subagent_send; call subagent_close when done).",
                },
            },
        },
        async execute(_toolCallId, params, signal, onUpdate, ctx) {
            const ids = Array.isArray(params?.agent_ids) && params.agent_ids.length > 0
                ? params.agent_ids.map((s) => String(s).trim())
                : [..._activeSubagents.keys()];

            const targets = ids.map((id) => _activeSubagents.get(id)).filter((s) => belongsToSession(s, ctx));
            const closedSnaps = ids.filter((id) => !_activeSubagents.has(id)).map((id) => _recentClosedSnapshots.get(id)).filter((s) => belongsToSession(s, ctx));
            if (targets.length === 0 && closedSnaps.length === 0) {
                return {
                    content: [{ type: "text", text: JSON.stringify({ ok: true, count: 0, results: [], active_remaining: _activeSubagents.size }, null, 2) }],
                    details: undefined,
                };
            }

            const rawSeconds = typeof params?.timeout_seconds === "boolean" ? 0 : Number(params?.timeout_seconds);
            const seconds = Number.isFinite(rawSeconds) && rawSeconds ? rawSeconds : 600;
            const timeoutMs = Math.max(1, Math.min(3600, seconds)) * 1000;
            const waitMode = params?.wait_mode === "any" ? "any" : "all";
            if (targets.length > 0 && !signal?.aborted) {
                const runPromises = targets.map((t) => t.runPromise || Promise.resolve());
                const completionWait = waitMode === "any" ? Promise.race(runPromises) : Promise.all(runPromises);
                const progTimer = onUpdate && setInterval(() => {
                    if (signal?.aborted) return;
                    const summary = targets
                        .map((t) => `[${t.name || t.id}] ${t.status} (turn ${t.turns || 0}, ${t.toolCallsCount || 0} tools)`)
                        .join(" · ");
                    try { onUpdate({ content: [{ type: "text", text: `⏳ Waiting (${waitMode}): ${summary}` }], details: undefined }); } catch {}
                }, WAIT_HEARTBEAT_MS);
                progTimer?.unref?.();
                let waitTimer, stopWaiting;
                try {
                    const waitLimit = new Promise((resolve) => {
                        stopWaiting = resolve;
                        waitTimer = setTimeout(resolve, timeoutMs);
                        waitTimer.unref?.();
                        signal?.addEventListener("abort", stopWaiting, { once: true });
                    });
                    await Promise.race([completionWait, waitLimit]);
                } finally {
                    clearTimeout(waitTimer);
                    if (progTimer) clearInterval(progTimer);
                    signal?.removeEventListener("abort", stopWaiting);
                }
            }

            const autoClose = Boolean(params?.auto_close);
            const totalUsage = zeroUsage();
            const results = [];
            for (const sub of targets) {
                if (!sub._usageReported) {
                    addUsage(totalUsage, sub.usage);
                    sub._usageReported = true;
                }
                const done = sub.status !== "running";
                const item = {
                    agent_id: sub.id,
                    name: sub.name,
                    role: sub.role,
                    status: sub.status,
                    turns: sub.turns,
                    tool_calls: sub.toolCallsCount,
                    tools_used: [...new Set(sub.recentTools)],
                    heartbeat: formatSubagentHeartbeat(sub),
                    loop_recoveries: sub.heartbeat?.loopRecoveries || 0,
                    output: sub.lastOutput,
                    error: sub.error,
                    closed: false,
                };
                if (done && autoClose && isActiveSubagent(sub)) {
                    closeSubagent(sub.id, "auto_close_after_wait");
                    item.closed = true;
                }
                results.push(item);
            }
            for (const snap of closedSnaps) {
                results.push({
                    agent_id: snap.id,
                    name: snap.name,
                    role: snap.role,
                    status: "closed",
                    turns: snap.turns,
                    tool_calls: snap.toolCallsCount,
                    tools_used: snap.recentTools,
                    output: snap.lastOutput,
                    error: snap.error,
                    closed: true,
                    closed_reason: snap.closedReason,
                });
            }

            boundAggregateOutputs(results);
            return {
                content: [{
                    type: "text",
                    text: JSON.stringify({
                        ok: true,
                        count: results.length,
                        active_remaining: _activeSubagents.size,
                        results,
                    }, null, 2),
                }],
                details: undefined,
                usage: totalUsage,
            };
        },
    });

    // -------------------------------------------------------------------------
    // 5. subagent_close: Explicit Close / Abort & Memory Free
    // -------------------------------------------------------------------------
    registerSubagentTool({
        name: "subagent_close",
        label: "Subagent Close",
        description:
            "Close one (`agent_id`) or all (`all: true`) spawned subagents, immediately aborting any in-flight work " +
            "and freeing 100% of their in-memory conversation state.",
        parameters: {
            type: "object",
            properties: {
                agent_id: {
                    type: "string",
                    description: "Subagent ID to close and free.",
                },
                all: {
                    type: "boolean",
                    default: false,
                    description: "If true, closes and frees all active subagents.",
                },
            },
        },
        async execute(_toolCallId, params, _signal, _onUpdate, ctx) {
            const sessionAgents = () => [..._activeSubagents.values()].filter((s) => belongsToSession(s, ctx));
            if (params?.all) {
                const ids = sessionAgents().map((s) => s.id);
                for (const id of ids) closeSubagent(id, "explicit_close_all");
                return {
                    content: [{ type: "text", text: JSON.stringify({ ok: true, closed_count: ids.length, active_remaining: sessionAgents().length }, null, 2) }],
                    details: undefined,
                };
            }
            const id = String(params?.agent_id || "").trim();
            if (!id) {
                return {
                    content: [{
                        type: "text",
                        text: JSON.stringify({
                            ok: true,
                            active_subagents: sessionAgents().map((s) => ({
                                agent_id: s.id,
                                name: s.name,
                                role: s.role,
                                status: s.status,
                                turns: s.turns,
                                messages_in_memory: s.messages.length,
                            })),
                        }, null, 2),
                    }],
                    details: undefined,
                };
            }
            const closed = belongsToSession(_activeSubagents.get(id), ctx) && closeSubagent(id, "explicit_close");
            return {
                content: [{
                    type: "text",
                    text: JSON.stringify({
                        ok: closed,
                        agent_id: id,
                        closed,
                        active_remaining: _activeSubagents.size,
                    }, null, 2),
                }],
                details: undefined,
            };
        },
    });
}
