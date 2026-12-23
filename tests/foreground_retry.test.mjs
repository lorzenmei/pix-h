import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
import { registerHooks } from 'node:module';
import test from 'node:test';
import { limitForegroundAgentRetry, limitForegroundProviderRetry, patchSettingsSource } from '../assets/extensions/foreground_retry_loader.mjs';

const settings = `export class SettingsManager {
    constructor(settings) { this.settings = settings; }
    getRetryEnabled() { return this.settings.retry?.enabled ?? true; }
    getRetrySettings() { return { enabled: this.getRetryEnabled(), maxRetries: this.settings.retry?.maxRetries,
        baseDelayMs: this.settings.retry?.baseDelayMs, maxAgentDelayMs: this.settings.retry?.maxAgentDelayMs }; }
    getProviderRetrySettings() { return { timeoutMs: this.settings.retry?.provider?.timeoutMs,
        maxRetries: this.settings.retry?.provider?.maxRetries, maxRetryDelayMs: this.settings.retry?.provider?.maxRetryDelayMs }; }
}`;
const prefs = { retry: { enabled: true, maxRetries: 6, baseDelayMs: 5000, maxAgentDelayMs: 90000,
    provider: { timeoutMs: 77, maxRetries: 5, maxRetryDelayMs: 10 } } };

test('agent caps do not mutate preferences, enable retries or raise a smaller limit', () => {
    const low = { enabled: false, maxRetries: 0, baseDelayMs: 125, maxAgentDelayMs: 250 };
    assert.deepEqual(limitForegroundAgentRetry(low), low);
    const high = { enabled: true, maxRetries: 6, baseDelayMs: 45000, maxAgentDelayMs: 90000 };
    assert.deepEqual(limitForegroundAgentRetry(high), { enabled: true, maxRetries: 2, baseDelayMs: 5000, maxAgentDelayMs: 5000 });
    assert.equal(high.maxRetries, 6);
    assert.deepEqual(limitForegroundProviderRetry(prefs.retry.provider), { timeoutMs: 77, maxRetries: 0, maxRetryDelayMs: 10 });
    assert.equal(patchSettingsSource('class SettingsManager { getRetrySettings() {} }'), null);
});

for (const bundle of [false, true]) test(`foreground hook is process-local (${bundle ? 'bundle' : 'dist'})`, {
    skip: typeof registerHooks !== 'function',
}, () => {
    const dir = mkdtempSync(join(tmpdir(), 'pix-retry-'));
    try {
        writeFileSync(join(dir, 'package.json'), JSON.stringify({ type: 'module', name: '@earendil-works/pi-coding-agent' }));
        const root = join(dir, 'dist', ...(bundle ? ['bundle'] : []));
        const rel = bundle ? 'chunks/chunk-EXAMPLE.js' : 'core/settings-manager.js';
        mkdirSync(join(root, rel.split('/')[0]), { recursive: true });
        const source = bundle ? settings.replace('class SettingsManager', 'class _SettingsManager') + '\nexport { _SettingsManager as SettingsManager };' : settings;
        writeFileSync(join(root, rel), source);
        const entry = join(root, 'cli.js');
        writeFileSync(entry, `import { SettingsManager } from './${rel}';\nconst s=new SettingsManager(${JSON.stringify(prefs)});\nconsole.log(JSON.stringify([s.getRetrySettings(),s.getProviderRetrySettings()]));`);
        const loader = new URL('../assets/extensions/foreground_retry_loader.mjs', import.meta.url);
        const run = args => {
            const result = spawnSync(process.execPath, [...args, entry], { timeout: 5000, encoding: 'utf8' });
            assert.equal(result.status, 0, result.stderr);
            return JSON.parse(result.stdout);
        };
        const [agent, provider] = run([`--import=${loader.href}`]);
        assert.deepEqual(agent, { enabled: true, maxRetries: 2, baseDelayMs: 5000, maxAgentDelayMs: 5000 });
        assert.deepEqual(provider, { timeoutMs: 77, maxRetries: 0, maxRetryDelayMs: 10 });
        assert.equal(run([])[0].maxRetries, 6);
        assert.equal(readFileSync(join(root, rel), 'utf8'), source);
    } finally { rmSync(dir, { recursive: true, force: true }); }
});
