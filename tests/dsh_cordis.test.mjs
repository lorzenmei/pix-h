import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { setTimeout as sleep } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';

const host = fileURLToPath(new URL('../src/dsh_sidecar/host.mjs', import.meta.url));
const options = { timeout: 15_000 };

function fixture(t, plan = false) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'pix-cordis-'));
  const file = path.join(dir, plan ? 'runtime-plan.json' : 'installed.json');
  const write = plugins => fs.writeFileSync(file, JSON.stringify({ plugins }));
  const log = path.join(dir, 'calls');
  fs.writeFileSync(log, '');
  let proc, origin, stderr = '';
  t.after(async () => {
    if (proc && proc.exitCode == null && !proc.signalCode) {
      const closed = once(proc, 'close');
      proc.kill('SIGKILL');
      await closed;
    }
    fs.rmSync(dir, { recursive: true, force: true });
  });
  const request = async (endpoint, data) => {
    const res = await fetch(origin + '/_pix/' + endpoint, {
      method: data ? 'POST' : 'GET', body: JSON.stringify(data), signal: AbortSignal.timeout(2500),
    });
    assert.equal(res.status, 200, `${endpoint}: ${stderr}`);
    return res.json();
  };
  const health = () => request('health');
  const waitFor = async (fn, attempts = 100) => {
    for (let i = 0; i < attempts; i++) {
      if (fn()) return;
      await sleep(20);
    }
    assert.fail(`Timed out: ${fn}; ${stderr}`);
  };
  return {
    dir, request, health, waitFor,
    calls: () => fs.readFileSync(log, 'utf8').trim().split(/\s+/).filter(Boolean),
    pkg(name, code, pkg = name) {
      const root = path.join(dir, 'node_modules', pkg);
      fs.mkdirSync(root, { recursive: true });
      fs.writeFileSync(path.join(root, 'index.mjs'), `import fs from 'node:fs';
        const mark = s => fs.appendFileSync(${JSON.stringify(log)}, s + ' ');\n${code}`);
      return { id: name, npm_name: name, enabled: true, version: '1', host_entry: 'index.mjs', package_path: pkg };
    },
    async start(plugins) {
      write(plugins);
      proc = spawn(process.execPath, [host], {
        cwd: dir, timeout: 12_000, killSignal: 'SIGKILL', windowsHide: true,
        env: { ...process.env, PIX_DSH_RUNTIME_DIR: dir, PIX_DSH_HOME: dir, PIX_DIR: dir, PI_AGENT_DIR: dir,
          PIX_DSH_PLAN_FILE: plan ? file : '', PIX_DSH_SIDECAR_PORT: '0' },
      });
      proc.stdout.on('data', data => {
        const match = /PIX_DSH_SIDECAR_PORT=(\d+)/.exec(data);
        if (match) origin = 'http://127.0.0.1:' + match[1];
      });
      proc.stderr.on('data', data => { stderr += data; });
      // Cold Node startup on Windows can take longer than a normal state update.
      await waitFor(() => origin, 400);
      return health();
    },
    async reload(plugins) {
      write(plugins);
      await request('reload', {});
      return health();
    },
  };
}

test('reverse declaration order, nested package, parent attribution and transitive hot reload', options, async t => {
  const f = fixture(t, true);
  const sentinel = f.pkg('parent', `mark('BAD-parent-import')`);
  fs.writeFileSync(path.join(f.dir, 'installed.json'), JSON.stringify({ plugins: [sentinel] }));
  const leaf = f.pkg('leaf', `export const inject = ['middle']; export function apply(ctx) {
    mark('leaf' + ctx.middle); ctx.onDispose(() => mark('-leaf'));
    ctx.commands.register({name:'demo',handler:() => ctx.get('middle')});
    ctx.webServer.register({path:'/leaf',handler: (req, res) => res.end('ok')});
  }`);
  const mid = f.pkg('mid', `export default {
    inject: {required:['base','commands','webServer.register'],optional:['absent']},
    apply(ctx) { mark('mid' + ctx.base); ctx.provide('middle', ctx.base); return () => mark('-mid') }
  }`, 'parent/node_modules/mid');
  const entries = [leaf, mid].map(pkg => ({ ...pkg, id: 'bundle-' + pkg.id, entry_id: pkg.id }));
  const group = { ...sentinel, installed_at: 2, enabled_at: 3, bundle_entries: entries };
  const pet = f.pkg('dsh-pet', `export function apply(ctx) {
    mark('pet'); ctx.effect(() => ctx.webServer.register({path:'/pet',handler(){}}));
    return () => mark('-pet');
  }`);
  const provider = f.pkg('provider', `export function apply(ctx, {n}) {
    mark('base' + n); ctx.provide('base', n); return () => mark('-base');
  }`);
  provider.config = { n: 1 };
  const list = [group, pet, provider];
  const h = await f.start(list);
  assert.deepEqual(f.calls(), ['pet', 'base1', 'mid1', 'leaf1']);
  const parent = h.plugins[0];
  assert.deepEqual(h.plugins.map(p => p.id), ['parent', 'dsh-pet', 'provider']);
  assert.equal(parent.status, 'running');
  assert.deepEqual([parent.version, parent.installed_at, parent.enabled_at], ['1', 2, 3]);
  assert.deepEqual(parent.bundle_entries.map(e => e.id), ['bundle-leaf', 'bundle-mid']);
  assert.deepEqual(parent.bundle_entries[1].provides, ['middle']);
  assert.deepEqual(parent.bundle_entries[1].requires, ['base', 'commands', 'webServer.register']);
  assert.deepEqual(h.plugins[2].provides, ['base']);
  assert.deepEqual(parent.routes, [{ path: '/leaf', kind: 'prefix' }]);
  assert.equal(h.commands[0].pluginId, 'parent');
  assert.equal(h.routes[0].pluginId, 'parent');
  await f.reload(list);
  provider.config.n = 2;
  await f.reload(list);
  assert.deepEqual(f.calls(), ['pet', 'base1', 'mid1', 'leaf1', '-leaf', '-mid', '-base', 'base2', 'mid2', 'leaf2']);
  assert.equal((await f.request('command', { name: '/demo' })).result, 2);
  provider.enabled = false;
  const disabled = await f.reload(list);
  assert.equal(disabled.plugins[0].status, 'blocked');
  assert.deepEqual(disabled.commands, []);
  assert.deepEqual(disabled.routes.map(r => r.path), ['/pet']);
  assert.deepEqual(f.calls().slice(-3), ['-leaf', '-mid', '-base']);
  provider.enabled = true;
  assert.equal((await f.reload(list)).plugins[0].status, 'running');
  await f.reload([group, pet]);
  assert.deepEqual(f.calls().slice(-6), ['base2', 'mid2', 'leaf2', '-leaf', '-mid', '-base']);
  assert.deepEqual(f.calls().filter(s => s.includes('pet')), ['pet']);
});

