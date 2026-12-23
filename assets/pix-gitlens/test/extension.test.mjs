import test from 'node:test';
import assert from 'node:assert/strict';
import { createGitLensExtension } from '../extensions/gitlens.mjs';

function fakePi() {
  const commands = new Map();
  const events = new Map();
  return {
    commands,
    events,
    registerCommand(name, definition) { commands.set(name, definition); },
    on(name, handler) { events.set(name, handler); return () => events.delete(name); },
  };
}

function context(cwd = 'C:/repo') {
  const notices = [];
  return { cwd, notices, ui: { notify(message, level) { notices.push({ message, level }); } } };
}

test('registers /gitlens, defaults to ctx.cwd, opens a started dashboard, and stops it', async () => {
  const pi = fakePi();
  const starts = [];
  const closes = [];
  const opens = [];
  const ctx = context();
  createGitLensExtension(pi, {
    start: async options => { starts.push(options); return { url: 'http://127.0.0.1:4317', close: async () => closes.push(true) }; },
    open: async url => opens.push(url),
    fetchImpl: async () => { throw new Error('fetch should not be used for the first repo'); },
  });

  assert.equal(typeof pi.commands.get('gitlens')?.handler, 'function');
  await pi.commands.get('gitlens').handler('', ctx);
  assert.deepEqual(starts, [{ repoPaths: ['C:/repo'], port: 0, pollInterval: 3000 }]);
  assert.deepEqual(opens, ['http://127.0.0.1:4317']);
  assert.match(ctx.notices[0].message, /started at/);

  await pi.commands.get('gitlens').handler('stop', ctx);
  assert.deepEqual(closes, [true]);
  assert.match(ctx.notices.at(-1).message, /stopped/);
  await pi.events.get('session_shutdown')({}, ctx);
  assert.deepEqual(closes, [true], 'shutdown is idempotent');
});

test('reopens the project dashboard without trying to register a non-Git working directory', async () => {
  const pi = fakePi();
  const ctx = context('C:/workspace/notes');
  let starts = 0;
  let closes = 0;
  const opens = [];
  createGitLensExtension(pi, {
    start: async () => { starts++; return { url: 'http://localhost:4321', close: async () => { closes++; } }; },
    open: async url => { opens.push(url); if (opens.length === 3) throw new Error('browser unavailable'); },
    fetchImpl: async () => { throw new Error('reopening must not register the working directory'); },
  });
  await pi.commands.get('gitlens').handler('', ctx);
  await pi.commands.get('gitlens').handler('', ctx);
  assert.equal(starts, 1);
  assert.deepEqual(opens, ['http://localhost:4321', 'http://localhost:4321']);
  await pi.commands.get('gitlens').handler('', ctx);
  assert.match(ctx.notices.at(-1).message, /Could not open dashboard/);
  assert.equal(closes, 0, 'a browser failure must not stop the running project dashboard');
  await pi.events.get('session_shutdown')({}, ctx);
  assert.equal(closes, 1);
});

test('adds subsequent repositories through the API and opens the returned repo', async () => {
  const pi = fakePi();
  const requests = [];
  const opens = [];
  const ctx = context('C:/first');
  createGitLensExtension(pi, {
    start: async () => ({ url: 'http://localhost:4321/', close: async () => {} }),
    open: async url => opens.push(url),
    fetchImpl: async (url, options) => {
      requests.push({ url, options });
      return { ok: true, async json() { return { id: 'repo-two' }; } };
    },
  });

  await pi.commands.get('gitlens').handler('', ctx);
  await pi.commands.get('gitlens').handler('C:/second', ctx);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, 'http://localhost:4321/api/repositories');
  assert.deepEqual(JSON.parse(requests[0].options.body), { path: 'C:/second' });
  assert.equal(opens.at(-1), 'http://localhost:4321/?repo=repo-two');
});

test('reports startup failures and does not leak a partially started server', async () => {
  const pi = fakePi();
  const ctx = context();
  let closed = 0;
  createGitLensExtension(pi, {
    start: async () => ({ url: 'http://127.0.0.1:1', close: async () => { closed += 1; }, }),
    open: async () => { throw new Error('browser unavailable'); },
    fetchImpl: async () => { throw new Error('not expected'); },
  });
  await pi.commands.get('gitlens').handler('', ctx);
  assert.equal(closed, 1);
  assert.equal(ctx.notices.at(-1).level, 'error');
  assert.match(ctx.notices.at(-1).message, /Could not start/);
});

test('reports repository API errors without closing the owned dashboard', async () => {
  const pi = fakePi();
  const ctx = context();
  let closed = 0;
  createGitLensExtension(pi, {
    start: async () => ({ url: 'http://127.0.0.1:4317', close: async () => { closed += 1; } }),
    open: async () => {},
    fetchImpl: async () => ({ ok: false, status: 400, statusText: 'Bad Request', async json() { return { error: 'Not a Git worktree' }; } }),
  });
  await pi.commands.get('gitlens').handler('', ctx);
  await pi.commands.get('gitlens').handler('C:/missing', ctx);
  assert.equal(closed, 0);
  assert.match(ctx.notices.at(-1).message, /Not a Git worktree/);
});
