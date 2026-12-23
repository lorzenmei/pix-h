import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, test } from 'node:test';

const root = mkdtempSync(join(tmpdir(), 'pix-subagent-watchdog-'));
process.env.PIX_CONFIG_FILE = join(root, 'config.json');
process.env.PIX_SUBAGENT_UI_DIR = join(root, 'subagent');
delete process.env.PIX_REQUEST_COORDINATOR_URL;
delete process.env.PIX_REQUEST_COORDINATOR_TOKEN;
delete process.env.PIX_EXECUTION_RESOURCE_SETTINGS_FILE;
process.env.PIX_EXECUTION_RESOURCE_SETTINGS = JSON.stringify({ retry_max_attempts: 1 });

// Replace only the asynchronous admission boundary. Run the real tool registry,
// subagent lifecycle, retry, watchdog and snapshot code under the test clock.
const extensionUrl = new URL('../assets/extensions/subagents.mjs', import.meta.url).href;
const coordinatorUrl = new URL('../assets/extensions/request_coordinator.mjs', import.meta.url).href;
const stub = `data:text/javascript,${encodeURIComponent(`
export * from ${JSON.stringify(coordinatorUrl)};
export const acquireRequestSlot = (...args) => globalThis.pixTestSubagentAdmission(...args);
`)}`;
const hooks = registerHooks({ resolve(specifier, context, next) {
    return specifier === './request_coordinator.mjs' && context.parentURL === extensionUrl
        ? next(stub, context) : next(specifier, context);
} });
const { default: subagents, closeAllSubagents } = await import(extensionUrl);
hooks.deregister();
after(() => rmSync(root, { recursive: true, force: true }));

const untilAbort = (signal) => new Promise((resolve) => {
    if (signal.aborted) resolve();
    else signal.addEventListener('abort', resolve, { once: true });
});
const done = (content = [{ type: 'text', text: 'A complete final report.' }], stopReason = 'stop') => ({
    type: 'done', message: { role: 'assistant', content, stopReason },
});
const acceptedTool = done([{ type: 'toolCall', id: 'test-tool', name: 'read', arguments: { path: 'fixture' } }], 'toolUse');
const flush = () => new Promise((resolve) => setImmediate(resolve));
const defer = () => Promise.withResolvers();

function fixture(t, streamSimple) {
    t.mock.timers.enable({ apis: ['Date', 'setTimeout', 'setInterval'], now: 1_000_000 });
    t.mock.method(performance, 'now', () => Date.now() - 1_000_000);
    t.after(() => { closeAllSubagents(); delete globalThis.pixTestSubagentAdmission; });
    const tools = new Map();
    const released = [];
    const grant = () => ({ release: async (report) => released.push(report) });
    globalThis.pixTestSubagentAdmission = async () => grant();
    subagents({ registerTool: (def) => tools.set(def.name, def), on() {} });
    const ctx = {
        model: { provider: 'mock', id: 'fixture', api: 'openai-completions' },
        cwd: root,
        tools: [{ name: 'read' }],
        sessionManager: { getSessionFile: () => join(root, `${t.name}.jsonl`) },
        modelRegistry: { streamSimple },
    };
    const execute = async (name, params, updates = [], signal) => {
        const result = await tools.get(`subagent_${name}`).execute('test', params, signal, (update) => {
            updates.push(update.content[0].text);
        }, ctx);
        return JSON.parse(result.content[0].text);
    };
    const advance = async (seconds) => {
        for (let ms = 0; ms < seconds * 1000; ms += 5000) {
            t.mock.timers.tick(Math.min(5000, seconds * 1000 - ms));
            await flush();
        }
    };
    const snapshot = (id) => readFileSync(join(root, 'subagent', 'agents', `${id}.json`), 'utf8');
    const waits = (updates, phase) => updates.filter((line) => line.includes(`SUBAGENT_WAIT phase=${phase}`));
    return { ctx, execute, advance, waits, grant, released, snapshot };
}

