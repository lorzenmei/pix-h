// Pix-only admission. No environment => no network, no changes to standalone Pi.
import { createHash, randomUUID } from "node:crypto";
import { AsyncLocalStorage } from "node:async_hooks";
import { Agent, request as httpRequest } from "node:http";
import { closeSync, fstatSync, openSync, readSync, statSync } from "node:fs";

const cooldowns = new Map();
const workerRequestScope = new AsyncLocalStorage();
const physicalRequestScope = new AsyncLocalStorage();
const manualCompactionProgress = new WeakMap();
const runtimeWrapper = Symbol.for("pix.requestCoordinator.physicalStreams");
// Registry implementations may invoke the native callbacks as well. The child
// stream already owns admission; keep those callbacks from taking a second slot.
export const withWorkerRequestScope = callback => workerRequestScope.run(true, callback);
const abortError = () => Object.assign(new Error("Request cancelled"), { name: "AbortError" });
const checkAbort = signal => { if (signal?.aborted) throw abortError(); };
const bounded = (v, fallback, min, max) => Number.isFinite(Number(v))
    ? Math.max(min, Math.min(max, Number(v))) : fallback;

const MAX_SETTINGS_BYTES = 32 * 1024;
let settingsCache;
const settingsVersion = stat => `${stat.dev}:${stat.ino}:${stat.size}:${stat.mtimeNs}:${stat.ctimeNs}`;
function parseSettings(text) {
    const value = JSON.parse(text);
    if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("Invalid execution settings");
    return Object.freeze(value);
}

// Parent replaces this ephemeral policy file atomically on save. Stat every
// attempt, but parse only changed versions; bound reads even if a file grows.
export function effectiveSettings() {
    const path = process.env.PIX_EXECUTION_RESOURCE_SETTINGS_FILE;
    if (path) {
        let fd;
        try {
            const stat = statSync(path, { bigint: true });
            if (!stat.isFile() || stat.size > BigInt(MAX_SETTINGS_BYTES)) throw new Error("Invalid policy file");
            const version = settingsVersion(stat);
            if (settingsCache?.path === path && settingsCache.version === version) return settingsCache.value;
            fd = openSync(path, "r");
            const opened = fstatSync(fd, { bigint: true });
            if (!opened.isFile() || opened.size > BigInt(MAX_SETTINGS_BYTES)) throw new Error("Invalid policy file");
            const buffer = Buffer.alloc(MAX_SETTINGS_BYTES + 1);
            let size = 0, count;
            while (size < buffer.length && (count = readSync(fd, buffer, size, buffer.length - size, null)) > 0) size += count;
            if (size > MAX_SETTINGS_BYTES) throw new Error("Oversized policy file");
            const value = parseSettings(buffer.toString("utf8", 0, size));
            settingsCache = { path, version: settingsVersion(opened), value };
            return value;
        } catch {
            // A transient Windows sharing violation is not permission to revert
            // a live stricter policy to this process's old environment snapshot.
            if (settingsCache?.path === path) return settingsCache.value;
        } finally { if (fd !== undefined) { try { closeSync(fd); } catch {} } }
    }
    const snapshot = process.env.PIX_EXECUTION_RESOURCE_SETTINGS || "{}";
    try { return snapshot.length <= MAX_SETTINGS_BYTES ? parseSettings(snapshot) : {}; }
    catch { return {}; }
}

export function executionResourceSettings() {
    const s = effectiveSettings();
    return {
        queueTimeoutMs: bounded(s?.queue_timeout_seconds, 90, 1, 3600) * 1000,
        maxAttempts: Math.floor(bounded(s?.retry_max_attempts, 3, 1, 10)),
        baseMs: bounded(s?.retry_base_seconds, 2, 0, 300) * 1000,
        capMs: bounded(s?.retry_max_seconds, 60, 0, 3600) * 1000,
    };
}

