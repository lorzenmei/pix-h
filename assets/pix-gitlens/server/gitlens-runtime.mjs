import http from 'node:http';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { promises as fs } from 'node:fs';
import { existsSync, readFileSync } from 'node:fs';
import { execFile, spawn } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { languageFromCookie, normalizeLanguage } from '../public/i18n.mjs';

const GITLENS_ID = 'eamodio.gitlens';
const MAX_BODY = 64 * 1024;
const START_TIMEOUT = 120_000;

function cleanError(error) {
  return String(error?.stderr || error?.message || error || 'Unknown error').replace(/connection-token\s+\S+/gi, 'connection-token [redacted]').replace(/tkn=[^&\s]+/gi, 'tkn=[redacted]').replace(/\s+/g, ' ').trim().slice(0, 800);
}

function command(execFileImpl, command, args, options = {}) {
  return new Promise((resolve, reject) => {
    execFileImpl(command, args, { ...options, encoding: 'utf8', windowsHide: true }, (error, stdout, stderr) => {
      if (error) { error.stdout = stdout || ''; error.stderr = stderr || ''; reject(error); }
      else resolve({ stdout: stdout || '', stderr: stderr || '' });
    });
  });
}

function isLoopbackHost(host) {
  if (!host) return true;
  const name = host.replace(/^\[/, '').replace(/\]:\d+$/, '').replace(/:\d+$/, '').replace(/\]$/, '').toLowerCase();
  return name === 'localhost' || name === '127.0.0.1' || name === '::1';
}

function sameOrigin(origin, host) {
  if (!origin) return true;
  try {
    const value = new URL(origin);
    return (value.protocol === 'http:' || value.protocol === 'https:') && isLoopbackHost(value.hostname) && value.host.toLowerCase() === String(host || '').toLowerCase();
  } catch { return false; }
}

function json(res, status, value) {
  const body = JSON.stringify(value);
  if (!res.headersSent) res.writeHead(status, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' });
  res.end(body);
}

async function readBody(req) {
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > MAX_BODY) throw Object.assign(new Error('Request body too large'), { statusCode: 413 });
    chunks.push(chunk);
  }
  return Buffer.concat(chunks).toString('utf8');
}

function gitRoot(execFileImpl, value) {
  return command(execFileImpl, 'git', ['-C', value, 'rev-parse', '--show-toplevel']).then(result => path.resolve(result.stdout.trim()));
}

function processRun(spawnImpl, commandName, args, options = {}, onChild) {
  return new Promise((resolve, reject) => {
    const child = spawnImpl(commandName, args, { ...options, shell: false, windowsHide: true });
    onChild?.(child);
    let stdout = '';
    let stderr = '';
    child.stdout?.on('data', value => { stdout += String(value); });
    child.stderr?.on('data', value => { stderr += String(value); });
    child.once('error', reject);
    child.once('close', (code, signal) => code === 0 ? resolve({ stdout, stderr }) : reject(Object.assign(new Error(`Command exited ${code ?? signal}`), { stdout, stderr, code })));
  });
}

function discoverPaths(platform, env, explicitDir) {
  const codeDir = explicitDir || env.PIX_GITLENS_CODE_DIR;
  if (platform === 'win32') {
    const bases = [];
    if (codeDir) bases.push(codeDir);
    if (env.LOCALAPPDATA) bases.push(path.join(env.LOCALAPPDATA, 'Programs', 'Microsoft VS Code'));
    if (env.ProgramFiles) bases.push(path.join(env.ProgramFiles, 'Microsoft VS Code'));
    if (env['ProgramW6432']) bases.push(path.join(env['ProgramW6432'], 'Microsoft VS Code'));
    for (const candidate of bases) {
      const base = candidate.toLowerCase().endsWith('.exe') ? path.dirname(candidate) : candidate;
      const code = path.join(base, 'Code.exe');
      const tunnel = path.join(base, 'bin', 'code-tunnel.exe');
      if (existsSync(code) || explicitDir || env.PIX_GITLENS_CODE_DIR) {
        let cli = path.join(base, 'resources', 'app', 'out', 'cli.js');
        try {
          const commandFile = path.join(base, 'bin', 'code.cmd');
          const commandText = readFileSync(commandFile, 'utf8');
          const match = commandText.match(/"%~dp0([^"\r\n]*resources[\\/]app[\\/]out[\\/]cli\.js)"/i);
          if (match) cli = path.resolve(path.dirname(commandFile), match[1].replaceAll('\\', path.sep));
        } catch { /* use the legacy root resources path */ }
        return { code, tunnel, cli };
      }
    }
    return { code: null, tunnel: null, cli: null };
  }
  return { code: codeDir ? path.join(codeDir, 'bin', 'code') : 'code', tunnel: codeDir ? path.join(codeDir, 'bin', 'code-tunnel') : 'code-tunnel', cli: null };
}