test('long admission beats the outer guard without spending the first-output budget', { timeout: 5000 }, async (t) => {
    const route = defer(), admission = defer(), firstOutput = defer(), finish = defer();
    let acquired = 0, providerStarted = 0;
    const f = fixture(t, async function* (model, _context, { signal }) {
        assert.equal(model.api, 'openai-completions');
        providerStarted++;
        yield { type: 'start' };
        await firstOutput.promise;
        assert.equal(signal.aborted, false);
        yield { type: 'toolcall_delta', contentIndex: 0, delta: '{"path":' };
        await finish.promise;
        assert.equal(signal.aborted, false);
        yield done();
    });
    const physical = f.ctx.model;
    f.ctx.model = { ...physical, api: 'pi-virtual' };
    f.ctx.modelRegistry.resolveModel = () => route.promise;
    globalThis.pixTestSubagentAdmission = ({ model }) => {
        assert.equal(model, physical);
        acquired++;
        return admission.promise;
    };
    const updates = [];
    const result = f.execute('run', { task: 'Check', keep_alive: true }, updates);
    await flush();
    const id = updates[0].match(/\[(sub_\w+)\]/)[1];
    const pending = f.snapshot(id);
    await f.advance(30);
    assert.equal(acquired, 0);
    assert.equal(f.waits(updates, 'admission').length, 0, 'routing is not admission');
    route.resolve({ model: physical });
    await flush();
    assert.equal(acquired, 1);
    await f.advance(645);
    assert.equal(providerStarted, 0);
    assert.equal(f.released.length, 0, 'admission pings did not hoist or release a lease');
    assert.equal(f.waits(updates, 'admission').length, 43);
    assert.equal(f.waits(updates, 'stream').length, 0);
    assert.equal(f.snapshot(id), pending);

    admission.resolve(f.grant());
    await flush();
    await f.advance(235);
    assert.equal(providerStarted, 1);
    assert.equal(f.waits(updates, 'admission').length, 43);
    assert.ok(f.waits(updates, 'stream').length >= 15);
    assert.equal(f.snapshot(id), pending, 'start-only events and wait pings may not alter history');
    firstOutput.resolve();
    await flush();
    const progressed = f.snapshot(id);
    assert.equal(JSON.parse(progressed).updatedAt, Date.now());
    await f.advance(400);
    assert.equal(f.snapshot(id), progressed);
    finish.resolve();
    assert.equal((await result).ok, true);
    assert.equal(f.released.length, 1);
    const count = updates.length;
    await f.advance(30);
    assert.equal(updates.length, count);
});

test('only starts, empty deltas and keepalives still stall at 240s per attempt, with one retry', { timeout: 5000 }, async (t) => {
    let attempts = 0, executed = 0;
    const signals = [];
    const f = fixture(t, async function* (_model, _context, { signal }) {
        attempts++;
        signals.push(signal);
        yield { type: 'start' };
        while (!signal.aborted) {
            await new Promise((resolve) => setTimeout(resolve, 5000));
            yield { type: 'toolcall_start', partial: acceptedTool.message };
            yield { type: 'thinking_delta', delta: '  ' };
            yield { type: 'text_delta', delta: '' };
            yield { type: 'toolcall_delta', delta: '\n' };
            yield { type: 'keepalive' };
        }
        yield acceptedTool; // A provider delivering a late terminal cannot trigger a tool after abort.
    });
    f.ctx.executeTool = async () => { executed++; };
    const updates = [];
    const result = f.execute('run', { task: 'Check' }, updates);
    await flush();
    await f.advance(235);
    assert.equal(signals[0].aborted, false);
    await f.advance(5);
    assert.equal(signals[0].reason, 'stream_stall_timeout');
    assert.equal(attempts, 2);
    assert.equal(f.released.length, 1);
    await f.advance(240);
    const reply = await result;
    assert.equal(reply.ok, false);
    assert.match(reply.error, /silent stall/);
    assert.equal(f.released.length, 2);
    assert.equal(executed, 0);
    assert.equal(updates.filter((line) => line.includes('240s; auto-retrying')).length, 1);
});

