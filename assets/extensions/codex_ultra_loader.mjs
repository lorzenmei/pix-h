// Pix's process-local Node --import preload, not a Pi extension. Pi's UI/session
// level is `ultra`; the Codex provider gets only an existing native effort.
import { readFileSync, realpathSync } from "node:fs";
import * as nodeModule from "node:module";
import { basename, dirname, join } from "node:path";
import { pathToFileURL } from "node:url";
import { isCodexGptReasoningModel } from "./codex_ultra_scope.mjs";

const AGENT = "@earendil-works/pi-coding-agent";
const AI = "@earendil-works/pi-ai";
const NATIVE = ["minimal", "low", "medium", "high", "xhigh", "max"];

function readOptIns(raw) {
    try {
        const value = JSON.parse(raw ?? "null");
        if (value && typeof value === "object" && !Array.isArray(value)) {
            const entries = Object.entries(value);
            if (entries.every(([id, effort]) => id && NATIVE.includes(effort))) return new Map(entries);
        }
    } catch { /* Invalid catalog input disables the hooks. */ }
    return null;
}
const rawOptIns = process.env.PIX_CODEX_ULTRA_MODELS;
delete process.env.PIX_CODEX_ULTRA_MODELS; // The spawned shell/tools must not inherit the catalog.
const optIns = readOptIns(rawOptIns);

// Called by both the patched Pi level list and the patched Codex serializer.
// The catalog value is a *wire* effort: require a stock supported level that
// actually serializes to it (e.g. `minimal: "low"` is not evidence for minimal).
export function getCodexUltraEffort(model) {
    if (!isCodexGptReasoningModel(model)) return null;
    const effort = optIns?.get(model.id);
    if (!effort) return null;
    for (const level of NATIVE) {
        const mapped = model.thinkingLevelMap?.[level];
        if (mapped === null || (mapped === undefined && (level === "xhigh" || level === "max"))) continue;
        if ((mapped ?? level) === effort) return effort;
    }
    return null;
}

// Defend imported transcripts with Ultra in providerThinkingLevel. Pi replays
// that field only for matching provider, API, and model.
export function normalizeCodexUltraHistory(model, context) {
    if (!isCodexGptReasoningModel(model) || !model.compat?.supportsMidConvoEffort) return context;
    const isUltraReplay = msg => msg.role === "assistant" && msg.providerThinkingLevel === "ultra"
        && msg.provider === model.provider && msg.api === model.api && msg.model === model.id;
    if (!context.messages.some(isUltraReplay)) return context;
    const effort = getCodexUltraEffort(model) ?? undefined;
    return { ...context, messages: context.messages.map(msg =>
        isUltraReplay(msg) ? { ...msg, providerThinkingLevel: effort } : msg) };
}

const read = file => readFileSync(file, "utf8");
function requireShape(verified) {
    if (!verified) throw new Error("Unrecognized Pi Ultra runtime shape");
}
function replaceOnce(source, pattern, replacement) {
    const match = pattern.exec(source);
    requireShape(match && !pattern.test(source.slice(match.index + match[0].length)));
    return source.replace(pattern, replacement);
}
const compact = source => source.replace(/\s+/g, "");
const scopeURL = new URL("./codex_ultra_scope.mjs", import.meta.url).href;
const helperImport = `import {isCodexGptReasoningModel as pixCodexGptScope} from ${JSON.stringify(scopeURL)};` +
    `import {getCodexUltraEffort as pixCodexUltraEffort,normalizeCodexUltraHistory as pixCodexUltraHistory} from ${JSON.stringify(import.meta.url)};`;