async function extensionVersion(fsImpl, extensionRoot) {
  try {
    const active = JSON.parse(await fsImpl.readFile(path.join(extensionRoot, 'extensions.json'), 'utf8'));
    const entries = Array.isArray(active) ? active.map(entry => [entry?.identifier?.id || entry?.id, entry]) : (Array.isArray(active?.extensions) ? active.extensions.map(entry => [entry?.identifier?.id || entry?.id, entry]) : Object.entries(active || {}));
    const matching = entries.find(([id]) => String(id || '').toLowerCase() === GITLENS_ID);
    if (matching?.[1]?.version) return String(matching[1].version);
  } catch { /* fall back to extension directories */ }
  try {
    const entries = await fsImpl.readdir(extensionRoot, { withFileTypes: true });
    const candidates = entries.filter(entry => entry.isDirectory() && (entry.name === GITLENS_ID || entry.name.startsWith(`${GITLENS_ID}-`))).sort((a, b) => {
      const av = a.name.match(/(\d+(?:\.\d+){0,3})$/)?.[1]?.split('.').map(Number) || [];
      const bv = b.name.match(/(\d+(?:\.\d+){0,3})$/)?.[1]?.split('.').map(Number) || [];
      for (let i = 0; i < Math.max(av.length, bv.length); i += 1) if ((bv[i] || 0) !== (av[i] || 0)) return (bv[i] || 0) - (av[i] || 0);
      return b.name.localeCompare(a.name);
    });
    for (const entry of candidates) {
      try {
        const value = JSON.parse(await fsImpl.readFile(path.join(extensionRoot, entry.name, 'package.json'), 'utf8'));
        if (value.version) return String(value.version);
      } catch { /* continue */ }
    }
  } catch { /* not installed */ }
  return null;
}

