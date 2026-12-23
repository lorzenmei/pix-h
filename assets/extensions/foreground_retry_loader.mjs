// Process-local preload for Pix-H foreground RPC. Do not write Pi/user settings.
import { readFileSync, realpathSync } from 'node:fs';
import * as nodeModule from 'node:module';
import { basename, dirname, join } from 'node:path';
import { pathToFileURL } from 'node:url';

const MAX_RETRIES = 2;
const MAX_BACKOFF_MS = 5_000;
const clamp = (value, limit) => Number.isFinite(value)
    ? Math.max(0, Math.min(limit, Math.floor(value))) : limit;

export function limitForegroundAgentRetry(policy) {
    return {
        ...policy,
        maxRetries: clamp(policy.maxRetries, MAX_RETRIES),
        baseDelayMs: clamp(policy.baseDelayMs, MAX_BACKOFF_MS),
        maxAgentDelayMs: clamp(policy.maxAgentDelayMs, MAX_BACKOFF_MS),
    };
}

export function limitForegroundProviderRetry(policy) {
    // The native agent/summarizer owns retries. Do not multiply the attempt budget
    // through another SDK retry loop. Timeouts (including stream-idle) stay unchanged.
    return { ...policy, maxRetries: 0 };
}

export function patchSettingsSource(source) {
    const agent = /\bgetRetrySettings\(\)\s*\{(?=\s*return\s*\{\s*enabled:\s*this\.getRetryEnabled\(\),\s*maxRetries:)/g;
    const provider = /\bgetProviderRetrySettings\(\)\s*\{(?=\s*return\s*\{\s*timeoutMs:\s*this\.settings\.retry\?\.provider\?\.timeoutMs,\s*maxRetries:)/g;
    if (!/\bclass _?SettingsManager\b/.test(source) || [...source.matchAll(agent)].length !== 1
        || [...source.matchAll(provider)].length !== 1) return null;
    const helpers = `import {limitForegroundAgentRetry as pixLimitAgentRetry,limitForegroundProviderRetry as pixLimitProviderRetry} from ${JSON.stringify(import.meta.url)};`;
    return helpers + source
        .replace(agent, 'getRetrySettings(){return pixLimitAgentRetry(this.pixStockAgentRetry());}pixStockAgentRetry(){')
        .replace(provider, 'getProviderRetrySettings(){return pixLimitProviderRetry(this.pixStockProviderRetry());}pixStockProviderRetry(){');
}

export function installForegroundRetryHooks(entry = process.argv[1]) {
    if (!entry || typeof nodeModule.registerHooks !== 'function') return undefined;
    let dir, bundle;
    try {
        entry = realpathSync(entry);
        dir = dirname(entry);
        bundle = basename(dir) === 'bundle' && basename(dirname(dir)) === 'dist';
        if ((!bundle && basename(dir) !== 'dist') || !['cli.js', 'cli-runtime.js', 'rpc-entry.js'].includes(basename(entry))) return undefined;
        const manifest = join(bundle ? dirname(dirname(dir)) : dirname(dir), 'package.json');
        const pkg = JSON.parse(readFileSync(manifest, 'utf8'));
        if (!['@earendil-works/pi-coding-agent', '@mariozechner/pi-coding-agent'].includes(pkg.name)) return undefined;
    } catch { return undefined; }
    const settingsUrl = pathToFileURL(join(dir, 'core', 'settings-manager.js')).href;
    const chunks = pathToFileURL(join(dir, 'chunks')).href + '/';
    return nodeModule.registerHooks({
        load(url, context, nextLoad) {
            const result = nextLoad(url, context);
            if (result.format !== 'module' || !result.source) return result;
            if (bundle ? !url.startsWith(chunks) || !/^chunk-[\w-]+\.js$/.test(url.slice(chunks.length)) : url !== settingsUrl) return result;
            // Transform the source returned by the previous hook (e.g. Codex Ultra),
            // not a fresh file read. Unknown Pi layouts keep their native settings.
            const source = typeof result.source === 'string' ? result.source
                : ArrayBuffer.isView(result.source)
                    ? Buffer.from(result.source.buffer, result.source.byteOffset, result.source.byteLength)
                    : Buffer.from(result.source);
            if (!source.includes('getProviderRetrySettings()')) return result;
            const patched = patchSettingsSource(source.toString());
            return patched ? { ...result, source: patched } : result;
        },
    });
}

installForegroundRetryHooks();