export function coordinatorEnabled() {
    const address = process.env.PIX_REQUEST_COORDINATOR_URL;
    const token = process.env.PIX_REQUEST_COORDINATOR_TOKEN;
    if (address === undefined && token === undefined) return false;
    try {
        const url = new URL(address);
        if (url.protocol !== "http:" || url.hostname !== "127.0.0.1" || url.username || url.password
            || url.pathname !== "/" || url.search || url.hash
            || typeof token !== "string" || !token || /[\r\n]/.test(token)) throw new Error();
    } catch { throw new Error("Request coordinator configuration invalid"); }
    return true;
}

export function accountKey(baseUrl, apiKey = "") {
    let url;
    try { url = new URL(baseUrl); } catch { throw new Error("Invalid request origin"); }
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) {
        throw new Error("Invalid request origin");
    }
    return createHash("sha256").update(url.origin + "\0" + String(apiKey)).digest("hex");
}

function headerValue(headers, name) {
    if (typeof headers?.get === "function") return headers.get(name);
    return Object.entries(headers || {}).find(([k]) => k.toLowerCase() === name)?.[1];
}

export function credentialFromHeaders(headers) {
    const auth = headerValue(headers, "authorization");
    if (auth) return String(auth).replace(/^Bearer\s+/i, "");
    for (const name of ["x-api-key", "api-key", "x-goog-api-key"]) {
        const key = headerValue(headers, name);
        if (key) return String(key);
    }
    return undefined;
}

export function retryAfterMs(headers, now = Date.now()) {
    const value = headerValue(headers, "retry-after");
    if (value === undefined || value === null || String(value).trim() === "") return 0;
    const seconds = Number(value);
    const ms = Number.isFinite(seconds) ? seconds * 1000 : Date.parse(String(value)) - now;
    return Number.isFinite(ms) ? Math.max(0, ms) : 0;
}

// Only scheduling metadata leaves this process, never provider auth/response bodies.
function safeHeaders(headers) {
    const value = headerValue(headers, "retry-after");
    return value == null ? undefined : { "retry-after": String(value).slice(0, 128) };
}

export function abortableDelay(ms, signal) {
    checkAbort(signal);
    return new Promise((resolve, reject) => {
        const finish = error => {
            clearTimeout(timer);
            signal?.removeEventListener("abort", onAbort);
            error ? reject(error) : resolve();
        };
        const onAbort = () => finish(abortError());
        const timer = setTimeout(() => finish(), Math.max(0, ms));
        signal?.addEventListener("abort", onAbort, { once: true });
        if (signal?.aborted) onAbort();
    });
}

// Never use the global fetch/agent: NODE_USE_ENV_PROXY must not forward the
// local broker's token to a configured external HTTP proxy.
const localBrokerAgent = new Agent({ keepAlive: false, proxyEnv: {}, maxSockets: 32 });
function brokerClient() {
    const url = process.env.PIX_REQUEST_COORDINATOR_URL;
    const token = process.env.PIX_REQUEST_COORDINATOR_TOKEN;
    return async (path, body, signal, timeoutMs = 5000) => {
        checkAbort(signal);
        const controller = new AbortController();
        const onAbort = () => controller.abort();
        signal?.addEventListener("abort", onAbort, { once: true });
        const timer = setTimeout(() => controller.abort(), Math.min(5000, Math.max(1, timeoutMs)));
        try {
            const encoded = Buffer.from(JSON.stringify(body));
            return await new Promise((resolve, reject) => {
                const req = httpRequest(new URL(path, url), {
                    method: "POST", agent: localBrokerAgent, signal: controller.signal,
                    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json",
                        "Content-Length": encoded.length },
                }, response => {
                    if (response.statusCode < 200 || response.statusCode >= 300) {
                        response.resume();
                        reject(new Error("broker_http"));
                        return;
                    }
                    let size = 0;
                    const chunks = [];
                    response.on("data", chunk => {
                        size += chunk.length;
                        if (size > 32768) {
                            response.destroy(new Error("broker_response_too_large"));
                        } else chunks.push(chunk);
                    });
                    response.once("error", reject);
                    response.once("aborted", () => reject(new Error("broker_response_aborted")));
                    response.once("end", () => {
                        try { resolve(JSON.parse(Buffer.concat(chunks).toString("utf8"))); }
                        catch { reject(new Error("broker_response_invalid")); }
                    });
                });
                req.once("error", reject);
                req.end(encoded);
            });
        } catch {
            checkAbort(signal);
            // Do not propagate fetch URLs, token, bodies or upstream error text.
            throw new Error("Request coordinator unavailable");
        } finally {
            clearTimeout(timer);
            signal?.removeEventListener("abort", onAbort);
        }
    };
}

