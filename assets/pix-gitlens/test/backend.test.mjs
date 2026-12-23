import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { promises as fs } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { promisify } from 'node:util';
import test from 'node:test';
import { createDashboard } from '../server/app.mjs';

const exec = promisify(execFile);

async function git(cwd, ...args) {
  return (await exec('git', ['-C', cwd, ...args], { encoding: 'utf8', windowsHide: true })).stdout;
}

async function fixture(directory) {
  const root = directory || await fs.mkdtemp(path.join(os.tmpdir(), 'gitlen-backend-'));
  if (directory) await fs.mkdir(root, { recursive: true });
  await git(root, 'init', '-b', 'main');
  await git(root, 'config', 'user.name', 'Gitlen Test');
  await git(root, 'config', 'user.email', 'gitlen@example.invalid');
  return root;
}

async function commit(root, filename, contents, subject = 'initial commit') {
  await fs.writeFile(path.join(root, filename), contents);
  await git(root, 'add', '--', filename);
  await git(root, 'commit', '-m', subject);
}

async function saveProjects(file, projects) {
  await fs.writeFile(file, JSON.stringify({ projects }));
}

async function start(root, options = {}) {
  const dashboard = await createDashboard({ repoPaths: [root], pollInterval: 100, ...options });
  await new Promise(resolve => dashboard.server.listen(0, '127.0.0.1', resolve));
  const address = dashboard.server.address();
  const base = `http://127.0.0.1:${address.port}`;
  return { ...dashboard, base };
}

async function request(base, endpoint, options) {
  const response = await fetch(`${base}${endpoint}`, options);
  const text = await response.text();
  let body;
  try { body = JSON.parse(text); } catch { body = text; }
  return { response, body };
}

async function cleanup(root, dashboard) {
  await dashboard?.close();
  await fs.rm(root, { recursive: true, force: true, maxRetries: 8, retryDelay: 100 });
}

test('state reports unborn repositories and health', async () => {
  const root = await fixture();
  const dashboard = await start(root);
  try {
    const state = await request(dashboard.base, '/api/state');
    assert.equal(state.response.status, 200);
    assert.equal(state.body.repositories.length, 1);
    assert.equal(state.body.repositories[0].head, '');
    assert.equal(state.body.repositories[0].commits.length, 0);
    assert.deepEqual((await request(dashboard.base, '/api/health')).body, { ok: true });
  } finally { await cleanup(root, dashboard); }
});

test('state includes branches, dirty/staged/untracked files, commits, and worktree status', async () => {
  const root = await fixture();
  await commit(root, 'hello world.txt', 'one\n', 'first commit');
  await commit(root, 'second.txt', 'two\n', 'second commit');
  await git(root, 'branch', 'topic');
  await fs.writeFile(path.join(root, 'hello world.txt'), 'two\n');
  await fs.writeFile(path.join(root, 'untracked.txt'), 'new\n');
  await git(root, 'add', '--', 'hello world.txt');
  const dashboard = await start(root);
  try {
    const repo = (await request(dashboard.base, '/api/state')).body.repositories[0];
    assert.equal(repo.branch, 'main');
    assert.equal(repo.branches.some(item => item.name === 'main' && item.current), true);
    assert.equal(repo.branches.some(item => item.name === 'topic'), true);
    assert.equal(repo.commits[0].subject, 'second commit');
    assert.ok(repo.commits.every(item => /^[0-9a-f]{40}$/.test(item.hash)));
    assert.equal(repo.files.find(item => item.path === 'hello world.txt').staged, true);
    assert.equal(repo.files.find(item => item.path === 'untracked.txt').status, '??');
    const main = repo.worktrees.find(item => item.isMain);
    assert.ok(main.changed > 0);
    assert.equal(main.staged, true);
    assert.equal(main.untracked, true);
  } finally { await cleanup(root, dashboard); }
});