function patchModels(source) {
    const code = compact(source);
    requireShape(code.includes(`EXTENDED_THINKING_LEVELS=["off",${NATIVE.map(x => JSON.stringify(x)).join(",")}]`));
    const clamp = /(function clampThinkingLevel\((model\d*),\s*level\)\s*\{\s*(?:const|let) availableLevels\s*=\s*getSupportedThinkingLevels\(\2\);\s*if\s*\(availableLevels\.includes\(level\)\)\s*return level;)/;
    // Recover stale ChatGPT Ultra selections; other models use Pi's stock clamp.
    source = replaceOnce(source, clamp, (prefix, _, model) => `${prefix}if(level==="ultra"&&pixCodexGptScope(${model}))` +
        `return availableLevels.findLast(candidate=>${model}.thinkingLevelMap?.[candidate]!=="ultra")??"off";`);
    return helperImport + replaceOnce(source, /function getSupportedThinkingLevels\((model\d*)\)\s*\{/, (_, model) =>
        `function getSupportedThinkingLevels(${model}){const levels=pixCodexStockThinkingLevels(${model});` +
        `return pixCodexUltraEffort(${model})===null?levels:[...levels,"ultra"];}` +
        `function pixCodexStockThinkingLevels(${model}){`);
}

function patchWire(source) {
    const code = compact(source);
    // Verify the same resolver is used for the top-level effort and for
    // configuration_update, and that the latter receives the resolved value.
    requireShape(code.includes('clampedReasoning=options?.reasoning?clampThinkingLevel(model,options.reasoning):"off"'));
    requireShape(code.includes('reasoningEffort=clampedReasoning!=="off"?clampedReasoning:model.reasoning?"none":'));
    const midConvoGuard = '!model.compat?.supportsMidConvoEffort||options?.reasoningEffort===';
    const resolve = 'returnresolveReasoningEffort(model,options.reasoningEffort)??';
    const midConvo = 'functiongetConfigurationUpdateEffort(model,options){';
    requireShape(code.includes(`${midConvo}if(${midConvoGuard}undefined)returnundefined;${resolve}undefined;}`) ||
        code.includes(`${midConvo}if(!(${midConvoGuard}void0))${resolve}void0}`));
    requireShape(code.includes('configurationUpdateEffort=getConfigurationUpdateEffort(model,options)'));
    requireShape(code.includes('buildRequestBody(model,normalizedContext,options,codexSessionId,grammarToolInputProperties,configurationUpdateEffort)'));
    requireShape(/effort=configurationUpdateEffort===(undefined|void0)\?resolveReasoningEffort\(model,options\.reasoningEffort\):CONFIGURATION_UPDATE_REQUEST_EFFORT/.test(code));
    requireShape(code.includes('body.reasoning={effort,summary:options.reasoningSummary??"auto"'));
    requireShape(/toolOptions:\{strict:null,supportsStrictMode,supportsOpenAIGrammarTools,?\},configurationUpdateEffort,?\}\)/.test(code));
    const resolver = /function resolveReasoningEffort\(model,\s*reasoningEffort\)\s*\{(?=[^}]*reasoningEffort\s*===\s*"none")/;
    source = replaceOnce(source, resolver, prefix => `${prefix}if(!pixCodexGptScope(model))return pixCodexStockReasoningEffort(model,reasoningEffort);` +
        'if(reasoningEffort==="ultra")return pixCodexUltraEffort(model);' +
        'const effort=pixCodexStockReasoningEffort(model,reasoningEffort);return effort==="ultra"?null:effort;}' +
        'function pixCodexStockReasoningEffort(model,reasoningEffort){');
    // Pi's default off branch bypasses the resolver when no effort was supplied.
    const implicitOff = /(model\.reasoning\s*&&\s*model\.thinkingLevelMap\?\.off\s*!==\s*null)(?=\s*(?:\)\s*\{|&&\s*\()\s*body\.reasoning\s*=\s*\{\s*effort:\s*model\.thinkingLevelMap\?\.off\s*\?\?\s*"none")/;
    source = replaceOnce(source, implicitOff, '$1&&(!pixCodexGptScope(model)||model.thinkingLevelMap?.off!=="ultra")');
    source = replaceOnce(source, /convertResponsesMessages\(model,\s*context,\s*CODEX_TOOL_CALL_PROVIDERS,/, 'convertResponsesMessages(model,pixCodexUltraHistory(model,context),CODEX_TOOL_CALL_PROVIDERS,');
    return helperImport + source;
}

function patchArgs(source) {
    // Syntax acceptance only; the selected model's clamp is authoritative.
    // Don't add Ultra to the global list/help (there may be no eligible model).
    return replaceOnce(source, /function isValidThinkingLevel\(level\)\s*\{\s*return VALID_THINKING_LEVELS\.includes\(level\)/,
        'function isValidThinkingLevel(level){return level==="ultra"||VALID_THINKING_LEVELS.includes(level)');
}
function patchSession(source) {
    // The clamped session log can store Ultra; a global Pi setting cannot.
    return replaceOnce(source, /options\.persist\s*(&&|\)\s*\{\s*)this\.settingsManager\.setDefaultThinkingLevel\(level\)/,
        (_, suffix) => `options.persist&&level!=="ultra"${suffix}this.settingsManager.setDefaultThinkingLevel(level)`);
}

function bundledFiles(entry) {
    const dir = dirname(entry);
    const runtime = basename(entry) === "cli.js" ? join(dir, "cli-runtime.js") : entry;
    if (runtime !== entry) requireShape(read(entry).includes('createRequire(import.meta.url)("./cli-runtime.js")'));
    const mainPath = /import\s*\{configureHttpDispatcher,main\}\s*from"(\.\/chunks\/chunk-[A-Z0-9]+\.js)"/.exec(read(runtime))?.[1];
    requireShape(mainPath);
    const main = join(dir, mainPath);
    function chunkImport(source, names) {
        const imports = [...source.matchAll(/\bimport\s*\{([\w,]+)\}\s*from"(\.\/chunk-[A-Z0-9]+\.js)"/g)]
            .filter(([, bindings]) => names.every(name => bindings.split(",").includes(name)));
        requireShape(imports.length === 1);
        return join(dirname(main), imports[0][2]);
    }
    const mainSource = read(main);
    const models = chunkImport(mainSource, ["getSupportedThinkingLevels", "clampThinkingLevel"]);
    const provider = read(chunkImport(mainSource, ["ModelRuntime", "streamSimple"]));
    const wirePath = /openAICodexResponsesApi=\(\)=>lazyApi\(\(\)=>import\("(\.\/openai-codex-responses-[A-Z0-9]+\.js)"\)\)/.exec(provider)?.[1];
    requireShape(wirePath && /function openaiCodexProvider\(\)\{return createProvider\(\{id:"openai-codex",[^\n]*?api:openAICodexResponsesApi\(\)\}\)\}/.test(provider));
    const wire = join(dirname(main), wirePath);
    requireShape(chunkImport(read(wire), ["clampThinkingLevel"]) === models);
    return { models, wire, args: main, session: main };
}

function unbundledFiles(entry) {
    const dist = dirname(entry);
    const main = join(dist, "main.js");
    const args = join(dist, "cli", "args.js");
    const session = join(dist, "core", "agent-session.js");
    requireShape(read(entry).includes('import { main } from "./main.js";') && read(main).includes('parseArgs, printHelp } from "./cli/args.js";'));
    requireShape(read(session).includes('getSupportedThinkingLevels,') && read(session).includes(`from "${AI}/compat";`));
    const manifest = nodeModule.findPackageJSON?.(AI, pathToFileURL(session));
    requireShape(manifest);
    const pkg = JSON.parse(read(manifest));
    requireShape(pkg.name === AI && pkg.exports?.["."].import === "./dist/index.js" && pkg.exports?.["./compat"].import === "./dist/compat.js");
    const ai = join(dirname(manifest), "dist");
    requireShape(read(join(ai, "compat.js")).includes('export * from "./index.js";') && read(join(ai, "index.js")).includes('export * from "./models.js";'));
    const provider = read(join(ai, "providers", "openai-codex.js"));
    requireShape(provider.includes('import { openAICodexResponsesApi } from "../api/openai-codex-responses.lazy.js";') &&
        provider.includes('api: openAICodexResponsesApi(),'));
    requireShape(read(join(ai, "providers", "all.js")).includes('import { openaiCodexProvider } from "./openai-codex.js";'));
    requireShape(read(join(ai, "api", "openai-codex-responses.lazy.js")).includes('lazyApi(() => import("./openai-codex-responses.js"))'));
    const wire = join(ai, "api", "openai-codex-responses.js");
    requireShape(read(wire).includes('import { clampThinkingLevel } from "../models.js";'));
    return { models: join(ai, "models.js"), wire, args, session };
}

// Preflight all required patches before registering any. In particular, an
// unknown/missing Codex wire module must not enable even CLI/session support.
function prepare(entry) {
    entry = realpathSync(entry);
    const dir = dirname(entry);
    const bundled = basename(dir) === "bundle" && basename(dirname(dir)) === "dist";
    requireShape(bundled || basename(dir) === "dist");
    requireShape((bundled ? ["cli.js", "cli-runtime.js", "rpc-entry.js"] : ["cli.js", "rpc-entry.js"]).includes(basename(entry)));
    requireShape(JSON.parse(read(join(bundled ? dirname(dirname(dir)) : dirname(dir), "package.json"))).name === AGENT);
    const files = bundled ? bundledFiles(entry) : unbundledFiles(entry);
    const patches = new Map();
    for (const [file, transform] of [[files.wire, patchWire], [files.models, patchModels], [files.args, patchArgs], [files.session, patchSession]]) {
        const url = pathToFileURL(realpathSync(file)).href;
        const original = patches.get(url)?.original ?? read(file);
        patches.set(url, { original, source: transform(patches.get(url)?.source ?? original) });
    }
    return patches;
}

// Also callable by an offline diagnostic harness before importing Pi modules.
export function installCodexUltraHooks(entry = process.argv[1]) {
    // An explicit {} opts into safe fallback for saved Ultra sessions only.
    if (!entry || !optIns || typeof nodeModule.registerHooks !== "function") return undefined;
    let patches;
    try {
        patches = prepare(entry);
    } catch {
        return undefined; // Stock Pi on unsupported layouts/builds.
    }
    return nodeModule.registerHooks({
        load(url, context, nextLoad) {
            const result = nextLoad(url, context);
            const patch = patches.get(url);
            if (!patch) return result;
            // Don't partially activate if installation changed after preflight.
            const original = typeof result.source === "string" ? result.source : result.source && Buffer.from(result.source).toString("utf8");
            if (result.format !== "module" || original !== patch.original) throw new Error("Pi Ultra runtime changed after preflight");
            return { ...result, source: patch.source };
        },
    });
}

installCodexUltraHooks();