test('600s after real thinking output, retry keeps committed tool results without replaying them', { timeout: 5000 }, async (t) => {
    let attempts = 0, executed = 0;
    let stalledSignal;
    const f = fixture(t, async function* (_model, context, { signal }) {
        attempts++;
        if (attempts === 1) {
            yield acceptedTool;
        } else if (attempts === 2) {
            stalledSignal = signal;
            yield { type: 'thinking_delta', contentIndex: 0, delta: 'Reasoning about the result' };
            await new Promise((resolve) => setTimeout(resolve, 550_000));
            yield { type: 'thinking_end', contentIndex: 0, content: 'Reasoning about the result' };
            await untilAbort(signal);
            // Returning cleanly instead of throwing after signal abort is also a stall.
        } else {
            assert.equal(context.messages.filter((message) => message.role === 'toolResult').length, 1);
            assert.equal(f.released.length, 2, 'release the failed stream before retry');
            yield done();
        }
    });
    f.ctx.executeTool = async () => {
        executed++;
        return { result: { content: [{ type: 'text', text: 'File read' }] } };
    };
    const updates = [];
    const result = f.execute('run', { task: 'Check' }, updates);
    await flush();
    await f.advance(595);
    assert.equal(stalledSignal.aborted, false);
    await f.advance(5);
    assert.equal(stalledSignal.reason, 'stream_stall_timeout');
    assert.equal((await result).ok, true);
    assert.equal(attempts, 3);
    assert.equal(executed, 1);
    assert.equal(updates.filter((line) => line.includes('600s; auto-retrying')).length, 1);
});

test('parent abort beats the stream watchdog and holds the lease until terminal cleanup', { timeout: 5000 }, async (t) => {
    let attempts = 0, ended = false;
    const terminal = defer();
    const f = fixture(t, (_model, _context, { signal }) => ({
        async *[Symbol.asyncIterator]() {
            attempts++;
            await untilAbort(signal);
            yield acceptedTool;
        },
        async result() { ended = true; return terminal.promise; },
    }));
    const controller = new AbortController(), updates = [];
    const result = f.execute('run', { task: 'Check' }, updates, controller.signal);
    await flush();
    await f.advance(30);
    assert.ok(f.waits(updates, 'stream').length);
    controller.abort();
    await flush();
    assert.equal(ended, true);
    assert.equal(f.released.length, 0);
    const count = updates.length;
    await f.advance(650);
    assert.equal(updates.length, count, 'there is no keepalive during abort cleanup');
    terminal.resolve();
    assert.equal((await result).ok, false);
    assert.equal(f.released.length, 1);
    assert.equal(attempts, 1);
});

test('valid done stops the watchdog before a slow iterator and producer drain', { timeout: 5000 }, async (t) => {
    const finalEvent = defer(), iteratorDrain = defer(), producerDrain = defer();
    let attempts = 0, returnStarted = false, resultStarted = false, streamSignal;
    const f = fixture(t, (_model, _context, { signal }) => ({
        async *[Symbol.asyncIterator]() {
            attempts++;
            streamSignal = signal;
            try {
                yield { type: 'start' };
                await finalEvent.promise;
                yield done();
                await untilAbort(signal);
                throw new Error('unexpected post-terminal read');
            } finally {
                returnStarted = true;
                await iteratorDrain.promise;
            }
        },
        async result() { resultStarted = true; return producerDrain.promise; },
    }));
    const updates = [];
    const result = f.execute('run', { task: 'Check' }, updates);
    await flush();
    await f.advance(235); // The first-output deadline is about to expire.
    finalEvent.resolve();
    await flush();
    assert.equal(returnStarted, true, 'iteration exits on done instead of asking for another event');
    const count = updates.length;
    await f.advance(650);
    assert.equal(streamSignal.aborted, false, 'iterator drain is not a provider stall');
    assert.equal(updates.length, count);
    assert.equal(f.released.length, 0);
    iteratorDrain.resolve();
    await flush();
    assert.equal(resultStarted, true);
    assert.equal(f.released.length, 0, 'iterator exit does not prove producer cleanup');
    producerDrain.resolve();
    assert.equal((await result).output, 'A complete final report.');
    assert.equal(attempts, 1);
    assert.equal(f.released.length, 1);
});