const noopLease = () => ({ release: async () => {}, report: async () => {} });

export async function acquireRequestSlot({ baseUrl, apiKey = "", model, purpose = "worker", signal,
    estimatedTokens = 0, priority, trackAdmission = false, onQueued } = {}) {
    checkAbort(signal);
    if (!coordinatorEnabled()) return noopLease();
    const key = accountKey(baseUrl, apiKey);
    const post = brokerClient();
    const requestId = randomUUID();
    const startedAt = Date.now();
    const deadline = startedAt + executionResourceSettings().queueTimeoutMs;
    const request = {
        request_id: requestId, account_key: key,
        model_key: String(typeof model === "object" ? model?.id || "" : model || "").slice(0, 256),
        priority: priority || (purpose === "background" ? "background" : purpose === "worker" ? "worker" : "foreground"),
        purpose: String(purpose).slice(0, 64),
        estimated_tokens: localTokenBudgetEnabled() ? Math.floor(bounded(estimatedTokens, 0, 0, 1e9)) : 0,
    };
    let leaseId, lastWaitReport = -Infinity, trackedWait = false, queueNotified = false;
    const safePurpose = ["foreground", "worker", "background"].includes(purpose) ? purpose : "worker";
    const diagnostic = (event, correlated = false, waitMs = Math.max(0, Date.now() - startedAt)) => {
        try {
            const tag = correlated ? "pix-admission" : "pix-request";
            process.stderr.write(`[${tag}] ${JSON.stringify({
                event, wait_ms: waitMs, purpose: safePurpose,
                ...(correlated ? { request_id: requestId } : {}),
            })}\n`);
        } catch {}
    };
    const reportWaiting = (brokerQueued = false) => {
        if (Date.now() - lastWaitReport >= 5000) {
            lastWaitReport = Date.now();
            diagnostic("waiting");
        }
        if (brokerQueued && !queueNotified) {
            queueNotified = true;
            onQueued?.();
        }
        // Keep legacy heartbeats separate: local cooldowns and timers do not
        // prove broker queueing. Only report the first verified queue response.
        if (brokerQueued && trackAdmission && purpose === "foreground" && !trackedWait) {
            trackedWait = true;
            diagnostic("waiting", true);
        }
    };
    try {
        while (true) {
            checkAbort(signal);
            const remaining = deadline - Date.now();
            if (remaining <= 0) throw new Error("Request admission timed out");
            const cooldown = (cooldowns.get(key) || 0) - Date.now();
            if (cooldown > 0) {
                reportWaiting();
                await abortableDelay(Math.min(cooldown, remaining, 5000), signal);
                continue;
            }
            cooldowns.delete(key);
            const result = await post("/acquire", request, signal, remaining);
            if (result.state === "granted" && result.lease_id) {
                leaseId = result.lease_id;
                break;
            }
            if (result.state !== "queued") throw new Error("Request admission rejected");
            reportWaiting(true);
            // wait_ms is elapsed queue time, not a suggested poll interval.
            await abortableDelay(Math.min(200 + Math.random() * 200, Math.max(0, deadline - Date.now())), signal);
        }
        checkAbort(signal);
    } catch (error) {
        // /cancel handles queued AND a grant racing cancellation or a lost HTTP response.
        // Timers may fire a millisecond early after fractional delays are truncated.
        const timedOut = !signal?.aborted && Date.now() >= deadline - 2;
        if (trackedWait) diagnostic("ended", true);
        await post("/cancel", { request_id: requestId }).catch(() => {});
        if (timedOut) throw new Error("Request admission timed out");
        throw error;
    }

    let released = false, renewalTimer, completion;
    const release = (report = {}) => {
        if (released) return completion;
        released = true;
        clearTimeout(renewalTimer);
        const headers = safeHeaders(report.headers);
        if (Number(report.status) === 429) {
            // Broker supplies cross-process cooldown; this also protects same-process retries.
            const until = Date.now() + (retryAfterMs(headers) || 5000);
            cooldowns.set(key, Math.max(cooldowns.get(key) || 0, until));
        }
        completion = post("/release", {
            lease_id: leaseId, status: report.status, headers,
            ...(Number.isFinite(report.usage_tokens) ? { usage_tokens: Math.max(0, report.usage_tokens) } : {}),
        }).catch(() => {});
        return completion;
    };
    // Once granted, the stream owner releases only after provider termination.
    // Aborting the signal requests cancellation, not proof that I/O has stopped.
    const renew = async () => {
        if (released) return;
        try { await post("/renew", { lease_id: leaseId }); } catch {}
        if (!released) renewalTimer = setTimeout(renew, 20000);
        renewalTimer?.unref?.();
    };
    renewalTimer = setTimeout(renew, 20000);
    renewalTimer.unref?.();
    const waitMs = Math.max(0, Date.now() - startedAt);
    // Content-free scheduling diagnostics, never stdout or extra Pi RPC events.
    diagnostic("admitted", false, waitMs);
    if (trackedWait) diagnostic("admitted", true, waitMs);
    return { lease_id: leaseId, account_key: key, wait_ms: waitMs, release, report: release };
}