export function createGitLensRuntime({
  dataDir,
  platform = process.platform,
  env = process.env,
  codeDir,
  execFileImpl = execFile,
  spawnImpl = spawn,
  fsImpl = fs,
  httpRequest = http.request,
  netConnect = net.connect,
} = {}) {
  if (!dataDir) throw new Error('dataDir is required');
  const root = path.resolve(dataDir);
  const paths = {
    consent: path.join(root, 'consent.json'),
    server: path.join(root, 'server'),
    extensions: path.join(root, 'server', 'extensions'),
    bootstrapUser: path.join(root, 'bootstrap-user'),
    cli: path.join(root, 'cli'),
    settings: path.join(root, 'server', 'data', 'Machine', 'settings.json'),
  };
  const discovered = discoverPaths(platform, env, codeDir);
  const state = {
    state: 'idle', version: null, activeVersion: null, instanceId: null, available: Boolean(discovered.code && discovered.tunnel),
    acceptLicenseRequired: true, error: null, updatePolicy: 'on-start-and-auto', url: '/gitlens/', reloadRequired: false,
  };
  let consentReady;
  let startTask = null;
  let installerChild = null;
  let child = null;
  let operationGeneration = 0;
  let stopRequested = false;
  let privatePort = 0;
  let connectionToken = '';
  const sockets = new Set();

  async function ensureInit() {
    if (!consentReady) {
      consentReady = (async () => {
        try {
          const saved = JSON.parse(await fsImpl.readFile(paths.consent, 'utf8'));
          state.acceptLicenseRequired = saved.acceptLicense !== true;
        } catch { state.acceptLicenseRequired = true; }
      })();
    }
    await consentReady;
    state.version = await extensionVersion(fsImpl, paths.extensions);
    if (state.activeVersion && state.version && state.version !== state.activeVersion) state.reloadRequired = true;
  }

  async function saveConsent() {
    await fsImpl.mkdir(root, { recursive: true });
    await fsImpl.writeFile(paths.consent, JSON.stringify({ acceptLicense: true }) + os.EOL, 'utf8');
    state.acceptLicenseRequired = false;
  }

  function status() { return { ...state }; }

  async function installLatest() {
    state.state = 'updating';
    await fsImpl.mkdir(paths.extensions, { recursive: true });
    await fsImpl.mkdir(paths.bootstrapUser, { recursive: true });
    await fsImpl.mkdir(paths.server, { recursive: true });
    await fsImpl.mkdir(path.dirname(paths.settings), { recursive: true });
    let settings = {};
    try { settings = JSON.parse(await fsImpl.readFile(paths.settings, 'utf8')); } catch { /* first run */ }
    settings['extensions.autoUpdate'] = true;
    settings['extensions.autoCheckUpdates'] = true;
    settings['workbench.colorTheme'] ??= 'Default Dark Modern';
    settings['workbench.startupEditor'] ??= 'none';
    settings['workbench.secondarySideBar.defaultVisibility'] ??= 'hidden';
    await fsImpl.writeFile(paths.settings, `${JSON.stringify(settings, null, 2)}\n`, 'utf8');
    const args = platform === 'win32' || codeDir
      ? [discovered.cli || path.join(discovered.code ? path.dirname(discovered.code) : '', 'resources', 'app', 'out', 'cli.js'), '--install-extension', GITLENS_ID, '--force', '--extensions-dir', paths.extensions, '--user-data-dir', paths.bootstrapUser]
      : ['--install-extension', GITLENS_ID, '--force', '--extensions-dir', paths.extensions, '--user-data-dir', paths.bootstrapUser];
    try {
      await processRun(spawnImpl, discovered.code, args, { env: { ...env, ELECTRON_RUN_AS_NODE: '1' }, cwd: root }, value => { installerChild = value; });
    } catch (error) {
      const installed = await extensionVersion(fsImpl, paths.extensions);
      if (!installed) throw new Error(`GitLens installation failed: ${cleanError(error)}. Install VS Code or set PIX_GITLENS_CODE_DIR.`);
      state.error = `GitLens update unavailable; using installed ${installed}: ${cleanError(error)}`;
    } finally { installerChild = null; }
    state.version = await extensionVersion(fsImpl, paths.extensions) || state.version;
  }

  function tunnelArgs(folder) {
    connectionToken = randomBytes(24).toString('hex');
    return ['serve-web', '--host', '127.0.0.1', '--port', '0', '--server-base-path', '/gitlens', '--server-data-dir', paths.server, '--default-folder', folder, '--connection-token', connectionToken, '--accept-server-license-terms', '--cli-data-dir', paths.cli];
  }

  async function launch(folder, generation) {
    if (!discovered.tunnel) throw new Error('GitLens runtime unavailable. Install VS Code or set PIX_GITLENS_CODE_DIR.');
    const args = tunnelArgs(folder);
    const processChild = spawnImpl(discovered.tunnel, args, { env: { ...env }, cwd: root, shell: false, windowsHide: true });
    child = processChild;
    processChild.once('close', code => {
      if (generation === operationGeneration && state.state === 'ready') {
        privatePort = 0;
        state.state = 'error';
        state.error = `GitLens runtime exited unexpectedly (${code ?? 'unknown'})`;
      }
    });
    let output = '';
    const found = new Promise((resolve, reject) => {
      let timer = setTimeout(() => reject(new Error('GitLens web server did not report a port')), START_TIMEOUT);
      timer.unref?.();
      const onData = value => {
        output += String(value);
        const match = output.match(/(?:https?:\/\/)?(?:127\.0\.0\.1|localhost):([0-9]+)/i);
        if (match) { clearTimeout(timer); resolve(Number(match[1])); }
      };
      processChild.stdout?.on('data', onData);
      processChild.stderr?.on('data', onData);
      processChild.once('error', error => { clearTimeout(timer); reject(error); });
      processChild.once('close', code => { if (!privatePort && code !== 0) { clearTimeout(timer); reject(new Error(`GitLens runtime exited ${code}: ${cleanError(output)}`)); } });
    });
    privatePort = await found;
    state.instanceId = randomBytes(8).toString('hex');
  }

  async function start(folder, { skipUpdate = false } = {}) {
    if (state.state === 'ready' || state.state === 'starting' || state.state === 'updating') return;
    const generation = ++operationGeneration;
    stopRequested = false;
    state.state = 'starting'; state.error = null; state.reloadRequired = false;
    startTask = (async () => {
      if (!skipUpdate) await installLatest();
      if (generation !== operationGeneration || stopRequested) throw new Error('GitLens start cancelled');
      await launch(folder, generation);
      if (generation !== operationGeneration || stopRequested) throw new Error('GitLens start cancelled');
      state.activeVersion = state.version;
      state.state = 'ready';
    })().catch(error => { if (generation === operationGeneration && !stopRequested) { state.state = 'error'; state.error = cleanError(error); } throw error; }).finally(() => { startTask = null; });
    startTask.catch(() => {});
  }

  async function stopProcess() {
    operationGeneration += 1;
    stopRequested = true;
    for (const socket of sockets) { try { socket.destroy(); } catch {} }
    sockets.clear();
    privatePort = 0;
    const owned = child;
    const installing = installerChild;
    installerChild = null;
    child = null;
    state.activeVersion = null;
    state.instanceId = null;
    for (const processChild of [installing, owned]) {
      if (!processChild || Number.isInteger(processChild.exitCode) || processChild.signalCode) continue;
      // On Windows terminate the owned tree before its parent, while the PID still identifies the tree.
      if (platform === 'win32' && Number.isInteger(processChild.pid) && processChild.pid > 0) {
        try { await command(execFileImpl, 'taskkill', ['/PID', String(processChild.pid), '/T', '/F']); continue; } catch { /* already gone, or fall back to the owned handle */ }
      }
      try { processChild.kill(); } catch {}
    }
  }

  async function update() {
    if (state.state === 'updating') return;
    const previousVersion = state.version;
    state.state = 'updating'; state.error = null;
    try { await installLatest(); state.reloadRequired = state.version !== previousVersion; state.state = privatePort ? 'ready' : 'idle'; }
    catch (error) { state.state = privatePort ? 'ready' : 'error'; state.error = cleanError(error); }
  }

  function proxyPath(requestPath, websocket = false) {
    const value = requestPath.startsWith('/gitlens') ? requestPath : '/gitlens/';
    const url = new URL(value, 'http://127.0.0.1');
    if (!url.pathname.endsWith('/') && url.pathname === '/gitlens') url.pathname = '/gitlens/';
    // The HTML endpoint redirects away from a query token. Re-injecting it on
    // every HTTP request causes an endless redirect; authenticate HTTP by cookie.
    if (websocket) url.searchParams.set('tkn', connectionToken);
    else url.searchParams.delete('tkn');
    return `${url.pathname}${url.search}`;
  }

  function proxy(req, res, requestUrl) {
    if (!privatePort) return json(res, 503, { error: 'GitLens runtime is not running' });
    const language = normalizeLanguage(requestUrl.searchParams.get('locale') || languageFromCookie(req.headers.cookie) || req.headers['accept-language']);
    const locale = language === 'zh-CN' ? 'zh-cn' : 'en';
    const cookie = String(req.headers.cookie || '').split(';').map(value => value.trim()).filter(value => value && !value.startsWith('vscode-tkn=') && !value.startsWith('vscode.nls.locale=')).concat(`vscode-tkn=${connectionToken}`, `vscode.nls.locale=${locale}`).join('; ');
    const options = { hostname: '127.0.0.1', port: privatePort, method: req.method, path: proxyPath(requestUrl.pathname + requestUrl.search), headers: { ...req.headers, host: `127.0.0.1:${privatePort}`, 'x-forwarded-host': req.headers.host, 'x-forwarded-proto': 'http', 'accept-language': locale, cookie } };
    delete options.headers.connection;
    const upstream = httpRequest(options, response => {
      const headers = { ...response.headers };
      if (headers.location) headers.location = String(headers.location).replace(new RegExp(`https?://(?:127\\.0\\.0\\.1|localhost):${privatePort}(?:/gitlens)?`, 'ig'), '/gitlens/');
      res.writeHead(response.statusCode || 502, headers);
      response.pipe(res);
    });
    upstream.once('error', error => { if (!res.headersSent) json(res, 502, { error: cleanError(error) }); else res.destroy(); });
    req.pipe(upstream);
    sockets.add(upstream);
    upstream.once('close', () => sockets.delete(upstream));
  }

  async function handleUpgrade(req, socket, head) {
    const url = new URL(req.url || '/', 'http://localhost');
    if (!url.pathname.startsWith('/gitlens')) return false;
    if (!isLoopbackHost(req.headers.host) || !sameOrigin(req.headers.origin, req.headers.host) || !privatePort) { socket.destroy(); return true; }
    const target = netConnect(privatePort, '127.0.0.1');
    sockets.add(target);
    const headers = [];
    for (let i = 0; i < req.rawHeaders.length; i += 2) {
      const name = req.rawHeaders[i];
      if (name.toLowerCase() === 'host') headers.push(`Host: 127.0.0.1:${privatePort}`);
      else headers.push(`${name}: ${req.rawHeaders[i + 1]}`);
    }
    target.once('connect', () => {
      target.write(`GET ${proxyPath(url.pathname + url.search, true)} HTTP/1.1\r\n${headers.join('\r\n')}\r\n\r\n`);
      if (head?.length) target.write(head);
      socket.pipe(target).pipe(socket);
    });
    const close = () => { sockets.delete(target); try { socket.destroy(); } catch {} };
    target.once('error', close); target.once('close', close); socket.once('error', close); socket.once('close', () => { sockets.delete(target); try { target.destroy(); } catch {} });
    return true;
  }

  async function handleRequest(req, res, url) {
    const isApi = url.pathname === '/api/gitlens' || url.pathname.startsWith('/api/gitlens/');
    if (!isApi && url.pathname !== '/gitlens' && !url.pathname.startsWith('/gitlens/')) return false;
    if (isApi) await ensureInit();
    if (url.pathname === '/api/gitlens' && req.method === 'GET') { json(res, 200, status()); return true; }
    if (url.pathname === '/api/gitlens/start' && req.method === 'POST') {
      if (!isLoopbackHost(req.headers.host) || !sameOrigin(req.headers.origin, req.headers.host)) { json(res, 403, { error: 'Origin rejected' }); return true; }
      let body;
      try { body = JSON.parse(await readBody(req)); } catch (error) { json(res, error.statusCode || 400, { error: error.message === 'Request body too large' ? error.message : 'Invalid JSON' }); return true; }
      if (typeof body?.path !== 'string' || !body.path.trim()) { json(res, 400, { error: 'path is required' }); return true; }
      let folder;
      try { folder = await gitRoot(execFileImpl, body.path); } catch (error) { json(res, 400, { error: `Not a Git worktree: ${cleanError(error)}` }); return true; }
      if (body.acceptLicense === true) await saveConsent();
      if (state.acceptLicenseRequired) { json(res, 428, { ...status(), error: 'GitLens server license consent is required' }); return true; }
      try { await start(folder); } catch { /* state contains safe error */ }
      json(res, 202, status()); return true;
    }
    if (url.pathname === '/api/gitlens/update' && req.method === 'POST') {
      if (!isLoopbackHost(req.headers.host) || !sameOrigin(req.headers.origin, req.headers.host)) { json(res, 403, { error: 'Origin rejected' }); return true; }
      update().catch(() => {}); json(res, 202, status()); return true;
    }
    if (url.pathname === '/api/gitlens/apply' && req.method === 'POST') {
      if (!isLoopbackHost(req.headers.host) || !sameOrigin(req.headers.origin, req.headers.host)) { json(res, 403, { error: 'Origin rejected' }); return true; }
      let body;
      try { body = JSON.parse(await readBody(req)); } catch (error) { json(res, error.statusCode || 400, { error: error.message === 'Request body too large' ? error.message : 'Invalid JSON' }); return true; }
      if (typeof body?.path !== 'string' || !body.path.trim()) { json(res, 400, { error: 'path is required' }); return true; }
      let folder;
      try { folder = await gitRoot(execFileImpl, body.path); } catch (error) { json(res, 400, { error: `Not a Git worktree: ${cleanError(error)}` }); return true; }
      if (state.acceptLicenseRequired) { json(res, 428, { ...status(), error: 'GitLens server license consent is required' }); return true; }
      await stopProcess();
      state.state = 'idle';
      try { await start(folder, { skipUpdate: true }); } catch { /* state contains safe error */ }
      json(res, 202, status()); return true;
    }
    if (url.pathname === '/api/gitlens/stop' && req.method === 'POST') {
      if (!isLoopbackHost(req.headers.host) || !sameOrigin(req.headers.origin, req.headers.host)) { json(res, 403, { error: 'Origin rejected' }); return true; }
      await stopProcess(); state.state = 'idle'; state.error = null; json(res, 200, status()); return true;
    }
    if (url.pathname === '/gitlens' || url.pathname.startsWith('/gitlens/')) {
      if (req.method === 'GET' || req.method === 'POST' || req.method === 'PUT' || req.method === 'PATCH' || req.method === 'DELETE' || req.method === 'OPTIONS') { proxy(req, res, url); return true; }
    }
    return false;
  }

  async function close() { await stopProcess(); }
  return { handleRequest, handleUpgrade, close };
}

export default createGitLensRuntime;
