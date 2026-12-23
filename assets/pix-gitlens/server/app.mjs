import http from 'node:http';
import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { promises as fs } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const MAX_BODY = 64 * 1024;
const MAX_DIFF = 512 * 1024;
const MAX_COMMITS = 80;
const DEFAULT_POLL = 3000;

const MIME = {
  '.css': 'text/css; charset=utf-8',
  '.gif': 'image/gif',
  '.html': 'text/html; charset=utf-8',
  '.ico': 'image/x-icon',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.txt': 'text/plain; charset=utf-8',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
};

function runGit(args, cwd, { maxBuffer = 4 * 1024 * 1024 } = {}) {
  return new Promise((resolve, reject) => {
    execFile('git', args, { cwd, encoding: 'utf8', maxBuffer, windowsHide: true }, (error, stdout, stderr) => {
      if (error) {
        error.stdout = stdout || '';
        error.stderr = stderr || '';
        reject(error);
      } else resolve(stdout || '');
    });
  });
}

function textError(error) {
  return String(error?.stderr || error?.message || error).trim().replace(/\s+/g, ' ').slice(0, 500);
}

async function realPath(value) {
  return fs.realpath(value);
}

async function gitRoot(value) {
  const output = await runGit(['-C', value, 'rev-parse', '--show-toplevel'], value);
  return realPath(output.trim());
}

function idFor(value) {
  return createHash('sha256').update(value).digest('hex').slice(0, 20);
}

function emptyRepo(desc, selectedPath = desc.path, error) {
  return {
    id: desc.id,
    path: selectedPath,
    name: desc.name,
    branch: '',
    head: '',
    upstream: '',
    ahead: 0,
    behind: 0,
    files: [],
    branches: [],
    worktrees: [],
    commits: [],
    stashCount: 0,
    ...(error ? { error } : {}),
  };
}

function parseStatus(output) {
  const files = [];
  const chunks = output.split('\0');
  for (let i = 0; i < chunks.length; i += 1) {
    const record = chunks[i];
    if (!record) continue;
    const index = record[0] || ' ';
    const workingTree = record[1] || ' ';
    let filePath = record.slice(3);
    let oldPath;
    if ((index === 'R' || index === 'C') && chunks[i + 1]) oldPath = chunks[++i];
    const status = `${index}${workingTree}`;
    files.push({
      path: filePath,
      index,
      workingTree,
      status,
      staged: index !== ' ' && index !== '?',
      ...(oldPath ? { oldPath } : {}),
    });
  }
  return files;
}

async function statusFor(cwd) {
  const output = await runGit(['-C', cwd, 'status', '--porcelain=v1', '-z', '--untracked-files=all'], cwd);
  const files = parseStatus(output);
  await Promise.all(files.map(async file => {
    try {
      const stat = await fs.stat(path.resolve(cwd, file.path));
      file.mtimeMs = stat.mtimeMs;
      file.size = stat.size;
    } catch { /* deleted or inaccessible files have no filesystem metadata */ }
  }));
  return files;
}