export function isRetryableRequestError(error) {
    if (error?.name === "AbortError" || error?.stopReason === "aborted") return false;
    const text = String(error?.message || error || "").toLowerCase();
    const status = Number(error?.status || error?.statusCode || text.match(/\b(400|401|402|403|404|429|5\d\d)\b/)?.[1]);
    if ([400, 401, 402, 403, 404].includes(status) ||
        /insufficient[_ -]?quota|quota.*(?:exceeded|exhausted)|exceeded.*quota|billing|payment|required credits|invalid[_ -]?(api[_ -]?)?key|unauthorized|authentication/.test(text)) return false;
    return status === 429 || status >= 500 || /upstream_websocket_lost|websocket|1006|stream ended|chunk|timed out|timeout|overloaded|econnreset|econnrefused|etimedout|epipe|before secure tls|socket disconnected|socket hang up|und_err_socket|other side closed|fetch failed|content_filter|response incomplete/.test(text);
}

export function requestRetryDelay(error, retryNumber = 1) {
    const s = executionResourceSettings();
    const backoff = Math.min(s.capMs, s.baseMs * 2 ** Math.max(0, retryNumber - 1));
    return Math.max(backoff * (0.5 + Math.random() * 0.5), retryAfterMs(error?.headers));
}

function localTokenBudgetEnabled() {
    return Number(effectiveSettings().tpm) > 0;
}

// Optional LOCAL scheduling estimate, not provider token truth. With no explicit
// TPM budget, do not even inspect the payload (large prompts are common in Pix).
export function estimateInputTokens(payload) {
    if (!localTokenBudgetEnabled()) return 0;
    let chars = 0, visited = 0;
    const maxChars = 4_000_000, maxNodes = 8192;
    const addText = text => {
        if (typeof text !== "string" || chars >= maxChars) return;
        // Inspect only a fixed prefix; never decode image/base64/encrypted blobs.
        const prefix = text.slice(0, 256);
        if (/^data:|^-----BEGIN /i.test(prefix) ||
            (text.length > 2048 && /^[a-z0-9+/=_-]+$/i.test(prefix))) return;
        chars = Math.min(maxChars, chars + text.length);
    };
    const content = value => {
        if (typeof value === "string") return addText(value);
        if (!Array.isArray(value)) return;
        for (let i = 0; i < value.length && visited++ < maxNodes && chars < maxChars; i++) {
            const part = value[i];
            if (typeof part === "string") addText(part);
            else if (["text", "input_text", "output_text"].includes(part?.type) || (!part?.type && !part?.thought)) addText(part?.text);
            // No recursion into image/audio/reasoning/encrypted/tool arguments or schemas.
        }
    };
    try {
        if (typeof payload === "string") addText(payload);
        else if (payload && typeof payload === "object") {
            content(payload.systemPrompt);
            content(payload.system);
            content(payload.instructions);
            for (const list of [payload.messages, payload.input, payload.contents]) {
                if (typeof list === "string") addText(list);
                else if (Array.isArray(list)) {
                    for (let i = 0; i < list.length && visited++ < maxNodes && chars < maxChars; i++) {
                        const message = list[i];
                        if (typeof message === "string") addText(message);
                        else if (message && (!message.type || message.type === "message")) content(message.content ?? message.parts);
                        else if (["text", "input_text", "output_text"].includes(message?.type)) addText(message.text);
                    }
                }
            }
        }
    } catch {} // An unusual provider payload must never break inference.
    return Math.ceil(chars / 4);
}