test('disabled, unsafe and failed declarations never import; parent reports diagnostics', options, async t => {
  const f = fixture(t);
  const group = f.pkg('wrapper', `mark('BAD-parent')`);
  const bad = f.pkg('bad', `mark('BAD-child')`);
  const client = f.pkg('client', `mark('BAD-client')`);
  group.bundle_entries = [
    { ...bad, enabled: false },
    { ...bad, error: 'bad patch' },
    { ...bad, package_path: '../node_modules/bad' },
    { ...bad, host_entry: '../bad/index.mjs' },
    { ...bad, package_path: 'wrapper' },
    { ...client, host_entry: '', client_entry: 'index.mjs' },
  ].map((p, i) => ({ ...p, id: 'bundle-' + i, entry_id: String(i) }));
  const h = await f.start([group, { ...group, id: 'empty', bundle_entries: [] }]);
  assert.deepEqual(f.calls(), []);
  const parent = h.plugins[0];
  assert.equal(parent.status, 'partial');
  assert.deepEqual(parent.bundle_entries.map(d => d.status), ['blocked', 'error', 'error', 'error', 'error', 'client-only']);
  assert.match(parent.failures.join(), /bad patch/);
  assert.equal(h.plugins[1].status, 'blocked');
  assert.ok(h.plugins[1].failures.length);
});

test('late inject runs in a child lifetime; service revocation preserves parent and permits rebind', options, async t => {
  const f = fixture(t);
  const cb = f.pkg('callback', `export function apply(ctx) {
    mark('root'); ctx.commands.register({name:'permanent'});
    ctx.inject({required:['late'],optional:['absent']}, sub => {
      mark('hook' + sub.late); ctx.commands.register({name:'dynamic'});
      ctx.on('check', () => mark('called')); ctx.provide('nested', ctx.get('late'));
      sub.onDispose(() => mark('-hook'));
    });
  }`);
  const late = f.pkg('late', `export function apply(ctx) {
    let revoke; ctx.on('start', n => {revoke = ctx.provide('late', n)});
    ctx.on('stop', () => revoke());
  }`);
  const dep = f.pkg('dependent', `export const inject = ['nested']; export function apply(ctx) {
    mark('dep' + ctx.nested); return () => mark('-dep');
  }`);
  const h = await f.start([dep, cb, late]);
  assert.deepEqual(f.calls(), ['root']);
  assert.deepEqual(h.plugins.map(p => p.status), ['blocked', 'partial', 'running']);
  assert.deepEqual(h.plugins[1].missing_capabilities, ['service:late']);
  const event = (event, data) => f.request('event', { event, data });
  await event('start', 7);
  await event('check');
  assert.deepEqual((await f.health()).plugins.map(p => p.status), ['running', 'running', 'running']);
  await event('stop');
  await event('check');
  assert.deepEqual((await f.health()).commands.map(c => c.name), ['permanent']);
  await event('start', 8);
  await event('check');
  assert.deepEqual(f.calls(), ['root', 'hook7', 'dep7', 'called', '-dep', '-hook', 'hook8', 'dep8', 'called']);
});