test('diff and commit details support spaces and reject traversal', async () => {
  const root = await fixture();
  await commit(root, 'file with spaces.txt', 'one\n', 'space commit');
  await fs.writeFile(path.join(root, 'file with spaces.txt'), 'two\n');
  const dashboard = await start(root);
  try {
    const repo = (await request(dashboard.base, '/api/state')).body.repositories[0];
    const diff = await request(dashboard.base, `/api/diff?repo=${repo.id}&path=${encodeURIComponent('file with spaces.txt')}`);
    assert.equal(diff.response.status, 200);
    assert.match(diff.body.diff, /-one/);
    const detail = await request(dashboard.base, `/api/commit?repo=${repo.id}&hash=${repo.commits[0].hash}`);
    assert.equal(detail.response.status, 200);
    assert.equal(detail.body.files[0].path, 'file with spaces.txt');
    const traversal = await request(dashboard.base, `/api/diff?repo=${repo.id}&path=${encodeURIComponent('../secret')}`);
    assert.equal(traversal.response.status, 400);
  } finally { await cleanup(root, dashboard); }
});

test('untracked previews, linked worktrees, and SSE detect external changes', async () => {
  const root = await fixture();
  await commit(root, 'tracked.txt', 'one\n');
  await fs.writeFile(path.join(root, 'preview.txt'), 'preview\n');
  const dashboard = await start(root);
  try {
    const initial = (await request(dashboard.base, '/api/state')).body.repositories[0];
    const preview = await request(dashboard.base, `/api/diff?repo=${initial.id}&path=preview.txt`);
    assert.equal(preview.response.status, 200);
    assert.match(preview.body.diff, /\+preview/);
    const worktree = path.join(path.dirname(root), `${path.basename(root)}-linked`);
    await git(root, 'worktree', 'add', '-b', 'linked', worktree);
    const linked = await request(dashboard.base, `/api/repository?repo=${initial.id}&worktree=${encodeURIComponent(worktree)}`);
    assert.equal(linked.response.status, 200);
    assert.equal(linked.body.branch, 'linked');
    const bad = await request(dashboard.base, `/api/repository?repo=${initial.id}&worktree=${encodeURIComponent(path.dirname(root))}`);
    assert.equal(bad.response.status, 400);

    const response = await fetch(`${dashboard.base}/api/events`);
    assert.equal(response.status, 200);
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let stream = '';
    await git(root, 'checkout', '-b', 'external');
    await commit(root, 'external.txt', 'change\n', 'external update');
    await new Promise(resolve => setTimeout(resolve, 1000));
    for (let i = 0; i < 3 && !stream.includes('external update'); i += 1) {
      const next = await reader.read();
      if (next.done) break;
      stream += decoder.decode(next.value, { stream: true });
    }
    assert.match(stream, /external update/);
    const beforeDirtyEditEvents = (stream.match(/event: state/g) || []).length;
    await new Promise(resolve => setTimeout(resolve, 20));
    await fs.writeFile(path.join(root, 'preview.txt'), 'preview changed\n');
    for (let i = 0; i < 4 && (stream.match(/event: state/g) || []).length <= beforeDirtyEditEvents; i += 1) {
      const next = await reader.read();
      if (next.done) break;
      stream += decoder.decode(next.value, { stream: true });
    }
    assert.ok((stream.match(/event: state/g) || []).length > beforeDirtyEditEvents);
    await reader.cancel();
    await git(root, 'worktree', 'remove', '--force', worktree);
  } finally { await cleanup(root, dashboard); }
});

