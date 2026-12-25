// Pix Built-in Sensitive Content & Credential Redaction Extension
// Scrubs API keys, tokens, and secrets from tool results (before .jsonl persistence)
// and from outbound provider payloads (before network transmission).

import { readFileSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

const HOME = homedir();
const PIX_CONFIG_PATH = process.env.PIX_CONFIG_FILE || join(HOME, ".pi", "pix", "config.json");
const PI_AUTH_PATH = process.env.PI_AUTH_FILE || join(HOME, ".pi", "agent", "auth.json");
const PI_MODELS_PATH = process.env.PI_MODELS_FILE || join(HOME, ".pi", "agent", "models.json");
const CODEX_AUTH_PATH = process.env.CODEX_AUTH_FILE || join(HOME, ".codex", "auth.json");

const SAFE_PLACEHOLDERS = new Set([
    "unused",
    "none",
    "null",
    "undefined",
    "true",
    "false",
    "your-api-key",
    "your_api_key",
    "ollama",
    "local",
]);

const SKIP_PAYLOAD_KEYS = new Set([
    "encrypted_content",
    "thinkingSignature",
    "textSignature",
    "signature",
    "image_url",
    "file_data",
    "id",
    "call_id",
    "tool_call_id",
    "responseId",
    "previous_response_id",
    "prompt_cache_key",
    "model",
    "type",
    "role",
]);

let _cfgCache = { sig: null, enabled: true };
let _secretsCache = { sig: "", secrets: [] };

function fileSignature(filePath) {
    try {
        // Rapid saves can share a timestamp; also detect size changes and atomic replacements.
        const st = statSync(filePath, { bigint: true });
        return `${st.ino}:${st.size}:${st.mtimeNs}:${st.ctimeNs}`;
    } catch {
        return "missing";
    }
}

function safeReadJson(filePath) {
    try {
        return JSON.parse(readFileSync(filePath, "utf8"));
    } catch {
        return null;
    }
}

export function isSensitiveFilterEnabled(configPath = PIX_CONFIG_PATH) {
    const sig = fileSignature(configPath);
    if (configPath === PIX_CONFIG_PATH && sig === _cfgCache.sig) {
        return _cfgCache.enabled;
    }
    const cfg = safeReadJson(configPath);
    const enabled = cfg && typeof cfg === "object" && "sensitive_filter_enabled" in cfg
        ? Boolean(cfg.sensitive_filter_enabled)
        : true;
    if (configPath === PIX_CONFIG_PATH) {
        _cfgCache = { sig, enabled };
    }
    return enabled;
}

function collectSecretCandidate(val, outSet) {
    if (typeof val !== "string") return;
    const trimmed = val.trim();
    if (trimmed.length < 8) return;
    if (trimmed.startsWith("$") || trimmed.startsWith("!") || trimmed.startsWith("[REDACTED")) return;
    if (SAFE_PLACEHOLDERS.has(trimmed.toLowerCase())) return;
    if (/^https?:\/\//i.test(trimmed) || /^[A-Za-z]:[/\\]/.test(trimmed) || trimmed.startsWith("/")) return;
    // Skip non-ASCII template placeholders (e.g. "你的TokenPlan密钥")
    if (/[^\x20-\x7e]/.test(trimmed)) return;
    outSet.add(trimmed);
}

export function loadKnownSecrets(paths = {}) {
    const authPath = paths.authPath || PI_AUTH_PATH;
    const modelsPath = paths.modelsPath || PI_MODELS_PATH;
    const pixCfgPath = paths.pixCfgPath || PIX_CONFIG_PATH;
    const codexAuthPath = paths.codexAuthPath || CODEX_AUTH_PATH;

    const sig = [
        fileSignature(authPath),
        fileSignature(modelsPath),
        fileSignature(pixCfgPath),
        fileSignature(codexAuthPath),
    ].join("|");

    const isDefaultPaths = !paths.authPath && !paths.modelsPath && !paths.pixCfgPath && !paths.codexAuthPath;
    if (isDefaultPaths && sig === _secretsCache.sig) {
        return _secretsCache.secrets;
    }

    const secretSet = new Set();

    // 1. ~/.pi/agent/auth.json
    const authData = safeReadJson(authPath);
    if (authData && typeof authData === "object") {
        for (const entry of Object.values(authData)) {
            if (typeof entry === "string") {
                collectSecretCandidate(entry, secretSet);
            } else if (entry && typeof entry === "object") {
                for (const k of ["key", "apiKey", "access", "refresh", "token", "secret", "password"]) {
                    collectSecretCandidate(entry[k], secretSet);
                }
            }
        }
    }

    // 2. ~/.pi/agent/models.json
    const modelsData = safeReadJson(modelsPath);
    const providers = modelsData?.providers;
    if (providers && typeof providers === "object") {
        for (const prov of Object.values(providers)) {
            if (!prov || typeof prov !== "object") continue;
            collectSecretCandidate(prov.apiKey, secretSet);
            if (prov.headers && typeof prov.headers === "object") {
                for (const [hk, hv] of Object.entries(prov.headers)) {
                    if (/auth|key|token|secret/i.test(hk) && typeof hv === "string") {
                        collectSecretCandidate(hv.replace(/^Bearer\s+/i, ""), secretSet);
                    }
                }
            }
        }
    }

    // 3. ~/.pi/pix/config.json
    const pixCfg = safeReadJson(pixCfgPath);
    if (pixCfg && typeof pixCfg === "object") {
        for (const k of ["phone_bridge_token", "cpolar_authtoken", "ngrok_authtoken", "natapp_authtoken", "feishu_app_secret"]) {
            collectSecretCandidate(pixCfg[k], secretSet);
        }
        if (pixCfg.feishu && typeof pixCfg.feishu === "object") {
            collectSecretCandidate(pixCfg.feishu.app_secret, secretSet);
            collectSecretCandidate(pixCfg.feishu.encrypt_key, secretSet);
            collectSecretCandidate(pixCfg.feishu.verification_token, secretSet);
        }
    }

    // 4. ~/.codex/auth.json
    const codexAuth = safeReadJson(codexAuthPath);
    if (codexAuth && typeof codexAuth === "object") {
        collectSecretCandidate(codexAuth.OPENAI_API_KEY, secretSet);
        collectSecretCandidate(codexAuth.api_key, secretSet);
        if (codexAuth.tokens && typeof codexAuth.tokens === "object") {
            for (const k of ["access_token", "refresh_token", "id_token", "api_key"]) {
                collectSecretCandidate(codexAuth.tokens[k], secretSet);
            }
        }
    }

    // Sort longest first so full tokens are replaced before any shorter prefix
    const secrets = [...secretSet].sort((a, b) => b.length - a.length);
    if (isDefaultPaths) {
        _secretsCache = { sig, secrets };
    }
    return secrets;
}

export function redactSensitiveText(text, customSecrets = null) {
    if (typeof text !== "string" || text.length < 8) return text;
    if (text.startsWith("data:") && text.includes(";base64,")) return text;

    let out = text;
    const secrets = customSecrets ?? loadKnownSecrets();

    // 1. Exact known-secret replacement
    for (const sec of secrets) {
        if (sec && out.includes(sec)) {
            out = out.split(sec).join("[REDACTED_SECRET]");
        }
    }

    // 2. PEM private key blocks
    out = out.replace(
        /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----/g,
        "[REDACTED_PRIVATE_KEY]"
    );

    // 3. Well-known API key / token prefixes
    out = out.replace(/\bsk-(?:ant-|proj-|svcacct-|live-|test-)?[A-Za-z0-9_-]{16,}\b/g, "[REDACTED_API_KEY]");
    out = out.replace(/\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b/g, "[REDACTED_GITHUB_TOKEN]");
    out = out.replace(/\bgithub_pat_[A-Za-z0-9_]{20,}\b/g, "[REDACTED_GITHUB_TOKEN]");
    out = out.replace(/\bAIza[0-9A-Za-z_-]{35}\b/g, "[REDACTED_GOOGLE_KEY]");
    out = out.replace(/\bAKIA[0-9A-Z]{16}\b/g, "[REDACTED_AWS_KEY]");
    out = out.replace(/\bxox[baprs]-[A-Za-z0-9-]{10,}\b/g, "[REDACTED_SLACK_TOKEN]");
    out = out.replace(/\bglpat-[A-Za-z0-9_-]{20,}\b/g, "[REDACTED_GITLAB_TOKEN]");
    out = out.replace(/\bhf_[A-Za-z0-9]{24,}\b/g, "[REDACTED_HF_TOKEN]");

    // 4. JSON / YAML / Python dict key-value pairs for explicit secret field names
    //    Strictly match token-safe characters ([A-Za-z0-9._~+/=-]) and unescaped quotes so we never match
    //    code expressions (like `prov.get("apiKey")`) or eat `\"` inside JSON-serialized strings!
    out = out.replace(
        /((?<!\\)["'](?:apiKey|api_key|app_secret|client_secret|access_token|refresh_token|id_token|cpolar_authtoken|ngrok_authtoken|natapp_authtoken|ngrokToken|natappToken|phone_bridge_token|private_key|secret_key|password|passwd)(?<!\\)["']\s*:\s*(?<!\\)["'])([A-Za-z0-9._~+/=-]{8,})((?<!\\)["'])/gi,
        (match, pre, val, post) => {
            const v = val.trim();
            if (v.startsWith("$") || v.startsWith("!") || v.startsWith("[REDACTED") || SAFE_PLACEHOLDERS.has(v.toLowerCase())) {
                return match;
            }
            return `${pre}[REDACTED_SECRET]${post}`;
        }
    );

    // 5. Auth.json style `"key": "..."` when value is a compact credential token (>= 16 chars, no whitespace/slashes)
    out = out.replace(
        /((?<!\\)["']key(?<!\\)["']\s*:\s*(?<!\\)["'])([A-Za-z0-9._~+/=-]{16,})((?<!\\)["'])/g,
        (match, pre, val, post) => {
            if (val.startsWith("[REDACTED") || SAFE_PLACEHOLDERS.has(val.toLowerCase())) return match;
            return `${pre}[REDACTED_SECRET]${post}`;
        }
    );

    // 6. Authorization / Bearer / API-Key headers
    out = out.replace(
        /((?:Authorization|authorization|X-Pix-Token|x-api-key)\s*(?<!\\)["']?\s*[:=]\s*(?<!\\)["']?(?:Bearer\s+)?)([A-Za-z0-9._~+/=-]{12,})/g,
        (match, pre, val) => {
            if (val.startsWith("[REDACTED") || val.startsWith("$")) return match;
            return `${pre}[REDACTED_TOKEN]`;
        }
    );

    // 7. .env / shell variable assignments (e.g. OPENAI_API_KEY=..., FEISHU_APP_SECRET=...)
    //    Only match contiguous token characters ([A-Za-z0-9._~+/=-]{12,}), NEVER code expressions with `()`, `\`, etc.
    out = out.replace(
        /(\b[A-Za-z0-9_]*(?:API_KEY|SECRET_KEY|APP_SECRET|CLIENT_SECRET|ACCESS_TOKEN|REFRESH_TOKEN|AUTH_TOKEN|PRIVATE_KEY|PASSWORD|PASSWD)\s*=\s*(?<!\\)["']?)([A-Za-z0-9._~+/=-]{12,})((?<!\\)["']?)/gi,
        (match, pre, val, post) => {
            if (val.startsWith("$") || val.startsWith("[REDACTED") || SAFE_PLACEHOLDERS.has(val.toLowerCase())) {
                return match;
            }
            return `${pre}[REDACTED_SECRET]${post}`;
        }
    );

    return out;
}

export function redactValueDeep(value, customSecrets = null) {
    if (typeof value === "string") {
        const trimmed = value.trim();
        // If this string is a serialized JSON object/array (e.g. `function_call.arguments` in OpenAI Responses API),
        // parse -> redact inner values -> JSON.stringify so JSON escaping can NEVER be corrupted!
        if (
            (trimmed.startsWith("{") && trimmed.endsWith("}")) ||
            (trimmed.startsWith("[") && trimmed.endsWith("]"))
        ) {
            try {
                const parsed = JSON.parse(value);
                if (parsed && typeof parsed === "object") {
                    const inner = redactValueDeep(parsed, customSecrets);
                    if (!inner.changed) return { value, changed: false };
                    return { value: JSON.stringify(inner.value), changed: true };
                }
            } catch {
                // Not valid JSON; fall through to plain string redaction
            }
        }
        const next = redactSensitiveText(value, customSecrets);
        return { value: next, changed: next !== value };
    }
    if (Array.isArray(value)) {
        let anyChanged = false;
        const nextArr = value.map((item) => {
            const res = redactValueDeep(item, customSecrets);
            if (res.changed) anyChanged = true;
            return res.value;
        });
        return { value: anyChanged ? nextArr : value, changed: anyChanged };
    }
    if (value && typeof value === "object") {
        // Skip inline binary media blocks ({ type: "image", data: "...", mimeType: "..." })
        if ((value.type === "image" || value.type === "input_image" || value.type === "input_file") && (value.data || value.image_url || value.file_data)) {
            return { value, changed: false };
        }
        let anyChanged = false;
        const nextObj = {};
        for (const [k, v] of Object.entries(value)) {
            if (SKIP_PAYLOAD_KEYS.has(k)) {
                nextObj[k] = v;
                continue;
            }
            const res = redactValueDeep(v, customSecrets);
            if (res.changed) anyChanged = true;
            nextObj[k] = res.value;
        }
        return { value: anyChanged ? nextObj : value, changed: anyChanged };
    }
    return { value, changed: false };
}

export function sanitizeUnsupportedInputFiles(payload) {
    if (!payload || typeof payload !== "object") return { payload, changed: false };
    const modelId = String(payload.model || "");
    // Only Gemini models accept inline `data:video/*` and `data:audio/*` inside Responses `input_file`.
    // GPT / o-series / Claude models reject `data:video/*` and `data:audio/*` in `input_file` with 400 invalid_value.
    if (/gemini/i.test(modelId) || !Array.isArray(payload.input)) {
        return { payload, changed: false };
    }
    let changed = false;
    const nextInput = payload.input.map((item) => {
        if (!item || typeof item !== "object" || !Array.isArray(item.content)) return item;
        let itemChanged = false;
        const nextContent = item.content.map((blk) => {
            if (
                blk &&
                typeof blk === "object" &&
                blk.type === "input_file" &&
                typeof blk.file_data === "string" &&
                /^data:(?:video|audio)\//i.test(blk.file_data)
            ) {
                itemChanged = true;
                changed = true;
                const mime = blk.file_data.slice(5, blk.file_data.indexOf(";")) || "media";
                return {
                    type: "input_text",
                    text: `[Attached ${mime} file omitted because model "${modelId}" does not support raw ${mime} in input_file; use mcp__pix_artifacts__analyze_media to inspect audio/video files.]`,
                };
            }
            return blk;
        });
        return itemChanged ? { ...item, content: nextContent } : item;
    });
    return changed ? { payload: { ...payload, input: nextInput }, changed: true } : { payload, changed: false };
}

export default function (pi) {
    pi.on("tool_result", (event) => {
        if (!isSensitiveFilterEnabled()) return;
        const secrets = loadKnownSecrets();
        let changed = false;
        let nextContent = event.content;
        if (Array.isArray(event.content)) {
            const res = redactValueDeep(event.content, secrets);
            if (res.changed) {
                changed = true;
                nextContent = res.value;
            }
        }
        let nextStructured = event.structuredContent;
        if (event.structuredContent !== undefined) {
            const sRes = redactValueDeep(event.structuredContent, secrets);
            if (sRes.changed) {
                changed = true;
                nextStructured = sRes.value;
            }
        }
        if (changed) {
            return {
                content: nextContent,
                ...(event.structuredContent !== undefined ? { structuredContent: nextStructured } : {}),
            };
        }
    });

    pi.on("before_provider_request", (event) => {
        if (!event.payload || typeof event.payload !== "object") return;
        let curPayload = event.payload;
        let anyChanged = false;
        const mediaSan = sanitizeUnsupportedInputFiles(curPayload);
        if (mediaSan.changed) {
            curPayload = mediaSan.payload;
            anyChanged = true;
        }
        if (isSensitiveFilterEnabled()) {
            const secrets = loadKnownSecrets();
            const res = redactValueDeep(curPayload, secrets);
            if (res.changed) {
                curPayload = res.value;
                anyChanged = true;
            }
        }
        if (anyChanged) {
            return curPayload;
        }
    });
}