test('dependency cycles, missing required services and stalled starts never execute consumers or hold up startup', options, async t => {
  const f = fixture(t);
  const a = f.pkg('a', `export const inject=['b']; export function apply(ctx){ mark('BAD-a'); ctx.provide('a',1) }`);
  const b = f.pkg('b', `export const inject=['a']; export function apply(ctx){ mark('BAD-b'); ctx.provide('b',1) }`);
  const absent = f.pkg('absent', `export const inject={required:['commands','pendingTasks'],optional:['ok']};
    export function apply(ctx){ mark('BAD-missing') }`);
  const slow = f.pkg('slow', `export async function apply(ctx){ctx.provide('notYet', 1);await new Promise(()=>{})}`);
  const waiting = f.pkg('waiting', `export const inject=['notYet'];export function apply(){mark('BAD-early')}`);
  const pending = f.pkg('pending', `export function apply(ctx){ctx.effect(()=>new Promise(()=>{}))}`);
  const h = await f.start([a, b, absent, slow, waiting, pending]);
  assert.deepEqual(h.plugins.map(p => p.status), ['blocked', 'blocked', 'blocked', 'partial', 'blocked', 'partial']);
  assert.match(h.plugins[0].failures.join(), /cycle/);
  assert.match(h.plugins[1].failures.join(), /cycle/);
  assert.deepEqual(h.plugins[2].missing_capabilities, ['service:pendingTasks']);
  assert.deepEqual(f.calls(), []);
});

test('duplicate providers and failed starts roll back resources; late effects cannot outlive their scope', options, async t => {
  const f = fixture(t);
  const primary = f.pkg('primary', `export function apply(ctx){ctx.provide('svc', 'one')}`);
  const clash = f.pkg('clash', `export function apply(ctx){ctx.provide('svc', 'two');ctx.commands.register({name:'bad'})}`);
  const consumer = f.pkg('consumer', `export const inject=['svc'];export function apply(ctx){mark(ctx.svc)}`);
  const boom = f.pkg('broken', `export async function apply(ctx){
    ctx.provide('ghost', 1);ctx.on('check',()=>mark('BAD-event'));
    ctx.webServer.register({path:'/bad',handler(){}}); ctx.onDispose(()=>mark('undo'));
    ctx.effect(async()=>{await new Promise(r=>setTimeout(r,80));ctx.provide('ghost',2);return ()=>mark('late-undo')});
    await Promise.resolve();throw Error('broken startup');
  }`);
  const ghost = f.pkg('ghost', `export const inject=['ghost'];export function apply(){mark('BAD-ghost')}`);
  const h = await f.start([primary, clash, boom, consumer, ghost]);
  assert.deepEqual(h.plugins.map(p => p.status), ['running', 'error', 'error', 'running', 'blocked']);
  assert.match(h.plugins[1].failures.join(), /Duplicate service provider/);
  assert.deepEqual(h.commands, []);
  assert.deepEqual(h.routes, []);
  await f.waitFor(() => f.calls().includes('late-undo'));
  await f.request('event', { event: 'check' });
  assert.deepEqual(f.calls().sort(), ['late-undo', 'one', 'undo']);
  await f.reload([clash, consumer]);
  assert.deepEqual(f.calls().slice(-1), ['two']);
});

test('async providers publish only after successful completion; effect cleanups run once', options, async t => {
  const f = fixture(t);
  const awaited = f.pkg('awaited', `export const inject = ['api.value'];
    export function apply(ctx) {
      mark('read' + ctx.get('api.value'));
      return ctx.effect(() => () => mark('cleanup'));
    }`);
  const provider = f.pkg('async-provider', `export async function apply(ctx) {
    const api = {value:0}; ctx.provide('api', api);
    await new Promise(resolve => setTimeout(resolve, 20)); api.value = 1;
  }`);
  const broken = f.pkg('failed-effect', `export function apply(ctx) {
    ctx.effect(async () => {
      ctx.commands.register({name:'bad'}); ctx.provide('bad', 1); throw Error('failed effect');
    });
  }`);
  const h = await f.start([provider, awaited, broken]);
  assert.deepEqual(h.plugins.map(p => p.status), ['running', 'running', 'partial']);
  assert.deepEqual(h.plugins[2].provides, []);
  assert.deepEqual(h.commands, []);
  await f.reload([]);
  assert.deepEqual(f.calls(), ['read1', 'cleanup']);
});

test('replacing a required service on every activation is diagnosed instead of spinning', options, async t => {
  const f = fixture(t);
  const source = f.pkg('source', `export function apply(ctx) {
    let undo = ctx.provide('token', {});
    ctx.on('rotate', () => { undo(); undo = ctx.provide('token', {}) });
  }`);
  const loop = f.pkg('loop', `export const inject = ['token'];
    export function apply(ctx) { ctx.emit('rotate') }`);
  const h = await f.start([source, loop]);
  assert.equal(h.plugins[1].status, 'error');
  assert.match(h.plugins[1].failures.join(), /cycle/);
});

test('desktop-capable plugins are not forced into in-process mode', options, async t => {
  const f = fixture(t);
  const pet = f.pkg('dsh-pet', `export function apply() {
    mark('pet:' + (process.env.DSH_PET_IN_PROCESS ?? 'unset'));
  }`);
  await f.start([pet]);
  assert.deepEqual(f.calls(), ['pet:unset']);
});