test('registration enforces same-origin and loopback host', async () => {
  const root = await fixture();
  const second = await fixture();
  const dashboard = await start(root);
  try {
    const denied = await request(dashboard.base, '/api/repositories', { method: 'POST', headers: { 'content-type': 'application/json', origin: 'https://evil.example' }, body: JSON.stringify({ path: second }) });
    assert.equal(denied.response.status, 403);
    const added = await request(dashboard.base, '/api/repositories', { method: 'POST', headers: { 'content-type': 'application/json', origin: dashboard.base }, body: JSON.stringify({ path: second }) });
    assert.equal(added.response.status, 201);
    assert.ok(added.body.id);
    const invalid = await request(dashboard.base, '/api/repositories', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ path: path.dirname(second) }) });
    assert.equal(invalid.response.status, 400);
  } finally { await cleanup(root, dashboard); await fs.rm(second, { recursive: true, force: true }); }
});

test('untracked previews are bounded', async () => {
  const root = await fixture();
  await fs.writeFile(path.join(root, 'large.txt'), 'x'.repeat(600 * 1024));
  const dashboard = await start(root);
  try {
    const repo = (await request(dashboard.base, '/api/state')).body.repositories[0];
    const result = await request(dashboard.base, `/api/diff?repo=${repo.id}&path=large.txt`);
    assert.equal(result.response.status, 200);
    assert.equal(result.body.truncated, true);
    assert.ok(Buffer.byteLength(result.body.diff) <= 512 * 1024);
  } finally { await cleanup(root, dashboard); }
});

test('static root serves index and module files with traversal protection', async () => {
  const root = await fixture();
  const staticRoot = await fs.mkdtemp(path.join(os.tmpdir(), 'gitlen-static-'));
  await fs.writeFile(path.join(staticRoot, 'index.html'), '<main>ok</main>');
  await fs.writeFile(path.join(staticRoot, 'app.mjs'), 'export default 1;');
  const dashboard = await start(root, { staticDir: staticRoot });
  try {
    const index = await fetch(`${dashboard.base}/`);
    assert.equal(index.status, 200);
    assert.match(await index.text(), /<main>ok/);
    const module = await fetch(`${dashboard.base}/app.mjs`);
    assert.equal(module.status, 200);
    assert.match(module.headers.get('content-type'), /text\/javascript/);
    const traversal = await fetch(`${dashboard.base}/%2e%2e/%2e%2e/secret.txt`);
    assert.notEqual(traversal.status, 200);
  } finally { await cleanup(root, dashboard); await fs.rm(staticRoot, { recursive: true, force: true }); }
});

test('ahead and behind follow git left/right counts', async () => {
  const root = await fixture();
  const bare = await fs.mkdtemp(path.join(os.tmpdir(), 'gitlen-remote-'));
  await git(bare, 'init', '--bare');
  await commit(root, 'base.txt', 'base\n');
  await git(root, 'remote', 'add', 'origin', bare);
  await git(root, 'push', '-u', 'origin', 'main');
  await commit(root, 'ahead.txt', 'ahead\n');
  const dashboard = await start(root);
  try {
    const repo = (await request(dashboard.base, '/api/state')).body.repositories[0];
    assert.equal(repo.ahead, 1);
    assert.equal(repo.behind, 0);
  } finally { await cleanup(root, dashboard); await fs.rm(bare, { recursive: true, force: true }); }
});