const terminalReport = message => {
    const usage = message?.usage;
    const raw429 = ["error", "failed"].includes(message?.stopReason)
        && /\b429\b|rate[_ -]?limit|too many requests/i.test(String(message?.errorMessage || ""));
    return {
        ...(raw429 ? { status: 429 } : {}),
        usage_tokens: usage?.totalTokens ?? (usage ? (usage.input || 0) + (usage.output || 0) : undefined),
    };
};

// The compatibility facade forwards to runtime; AgentSession and CacheWarmer
// call that same runtime directly. Wrap its public methods, not just the facade.
function trackPhysicalStreams(registry) {
    const runtime = registry?.runtime || registry;
    // Legacy registries cannot reliably expose physical request-time auth or
    // transformHeaders. Keep their native-hook fallback instead of claiming safety.
    if (typeof runtime?.getAuth !== "function" || typeof runtime.streamSimple !== "function"
        || typeof runtime.stream !== "function") return;
    const owner = Symbol();
    let binding = runtime[runtimeWrapper];
    if (!binding) {
        binding = { originals: new Map(), streams: new Set() };
        for (const name of ["streamSimple", "stream"]) {
            const original = runtime[name];
            const wrapped = function (model, context, options = {}) {
                if (workerRequestScope.getStore() || !coordinatorEnabled() || model?.api === "pi-virtual") {
                    // streamSimple's virtual route recursively calls the public method
                    // with the selected physical model. Never invent a virtual origin.
                    return original.call(this, model, context, options);
                }
                const controller = new AbortController();
                const onAbort = () => controller.abort();
                options.signal?.addEventListener("abort", onAbort, { once: true });
                if (options.signal?.aborted) onAbort();
                const state = { model, controller, lease: undefined, response: {} };
                const progress = manualCompactionProgress.get(options.signal);
                binding.streams.add(state);
                const finish = async report => {
                    const lease = state.lease;
                    state.lease = undefined;
                    await lease?.release({ ...state.response, ...report });
                };
                const scoped = callback => physicalRequestScope.run(state, callback);
                const requestOptions = {
                    ...options, signal: controller.signal,
                    transformHeaders: headers => scoped(async () => {
                        const finalHeaders = await options.transformHeaders?.(headers) ?? headers;
                        if (!state.lease) {
                            checkAbort(controller.signal);
                            // Match runtime request-time auth, including base URL overrides.
                            const resolution = await runtime.getAuth?.(model, {
                                apiKey: options.apiKey, env: options.env, signal: controller.signal,
                            });
                            const auth = resolution?.auth ?? await registry.getApiKeyAndHeaders?.(model);
                            if (auth?.ok === false) throw new Error("Provider authentication failed");
                            state.lease = await acquireRequestSlot({
                                baseUrl: auth?.baseUrl || model.baseUrl,
                                apiKey: credentialFromHeaders(finalHeaders) ?? options.apiKey ?? auth?.apiKey ?? "",
                                model, signal: controller.signal, estimatedTokens: estimateInputTokens(context),
                                trackAdmission: true, onQueued: () => progress?.("queued"),
                                purpose: options.maxTokens === 1 && options.disableContinuation === true
                                    && options.maxRetries === 0 ? "background" : "foreground",
                            });
                            state.response = {};
                            progress?.("summarizing");
                        }
                        return finalHeaders;
                    }),
                    onResponse: (response, responseModel, ...rest) => scoped(async () => {
                        state.response = { status: response.status, headers: safeHeaders(response.headers) };
                        // Headers (including errors) are not stream termination.
                        // The producer may still be unwinding or retrying internally.
                        // Pi 1.11 reads model.api; 1.10 ignores extra arguments. Prefer the
                        // physical provider's model, even if routing changed it mid-request.
                        await options.onResponse?.(response, responseModel ?? model, ...rest);
                    }),
                };
                const cleanup = async message => {
                    try { await finish(terminalReport(message)); }
                    finally {
                        options.signal?.removeEventListener("abort", onAbort);
                        binding.streams.delete(state);
                    }
                };
                try {
                    const stream = scoped(() => original.call(this, model, context, requestOptions));
                    if (typeof stream?.result !== "function") {
                        controller.abort();
                        throw new Error("Request coordinator requires a terminal stream result");
                    }
                    // result() is a separate final-result promise, NOT an event iterator.
                    // Observe it without taking a single event from the caller.
                    void stream.result().then(cleanup, () => cleanup()).catch(() => {});
                    return stream;
                } catch (error) {
                    void cleanup().catch(() => {});
                    throw error;
                }
            };
            binding.originals.set(name, { original, wrapped });
            runtime[name] = wrapped;
        }
        runtime[runtimeWrapper] = binding;
    }
    binding.owner = owner; // Reload adopts a context-free wrapper, not stale extension ctx.
    return () => {
        if (binding.owner !== owner) return;
        for (const state of binding.streams) state.controller.abort();
        for (const [name, { original, wrapped }] of binding.originals) {
            if (runtime[name] === wrapped) runtime[name] = original;
        }
        delete runtime[runtimeWrapper];
    };
}