test('iterator cleanup errors after done do not invalidate an accepted final', { timeout: 5000 }, async (t) => {
    let attempts = 0;
    const f = fixture(t, async function* () {
        attempts++;
        try { yield done(); }
        finally { throw new Error('socket hang up during cleanup'); }
    });
    const reply = await f.execute('run', { task: 'Check' });
    assert.equal(reply.ok, true);
    assert.equal(reply.output, 'A complete final report.');
    assert.equal(attempts, 1);
    assert.equal(f.released.length, 1);
});

test('native terminal failures are surfaced immediately without waiting for the watchdog', { timeout: 5000 }, async (t) => {
    const f = fixture(t, async function* () {
        yield { type: 'error', error: { stopReason: 'error', errorMessage: 'Provider rejected request' } };
    });
    const reply = await f.execute('run', { task: 'Check' });
    assert.equal(reply.ok, false);
    assert.equal(reply.error, 'Provider rejected request');
    assert.equal(f.released.length, 1);
});

test('close during admission discards a racing grant and cannot update a resumed worker', { timeout: 5000 }, async (t) => {
    let providerStarts = 0, oldSignal;
    const admission = defer();
    const f = fixture(t, async function* () { providerStarts++; yield done(); });
    globalThis.pixTestSubagentAdmission = ({ signal }) => {
        if (oldSignal) return f.grant();
        oldSignal = signal;
        return admission.promise;
    };
    const updates = [];
    const first = f.execute('spawn', { task: 'Check', run_in_background: false }, updates);
    await flush();
    await f.advance(15);
    const id = f.waits(updates, 'admission')[0].match(/agent=(sub_\w+)/)[1];
    assert.equal((await f.execute('close', { agent_id: id })).ok, true);
    assert.equal(oldSignal.aborted, true);
    assert.equal((await f.execute('send', { agent_id: id, message: 'Continue' })).ok, true);
    const resumed = f.snapshot(id), count = updates.length;
    await f.advance(30);
    admission.resolve(f.grant());
    await first;
    assert.equal(providerStarts, 1);
    assert.equal(f.released.length, 2);
    assert.equal(updates.length, count);
    assert.equal(f.snapshot(id), resumed);
});

test('wait returns at its own timeout and send observes only the prior active request while joining', { timeout: 5000 }, async (t) => {
    const finish = defer();
    let attempts = 0;
    const f = fixture(t, async function* () {
        if (++attempts === 1) {
            yield { type: 'text_delta', contentIndex: 0, delta: 'Initial output' };
            await finish.promise;
        }
        yield done();
    });
    const { agent_id } = await f.execute('spawn', { task: 'Check' });
    const waitUpdates = [], sendUpdates = [];
    const waited = f.execute('wait', { agent_ids: [agent_id], timeout_seconds: 320 }, waitUpdates);
    const sent = f.execute('send', { agent_id, message: 'Follow up' }, sendUpdates);
    await flush();
    await f.advance(320);
    assert.equal((await waited).results[0].status, 'running');
    assert.equal(waitUpdates.length, 21);
    assert.equal(f.waits(sendUpdates, 'stream').length, 21);
    await f.advance(20);
    assert.equal(waitUpdates.length, 21);
    assert.equal(attempts, 1);
    finish.resolve();
    assert.equal((await sent).ok, true);
    assert.equal(attempts, 2);
    const count = sendUpdates.length;
    await f.advance(30);
    assert.equal(sendUpdates.length, count);
});