test('discovers multi-repository and legacy projects without treating the stable project ID as a folder', async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'pix-lens-projects-'));
  const first = await fixture(path.join(base, 'frontend'));
  const second = await fixture(path.join(base, 'backend'));
  const legacy = await fixture(path.join(base, 'legacy'));
  const plain = path.join(base, 'notes');
  await fs.mkdir(plain);
  const configFile = path.join(base, 'config.json');
  const identity = path.join(base, 'removed-original-root');
  await saveProjects(configFile, [
    { name: 'Full stack', path: identity, folders: [first, second, first, plain, path.join(base, 'missing')], main_folder: second },
    { name: 'Legacy project', path: legacy },
    { name: 'Notes', path: plain },
    { name: 'Gone', path: path.join(base, 'missing') },
  ]);
  const dashboard = await start(second, { projectConfigFile: configFile });
  try {
    const state = (await request(dashboard.base, '/api/state')).body;
    assert.equal(state.projects.length, 3);
    assert.equal(state.repositories.length, 3);
    const fullStack = state.projects[0];
    assert.equal(fullStack.name, 'Full stack');
    assert.equal(fullStack.path, identity);
    assert.equal(fullStack.source, 'pix');
    assert.equal(fullStack.repositoryIds.length, 2);
    assert.equal(fullStack.folders.length, 4);
    assert.deepEqual(fullStack.repositoryIds.map(id => state.repositories.find(repo => repo.id === id).path),
      await Promise.all([first, second].map(folder => fs.realpath(folder))));
    assert.equal(state.projects[1].repositoryIds.length, 1);
    assert.deepEqual(state.projects[2].repositoryIds, []);
    assert.ok(state.projects.every(project => project.source === 'pix'), 'startup cwd must not add a duplicate standalone project');
  } finally { await cleanup(base, dashboard); }
});

test('standalone paths still resolve enclosing repositories and report unavailable roots without a project registry', async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'pix-lens-standalone-'));
  const root = await fixture(path.join(base, 'repo'));
  const nested = path.join(root, 'src');
  const plain = path.join(base, 'notes');
  await fs.mkdir(nested);
  await fs.mkdir(plain);
  const dashboard = await start(nested, { repoPaths: [nested, plain], projectConfigFile: path.join(base, 'missing-config.json') });
  try {
    const state = (await request(dashboard.base, '/api/state')).body;
    assert.equal(state.projects.length, 2);
    assert.ok(state.projects.every(project => project.source === 'manual'));
    assert.equal(state.repositories[0].path, await fs.realpath(root));
    assert.equal(state.repositories[0].branch, 'main');
    assert.ok(state.repositories[1].error);
  } finally { await cleanup(base, dashboard); }
});

test('only included Git roots are tracked, not enclosing or recursively nested repositories', async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'pix-lens-roots-'));
  const root = await fixture(path.join(base, 'repo'));
  const subfolder = path.join(root, 'src');
  const container = path.join(base, 'container');
  await fs.mkdir(subfolder);
  await fixture(path.join(container, 'nested-repo'));
  const configFile = path.join(base, 'config.json');
  await saveProjects(configFile, [
    { name: 'Subfolder', path: subfolder },
    { name: 'Container', path: container },
  ]);
  const dashboard = await start(subfolder, { repoPaths: [subfolder, container], projectConfigFile: configFile });
  try {
    const state = (await request(dashboard.base, '/api/state')).body;
    assert.equal(state.projects.length, 2);
    assert.deepEqual(state.repositories, []);
    assert.ok(state.projects.every(project => project.repositoryIds.length === 0));
  } finally { await cleanup(base, dashboard); }
});

test('project refresh follows names, included folders, new Git roots, and removals', async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'pix-lens-refresh-'));
  const first = await fixture(path.join(base, 'first'));
  const second = await fixture(path.join(base, 'second'));
  const later = path.join(base, 'later');
  await fs.mkdir(later);
  const configFile = path.join(base, 'config.json');
  const project = { name: 'Original', path: first, folders: [first] };
  await saveProjects(configFile, [project]);
  const dashboard = await start(first, { projectConfigFile: configFile });
  try {
    const initial = (await request(dashboard.base, '/api/state')).body;
    project.name = 'Renamed';
    project.folders = [first, second, later];
    await saveProjects(configFile, [project]);
    const expanded = (await request(dashboard.base, '/api/state')).body;
    assert.equal(expanded.projects[0].id, initial.projects[0].id);
    assert.equal(expanded.projects[0].name, 'Renamed');
    assert.equal(expanded.projects[0].repositoryIds.length, 2);
    assert.equal(expanded.repositories[0].id, initial.repositories[0].id);
    await fixture(later);
    const initialized = (await request(dashboard.base, '/api/state')).body;
    assert.equal(initialized.projects[0].repositoryIds.length, 3);
    project.folders = [second];
    await saveProjects(configFile, [project]);
    const removed = (await request(dashboard.base, '/api/state')).body;
    assert.equal(removed.repositories.length, 1);
    assert.equal(removed.repositories[0].path, await fs.realpath(second));
    assert.equal((await request(dashboard.base, `/api/repository?repo=${initial.repositories[0].id}`)).response.status, 404);
    await fs.writeFile(configFile, '{broken');
    const invalid = await request(dashboard.base, '/api/state');
    assert.equal(invalid.response.status, 500);
    assert.match(invalid.body.error, /Could not read Pix projects/);
    await saveProjects(configFile, []);
    const empty = (await request(dashboard.base, '/api/state')).body;
    assert.deepEqual(empty.projects, []);
    assert.deepEqual(empty.repositories, [], 'initial project roots must not reappear as manual repositories');
  } finally { await cleanup(base, dashboard); }
});