export default function requestCoordinatorExtension(pi) {
    // Each extension instance belongs to one Pi session. Native Pi owns retries.
    let lease, admission, operation, pendingPayload, response = {}, compactSignal, restoreRuntime, warnedWarming = false;
    pi.on("session_start", (_event, ctx) => {
        restoreRuntime?.();
        restoreRuntime = coordinatorEnabled() ? trackPhysicalStreams(ctx.modelRegistry) : undefined;
    });
    pi.on("cache_warming_decision", () => {
        if (coordinatorEnabled() && !restoreRuntime) {
            // Old runtimes without observable terminal results cannot safely warm.
            if (!warnedWarming) {
                warnedWarming = true;
                try { process.stderr.write("[pix-request] cache warming stopped: runtime lifecycle tracking unavailable\n"); } catch {}
            }
            return { action: "stop" };
        }
    });
    const finish = async (report = {}) => {
        const current = lease, pending = admission;
        lease = undefined;
        // report before abort, so success/429 metadata wins the release-once race.
        const completion = current?.release({ ...response, ...report });
        operation?.controller.abort();
        operation?.detach();
        operation = undefined;
        await completion;
        await pending?.catch(() => {});
        pendingPayload = undefined;
        response = {};
    };
    const on = (name, handler) => pi.on(name, (...args) => {
        if (workerRequestScope.getStore() || physicalRequestScope.getStore()) return;
        return handler(...args);
    });
    on("before_provider_request", event => {
        // Short-lived reference only; the current file policy is checked at admission.
        pendingPayload = coordinatorEnabled() ? event.payload : undefined;
    });
    let compactStarted;
    on("session_before_compact", (event, ctx) => {
        compactSignal = event.signal;
        compactStarted = performance.now();
        if (event.reason === "manual" && compactSignal && ctx?.ui?.setStatus) {
            const signal = compactSignal;
            const progress = phase => {
                if (signal.aborted || manualCompactionProgress.get(signal) !== progress) return;
                try { ctx.ui.setStatus("pix-manual-compact", phase); } catch { /* Optional UI only. */ }
            };
            manualCompactionProgress.set(signal, progress);
        }
    });
    on("before_provider_headers", async (event, ctx) => {
        const progress = manualCompactionProgress.get(compactSignal);
        try { if (!coordinatorEnabled()) { progress?.("summarizing"); return; } }
        catch (error) { ctx.abort?.(); throw error; }
        // A native SDK retry may re-enter this hook. The preceding response releases errors.
        if (lease) return;
        if (admission) return admission;
        const signal = compactSignal || ctx.signal;
        const controller = new AbortController();
        const onAbort = () => controller.abort();
        signal?.addEventListener("abort", onAbort, { once: true });
        if (signal?.aborted) onAbort();
        const op = { controller, detach: () => signal?.removeEventListener("abort", onAbort) };
        operation = op;
        admission = (async () => {
            try {
                const headerKey = credentialFromHeaders(event.headers);
                // Auth may override baseUrl even when the final header already contains a key.
                const auth = await ctx.modelRegistry?.getApiKeyAndHeaders?.(ctx.model);
                if (auth?.ok === false) throw new Error("Provider authentication failed");
                const estimate = estimateInputTokens(pendingPayload);
                pendingPayload = undefined;
                lease = await acquireRequestSlot({
                    baseUrl: auth?.baseUrl || ctx.model?.baseUrl,
                    apiKey: headerKey ?? credentialFromHeaders(auth?.headers) ?? auth?.apiKey ?? "",
                    provider: ctx.model?.provider, model: ctx.model,
                    purpose: "foreground", trackAdmission: true, onQueued: () => progress?.("queued"),
                    signal: controller.signal, estimatedTokens: estimate,
                });
                response = {};
                progress?.("summarizing");
            } catch {
                pendingPayload = undefined;
                op.detach();
                // Pi catches extension exceptions; explicitly stop instead of sending unadmitted I/O.
                ctx.abort?.();
                throw new Error("Request admission failed");
            }
        })();
        try { await admission; } finally { admission = undefined; }
    });
    on("after_provider_response", async event => {
        response = { status: event.status, headers: safeHeaders(event.headers) };
        // Record 429 and free capacity BEFORE native retry sleeps.
        if (event.status >= 400) await finish();
    });
    on("message_end", async event => {
        const message = event.message;
        if (message?.role === "assistant") {
            const usage = message.usage;
            // Some SDKs throw HTTPError before their onResponse callback runs.
            // Inspect only the assistant error string, never log or relay its body.
            const failed = ["error", "failed"].includes(message.stopReason);
            const raw429 = failed && /\b429\b|rate[_ -]?limit|too many requests/i.test(String(message.errorMessage || ""));
            await finish({
                ...(raw429 ? { status: 429 } : {}),
                usage_tokens: usage?.totalTokens ?? (usage ? (usage.input || 0) + (usage.output || 0) : undefined),
            });
        }
    });
    // Defensive release before tools/approval; never hold a provider slot for user input.
    on("tool_execution_start", () => finish());
    on("ui_prompt_start", () => finish());
    for (const name of ["agent_end", "session_compact", "session_compact_failed", "session_shutdown"]) {
        on(name, async (event, ctx) => {
            if (name === "session_shutdown") { restoreRuntime?.(); restoreRuntime = undefined; }
            if (name === "session_compact" && compactStarted !== undefined && event?.reason) {
                if (event.reason === "manual") manualCompactionProgress.get(compactSignal)?.("saving");
                // Keep timing on this branch without changing Pi's summary or the model context.
                try {
                    const leaf = ctx?.sessionManager?.getLeafEntry?.();
                    const id = leaf?.type === "compaction" ? leaf.id : event.compactionEntry?.id;
                    if (id) pi.appendEntry?.("pix-compaction-time", {
                        id, manual: event.reason === "manual", elapsedMs: Math.round(performance.now() - compactStarted),
                    });
                } catch { /* An optional display annotation must never fail a successful compaction. */ }
            }
            compactStarted = undefined;
            manualCompactionProgress.delete(compactSignal);
            await finish(); compactSignal = undefined;
        });
    }
}