function parseWorktrees(output) {
  const result = [];
  let current = null;
  const flush = () => { if (current?.path) result.push(current); current = null; };
  for (const line of output.split('\n')) {
    if (!line.trim()) { flush(); continue; }
    const split = line.indexOf(' ');
    const key = split < 0 ? line : line.slice(0, split);
    const value = split < 0 ? '' : line.slice(split + 1).trim();
    if (key === 'worktree') {
      flush();
      current = { path: value, head: '', branch: '', locked: false, prunable: false };
    } else if (current) {
      if (key === 'HEAD') current.head = value;
      else if (key === 'branch') current.branch = value.replace(/^refs\/heads\//, '');
      else if (key === 'detached') current.branch = '';
      else if (key === 'locked') current.locked = true;
      else if (key === 'prunable') current.prunable = true;
    }
  }
  flush();
  return result;
}

function isWithin(root, candidate) {
  const relative = path.relative(root, candidate);
  return relative === '' || (relative !== '..' && !relative.startsWith(`..${path.sep}`) && !path.isAbsolute(relative));
}

function safeRelative(value) {
  if (!value || value.includes('\0') || path.isAbsolute(value) || /^[\\/]/.test(value)) return false;
  return value.split(/[\\/]+/).every(part => part !== '..');
}

function limitText(value, max = MAX_DIFF) {
  if (Buffer.byteLength(value, 'utf8') <= max) return { text: value, truncated: false };
  let text = value;
  while (Buffer.byteLength(text, 'utf8') > max - 32) text = text.slice(0, Math.max(0, text.length - Math.ceil(text.length * 0.05)));
  return { text: `${text}\n[diff truncated]`, truncated: true };
}

async function isBinaryFile(file) {
  const handle = await fs.open(file, 'r');
  try {
    const buffer = Buffer.alloc(8192);
    const { bytesRead } = await handle.read(buffer, 0, buffer.length, 0);
    return buffer.subarray(0, bytesRead).includes(0);
  } finally {
    await handle.close();
  }
}

function parseBranches(output, remote = false) {
  return output.split('\n').filter(Boolean).map(record => {
    const [name = '', hash = '', head = '', upstream = '', subject = '', date = '', author = '', email = ''] = record.split('\t');
    return { name: name.replace(/^remotes\//, ''), hash, current: head === '*', remote, upstream, subject, date, author, email };
  });
}

function parseCommits(output) {
  return output.split('\x1e').filter(Boolean).map(record => {
    record = record.replace(/^[\r\n]+/, '');
    const [hash = '', shortHash = '', parents = '', subject = '', author = '', email = '', date = '', refs = ''] = record.split('\0');
    return { hash, shortHash, parents: parents ? parents.split(' ') : [], subject, author, email, date, refs: refs.trim() };
  });
}

async function branchInfo(cwd) {
  const result = { branch: '', head: '', upstream: '', ahead: 0, behind: 0 };
  try { result.branch = (await runGit(['-C', cwd, 'branch', '--show-current'], cwd)).trim(); } catch { /* detached/unborn */ }
  try { result.head = (await runGit(['-C', cwd, 'rev-parse', 'HEAD'], cwd)).trim(); } catch { /* unborn */ }
  try { result.upstream = (await runGit(['-C', cwd, 'rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{upstream}'], cwd)).trim(); } catch { /* no upstream */ }
  if (result.upstream && result.head) {
    try {
      const [behind, ahead] = (await runGit(['-C', cwd, 'rev-list', '--left-right', '--count', 'HEAD...@{upstream}'], cwd)).trim().split(/\s+/).map(Number);
      result.ahead = behind || 0;
      result.behind = ahead || 0;
    } catch { /* upstream may disappear */ }
  }
  return result;
}

async function branchesFor(cwd) {
  try {
    const format = '%(refname:short)\t%(objectname)\t%(HEAD)\t%(upstream:short)\t%(subject)\t%(authordate:iso-strict)\t%(authorname)\t%(authoremail)';
    const [local, remote] = await Promise.all([
      runGit(['-C', cwd, 'for-each-ref', `--format=${format}`, 'refs/heads'], cwd),
      runGit(['-C', cwd, 'for-each-ref', `--format=${format}`, 'refs/remotes'], cwd),
    ]);
    return [...parseBranches(local), ...parseBranches(remote, true)];
  } catch { return []; }
}

async function commitsFor(cwd) {
  try {
    const format = '%H%x00%h%x00%P%x00%s%x00%an%x00%ae%x00%aI%x00%D%x1e';
    return parseCommits(await runGit(['-C', cwd, 'log', '--all', '--topo-order', `--pretty=format:${format}`, '-n', String(MAX_COMMITS)], cwd));
  } catch { return []; }
}

async function worktreesFor(root) {
  let parsed;
  try { parsed = parseWorktrees(await runGit(['-C', root, 'worktree', 'list', '--porcelain'], root)); }
  catch (error) { return [{ path: root, branch: '', head: '', isMain: true, locked: false, prunable: false, changed: 0, changeCount: 0, staged: false, untracked: false, conflicts: false, lastChanged: 0, error: textError(error) }]; }
  const worktrees = [];
  for (const [entryIndex, entry] of parsed.entries()) {
    const listedPath = entry.path;
    const item = {
      path: listedPath,
      branch: entry.branch,
      head: entry.head,
      isMain: entryIndex === 0,
      locked: entry.locked,
      prunable: entry.prunable,
      changed: 0,
      changeCount: 0,
      staged: false,
      untracked: false,
      conflicts: false,
      lastChanged: 0,
    };
    try {
      const files = await statusFor(listedPath);
      item.changed = files.length;
      item.changeCount = files.length;
      item.staged = files.some(file => file.staged);
      item.untracked = files.some(file => file.status === '??' || file.index === '?');
      item.conflicts = files.some(file => file.index === 'U' || file.workingTree === 'U');
      item.lastChanged = files.reduce((latest, file) => Math.max(latest, file.mtimeMs || 0), 0);
    } catch (error) { item.error = textError(error); }
    worktrees.push(item);
  }
  if (!worktrees.some(item => item.isMain)) {
    worktrees.unshift({ path: root, branch: '', head: '', isMain: true, locked: false, prunable: false, changed: 0, changeCount: 0, staged: false, untracked: false, conflicts: false, lastChanged: 0, error: 'Main worktree is unavailable' });
  }
  return worktrees;
}

async function snapshot(desc, selectedPath = desc.path) {
  if (desc.invalid) return emptyRepo(desc, selectedPath, desc.error);
  const repo = emptyRepo(desc, selectedPath);
  try {
        const linked = await worktreesFor(desc.path);
    const selectedReal = await realPath(selectedPath);
    const allowed = linked.find(item => {
      try { return path.resolve(item.path) === path.resolve(selectedPath) || item.path === selectedPath; } catch { return false; }
    });
    if (!allowed && selectedReal !== desc.path) throw new Error('Worktree is not linked to this repository');
    const info = await branchInfo(selectedPath);
    Object.assign(repo, info);
    repo.files = await statusFor(selectedPath);
    repo.branches = await branchesFor(selectedPath);
    repo.worktrees = linked;
    repo.commits = await commitsFor(selectedPath);
    try { repo.stashCount = (await runGit(['-C', selectedPath, 'stash', 'list', '--format=%H'], selectedPath)).split('\n').filter(Boolean).length; } catch { repo.stashCount = 0; }
  } catch (error) {
    repo.error = textError(error);
  }
  return repo;
}

async function validateSelected(desc, selected) {
  if (!selected) return desc.path;
  const value = await realPath(selected);
  const entries = await worktreesFor(desc.path);
  for (const entry of entries) {
    try {
      if ((await realPath(entry.path)) === value) return value;
    } catch { /* stale entry */ }
  }
  throw new Error('Worktree is not linked to this repository');
}

async function readBody(req) {
  let size = 0;
  const chunks = [];
  for await (const chunk of req) {
    size += chunk.length;
    if (size > MAX_BODY) throw Object.assign(new Error('Request body too large'), { statusCode: 413 });
    chunks.push(chunk);
  }
  return Buffer.concat(chunks).toString('utf8');
}

function loopbackHost(host) {
  if (!host) return true;
  const name = host.replace(/^\[/, '').replace(/\]:\d+$/, '').replace(/:\d+$/, '').replace(/\]$/, '').toLowerCase();
  return name === 'localhost' || name === '127.0.0.1' || name === '::1';
}

function sameOrigin(origin, host) {
  if (!origin) return true;
  try {
    const url = new URL(origin);
    return (url.protocol === 'http:' || url.protocol === 'https:') && loopbackHost(url.hostname) && (!host || url.host.toLowerCase() === host.toLowerCase());
  } catch { return false; }
}

function json(res, status, value) {
  const body = JSON.stringify(value);
  res.writeHead(status, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' });
  res.end(body);
}

export async function createDashboard({ repoPaths = [], projectConfigFile, pollInterval = DEFAULT_POLL, staticDir, handleRequest } = {}) {
  let descriptors = new Map();
  const manualDescriptors = new Map();
  let initialRepoPaths = repoPaths;
  const clients = new Set();
  let state = { projects: [], repositories: [], updatedAt: new Date(0).toISOString(), gitAvailable: true };
  let payload = '';
  let inFlight = null;
  let timer = null;

  async function descriptorFor(input, strict = false) {
    const requested = path.resolve(String(input));
    let canonical = requested;
    try { canonical = await realPath(requested); } catch (error) { if (strict) throw error; }
    try {
      const root = await gitRoot(canonical);
      canonical = root;
    } catch (error) {
      if (strict) throw new Error(`Not a Git worktree: ${textError(error)}`);
      return { id: idFor(canonical), path: canonical, name: path.basename(canonical), invalid: true, error: textError(error) || 'Not a Git worktree' };
    }
    return { id: idFor(canonical), path: canonical, name: path.basename(canonical), invalid: false };
  }

  const pathKey = value => {
    const resolved = path.resolve(value);
    return process.platform === 'win32' ? resolved.toLowerCase() : resolved;
  };

  async function discoverProjects() {
    let registry = [];
    if (projectConfigFile) {
      try {
        const config = JSON.parse((await fs.readFile(projectConfigFile, 'utf8')).replace(/^\uFEFF/, ''));
        registry = config.projects ?? [];
        if (!Array.isArray(registry)) throw new Error('Pix projects must be an array');
      } catch (error) {
        if (error.code !== 'ENOENT') throw new Error(`Could not read Pix projects: ${textError(error)}`);
      }
    }
    const projects = [];
    const automatic = new Map();
    const includedFolders = new Set();
    for (const project of registry) {
      if (!project || typeof project.path !== 'string' || !project.path.trim()) continue;
      const configured = Array.isArray(project.folders) && project.folders.length ? project.folders : [project.path];
      const folders = [...new Map(configured.filter(folder => typeof folder === 'string' && folder.trim())
        .map(folder => [pathKey(folder), path.resolve(folder)])).values()];
      const repositoryIds = new Set();
      let exists = false;
      for (const folder of folders) {
        includedFolders.add(pathKey(folder));
        try {
          const canonical = await realPath(folder);
          if (!(await fs.stat(canonical)).isDirectory()) continue;
          exists = true;
          includedFolders.add(pathKey(canonical));
          // Both normal repositories and linked worktrees have a .git entry.
          // Do not promote ordinary subfolders to their enclosing repository.
          await fs.stat(path.join(canonical, '.git'));
          const desc = await descriptorFor(canonical, true);
          if (path.relative(desc.path, canonical) !== '') continue;
          automatic.set(desc.id, desc);
          repositoryIds.add(desc.id);
        } catch { /* Missing, non-Git, or inaccessible folders are not repositories. */ }
      }
      if (exists) projects.push({
        id: idFor(pathKey(project.path)), name: project.name || path.basename(project.path),
        path: project.path, folders, repositoryIds: [...repositoryIds], source: 'pix',
      });
    }
    return { projects, automatic, includedFolders };
  }

  function broadcast(nextState) {
    const body = `event: state\ndata: ${JSON.stringify(nextState)}\n\n`;
    for (const client of clients) {
      try { client.write(body); } catch { clients.delete(client); }
    }
  }

  async function refresh() {
    if (inFlight) return inFlight;
    inFlight = (async () => {
      const { projects, automatic, includedFolders } = await discoverProjects();
      if (initialRepoPaths) {
        for (const value of initialRepoPaths) {
          const canonical = await realPath(path.resolve(value)).catch(() => path.resolve(value));
          if (includedFolders.has(pathKey(canonical))) continue;
          const desc = await descriptorFor(value);
          if (!automatic.has(desc.id)) manualDescriptors.set(desc.id, desc);
        }
        initialRepoPaths = null;
      }
      descriptors = new Map(automatic);
      for (const desc of manualDescriptors.values()) {
        if (automatic.has(desc.id)) continue;
        descriptors.set(desc.id, desc);
        projects.push({ id: `manual-${desc.id}`, name: desc.name, path: desc.path,
          folders: [desc.path], repositoryIds: [desc.id], source: 'manual' });
      }
      const repositories = [];
      for (const desc of descriptors.values()) repositories.push(await snapshot(desc));
      const next = { projects, repositories, gitAvailable: true };
      const nextPayload = JSON.stringify(next);
      if (nextPayload !== payload) {
        payload = nextPayload;
        state = { ...next, updatedAt: new Date().toISOString() };
        if (clients.size) broadcast(state);
      }
      return state;
    })().finally(() => { inFlight = null; });
    return inFlight;
  }

  function startPolling() {
    if (!timer && pollInterval > 0) {
      timer = setInterval(() => { refresh().catch(() => {}); }, Math.max(100, Number(pollInterval) || DEFAULT_POLL));
      timer.unref?.();
    }
  }

  function stopPolling() {
    if (timer) clearInterval(timer);
    timer = null;
  }

  async function serveStatic(req, res, requestPath) {
    if (!staticDir) return json(res, 404, { error: 'Not found' });
    const root = path.resolve(staticDir);
    let relative = decodeURIComponent(requestPath === '/' ? 'index.html' : requestPath).replace(/^[/\\]+/, '');
    if (relative.includes('\0')) return json(res, 400, { error: 'Invalid path' });
    const filename = path.resolve(root, relative);
    if (!isWithin(root, filename)) return json(res, 400, { error: 'Invalid path' });
    try {
      const actual = await fs.realpath(filename);
      if (!isWithin(await fs.realpath(root), actual)) return json(res, 400, { error: 'Invalid path' });
      const stat = await fs.stat(filename);
      if (!stat.isFile()) throw new Error('not a file');
      const content = await fs.readFile(filename);
      res.writeHead(200, { 'content-type': MIME[path.extname(filename).toLowerCase()] || 'application/octet-stream', 'cache-control': 'no-cache' });
      res.end(content);
    } catch { json(res, 404, { error: 'Not found' }); }
  }

  const server = http.createServer(async (req, res) => {
    const requestUrl = new URL(req.url || '/', 'http://localhost');
    if (!loopbackHost(req.headers.host)) return json(res, 400, { error: 'Loopback Host required' });
    const method = req.method || 'GET';
    try {
      if (typeof handleRequest === 'function') {
        const handled = await handleRequest(req, res, requestUrl);
        if (handled) return;
      }
      if (requestUrl.pathname === '/api/health' && method === 'GET') return json(res, 200, { ok: true });
      if (requestUrl.pathname === '/api/state' && method === 'GET') return json(res, 200, await refresh());
      if (requestUrl.pathname === '/api/events' && method === 'GET') {
        await refresh();
        res.writeHead(200, { 'content-type': 'text/event-stream; charset=utf-8', 'cache-control': 'no-cache', connection: 'keep-alive' });
        res.write(`event: state\ndata: ${JSON.stringify(state)}\n\n`);
        clients.add(res);
        startPolling();
        req.on('close', () => { clients.delete(res); if (!clients.size) stopPolling(); });
        return;
      }
      if (requestUrl.pathname === '/api/repositories' && method === 'POST') {
        if (!sameOrigin(req.headers.origin, req.headers.host)) return json(res, 403, { error: 'Origin rejected' });
        let parsed;
        try { parsed = JSON.parse(await readBody(req)); } catch (error) { return json(res, error.statusCode || 400, { error: error.statusCode ? error.message : 'Invalid JSON' }); }
        if (!parsed || typeof parsed.path !== 'string' || !parsed.path.trim()) return json(res, 400, { error: 'path is required' });
        let desc;
        try { desc = await descriptorFor(parsed.path, true); } catch (error) { return json(res, 400, { error: textError(error) || 'Not a Git worktree' }); }
        // Finish any snapshot already running before registering this repository.
        if (inFlight) await inFlight;
        manualDescriptors.set(desc.id, desc);
        const next = await refresh();
        return json(res, 201, next.repositories.find(repo => repo.id === desc.id) || emptyRepo(desc));
      }
      if (requestUrl.pathname === '/api/repository' && method === 'GET') {
        await refresh();
        const desc = descriptors.get(requestUrl.searchParams.get('repo'));
        if (!desc) return json(res, 404, { error: 'Repository not found' });
        let selected;
        try { selected = await validateSelected(desc, requestUrl.searchParams.get('worktree')); } catch (error) { return json(res, 400, { error: textError(error) }); }
        return json(res, 200, await snapshot(desc, selected));
      }
      if (requestUrl.pathname === '/api/diff' && method === 'GET') {
        const desc = descriptors.get(requestUrl.searchParams.get('repo'));
        if (!desc || desc.invalid) return json(res, 404, { error: 'Repository not found' });
        const relative = requestUrl.searchParams.get('path') || '';
        if (!safeRelative(relative)) return json(res, 400, { error: 'Invalid path' });
        let cwd;
        try { cwd = await validateSelected(desc, requestUrl.searchParams.get('worktree')); } catch (error) { return json(res, 400, { error: textError(error) }); }
        const target = path.resolve(cwd, relative);
        if (!isWithin(cwd, target)) return json(res, 400, { error: 'Invalid path' });
        try {
          const actual = await realPath(target);
          if (!isWithin(cwd, actual)) return json(res, 400, { error: 'Path escapes worktree' });
        } catch { /* deleted tracked file */ }
        const staged = requestUrl.searchParams.get('staged') === '1';
        let diff = '';
        try { diff = await runGit(['-C', cwd, 'diff', '--no-ext-diff', '--binary', ...(staged ? ['--cached'] : []), '--', relative], cwd, { maxBuffer: 2 * MAX_DIFF }); } catch (error) { diff = error.stdout || ''; }
        let binary = /Binary files? .* differ/i.test(diff);
        const files = await statusFor(cwd).catch(() => []);
        const file = files.find(item => item.path === relative || item.path.replaceAll('\\', '/') === relative.replaceAll('\\', '/'));
        if (!diff && file && file.status === '??' && !staged) {
          try {
            binary = await isBinaryFile(target);
            if (!binary) {
              const handle = await fs.open(target, 'r');
              let content;
              try {
                const buffer = Buffer.alloc(MAX_DIFF + 1);
                const { bytesRead } = await handle.read(buffer, 0, buffer.length, 0);
                content = buffer.subarray(0, bytesRead).toString('utf8');
              } finally { await handle.close(); }
              diff = `--- /dev/null\n+++ ${relative}\n@@ -0,0 +1 @@\n${content.split(/(?<=\n)/).map(line => `+${line}`).join('')}`;
            } else diff = `Binary file ${relative} differs`;
          } catch (error) { return json(res, 404, { error: textError(error) || 'File not found' }); }
        }
        const bounded = limitText(diff);
        return json(res, 200, { diff: bounded.text, ...(binary ? { binary: true } : {}), ...(bounded.truncated ? { truncated: true } : {}) });
      }
      if (requestUrl.pathname === '/api/commit' && method === 'GET') {
        const desc = descriptors.get(requestUrl.searchParams.get('repo'));
        const hash = requestUrl.searchParams.get('hash') || '';
        if (!desc || desc.invalid) return json(res, 404, { error: 'Repository not found' });
        if (!/^[0-9a-f]{4,64}$/i.test(hash)) return json(res, 400, { error: 'Invalid commit hash' });
        let cwd;
        try { cwd = await validateSelected(desc, requestUrl.searchParams.get('worktree')); } catch (error) { return json(res, 400, { error: textError(error) }); }
        try {
          const meta = (await runGit(['-C', cwd, 'show', '-s', '--format=%H%x00%s%x00%an%x00%aI', hash], cwd)).trimEnd().split('\0');
          if (!meta[0]) throw new Error('Commit not found');
          const names = await runGit(['-C', cwd, 'diff-tree', '--root', '--no-commit-id', '--name-status', '-r', '-M', '--diff-merges=first-parent', hash], cwd);
          const files = names.split('\n').filter(Boolean).map(line => { const parts = line.split('\t'); return { status: parts[0], path: parts.slice(1).join('\t') }; });
          const rawDiff = await runGit(['-C', cwd, 'show', '--format=', '--no-ext-diff', '--find-renames', '--diff-merges=first-parent', hash], cwd, { maxBuffer: 2 * MAX_DIFF }).catch(error => error.stdout || '');
          const bounded = limitText(rawDiff);
          return json(res, 200, { hash: meta[0], subject: meta[1] || '', author: meta[2] || '', date: meta[3] || '', files, diff: bounded.text, ...(bounded.truncated ? { truncated: true } : {}) });
        } catch (error) { return json(res, 404, { error: textError(error) || 'Commit not found' }); }
      }
      if (method === 'GET') return serveStatic(req, res, requestUrl.pathname);
      return json(res, 404, { error: 'Not found' });
    } catch (error) {
      return json(res, 500, { error: textError(error) || 'Internal error' });
    }
  });

  await refresh();
  return {
    server,
    async close() {
      stopPolling();
      for (const client of clients) { try { client.end(); } catch {} }
      clients.clear();
      if (!server.listening) return;
      await new Promise(resolve => server.close(() => resolve()));
    },
  };
}

export default createDashboard;