test('project discovery supports linked worktree roots with a .git file', async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'pix-lens-linked-'));
  const root = await fixture(path.join(base, 'main'));
  await commit(root, 'seed.txt', 'seed\n');
  const linked = path.join(base, 'linked');
  await git(root, 'worktree', 'add', '-b', 'linked', linked);
  const configFile = path.join(base, 'config.json');
  await saveProjects(configFile, [{ name: 'Linked workspace', path: root, folders: [linked], main_folder: linked }]);
  const dashboard = await start(linked, { projectConfigFile: configFile });
  try {
    assert.equal((await fs.stat(path.join(linked, '.git'))).isFile(), true);
    const state = (await request(dashboard.base, '/api/state')).body;
    assert.equal(state.projects.length, 1);
    assert.equal(state.repositories.length, 1);
    assert.equal(state.projects[0].repositoryIds[0], state.repositories[0].id);
    assert.equal(state.repositories[0].path, await fs.realpath(linked));
    assert.equal(state.repositories[0].branch, 'linked');
  } finally { await cleanup(base, dashboard); }
});

test('live events discover project changes and manual repositories stay separate without duplicates', async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'pix-lens-live-projects-'));
  const first = await fixture(path.join(base, 'first'));
  const second = await fixture(path.join(base, 'second'));
  const manual = await fixture(path.join(base, 'manual'));
  const configFile = path.join(base, 'config.json');
  const project = { name: 'Workspace', path: first, folders: [first] };
  await saveProjects(configFile, [project]);
  const dashboard = await start(first, { projectConfigFile: configFile });
  let reader;
  try {
    const response = await fetch(`${dashboard.base}/api/events`, { signal: AbortSignal.timeout(30000) });
    reader = response.body.getReader();
    await reader.read();
    project.folders.push(second);
    await saveProjects(configFile, [project]);
    const decoder = new TextDecoder();
    let stream = '';
    while (!stream.includes('"name":"second"')) {
      const chunk = await reader.read();
      assert.equal(chunk.done, false);
      stream += decoder.decode(chunk.value, { stream: true });
    }
    assert.match(stream, /"repositoryIds":\["[a-f0-9]+","[a-f0-9]+"\]/);
    await reader.cancel();
    reader = null;
    for (const folder of [manual, second]) {
      const added = await request(dashboard.base, '/api/repositories', { method: 'POST',
        headers: { 'content-type': 'application/json' }, body: JSON.stringify({ path: folder }) });
      assert.equal(added.response.status, 201);
    }
    const state = (await request(dashboard.base, '/api/state')).body;
    assert.equal(state.projects.length, 2);
    assert.equal(state.projects[0].repositoryIds.length, 2);
    assert.equal(state.projects[1].source, 'manual');
    assert.equal(state.repositories.length, 3);
  } finally { await reader?.cancel().catch(() => {}); await cleanup(base, dashboard); }
});
