import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import http from 'node:http';
import net from 'node:net';
import { PassThrough } from 'node:stream';
import { promises as fs } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import test from 'node:test';
import { createGitLensRuntime } from '../server/gitlens-runtime.mjs';

const exec = promisify(execFile);

// Fixture processes are in memory. Never let their PIDs reach the real OS process terminator.
function fixtureExecFile(command, args, options, callback) {
  if (command === 'taskkill') {
    queueMicrotask(() => callback(new Error('Fixture process has no OS PID'), '', ''));
    return;
  }
  return execFile(command, args, options, callback);
}

async function git(cwd, ...args) {
  return (await exec('git', ['-C', cwd, ...args], { encoding: 'utf8', windowsHide: true })).stdout;
}

async function fixture() {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'gitlen-runtime-'));
  await git(root, 'init', '-b', 'main');
  await git(root, 'config', 'user.name', 'Runtime Test');
  await git(root, 'config', 'user.email', 'runtime@example.invalid');
  return root;
}

function fakeChild() {
  const child = new EventEmitter();
  child.stdout = new PassThrough();
  child.stderr = new PassThrough();
  child.pid = 1_000_000_000;
  child.kill = () => { child.emit('close', 0, null); child.stdout.end(); child.stderr.end(); };
  return child;
}

async function serverFor(runtime) {
  const server = http.createServer(async (req, res) => {
    const handled = await runtime.handleRequest(req, res, new URL(req.url || '/', 'http://localhost'));
    if (!handled) { res.writeHead(404); res.end(); }
  });
  server.on('upgrade', (req, socket, head) => { runtime.handleUpgrade(req, socket, head); });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  return { server, base: `http://127.0.0.1:${server.address().port}` };
}

async function cleanup(root, runtime, server) {
  await runtime?.close();
  if (server?.listening) await new Promise(resolve => server.close(resolve));
  await fs.rm(root, { recursive: true, force: true, maxRetries: 8, retryDelay: 100 });
}

async function body(base, endpoint, options) {
  const response = await fetch(`${base}${endpoint}`, options);
  const text = await response.text();
  return { response, body: JSON.parse(text) };
}

test('consent gates start and installer uses official ID plus private shared extension directory', async () => {
  const root = await fixture();
  const dataDir = await fs.mkdtemp(path.join(os.tmpdir(), 'gitlen-runtime-data-'));
  const codeDir = await fs.mkdtemp(path.join(os.tmpdir(), 'gitlen-code-'));
  await fs.writeFile(path.join(codeDir, 'Code.exe'), 'fake');
  await fs.mkdir(path.join(codeDir, 'bin'), { recursive: true });
  await fs.writeFile(path.join(codeDir, 'bin', 'code-tunnel.exe'), 'fake');
  await fs.mkdir(path.join(codeDir, '6d62b1d5da', 'resources', 'app', 'out'), { recursive: true });
  await fs.writeFile(path.join(codeDir, 'bin', 'code.cmd'), '"%~dp0..\\Code.exe" "%~dp0..\\6d62b1d5da\\resources\\app\\out\\cli.js" %*');
  const extension = path.join(dataDir, 'server', 'extensions', 'eamodio.gitlens-99.1.0');
  await fs.mkdir(extension, { recursive: true });
  await fs.writeFile(path.join(extension, 'package.json'), JSON.stringify({ name: 'eamodio.gitlens', version: '99.1.0' }));
  const commands = [];
  let tunnelChild;
  let installVersion = '99.1.0';
  const spawnImpl = (command, args, options) => {
    commands.push({ command, args, options });
    const child = fakeChild();
    if (args.includes('serve-web')) {
      tunnelChild = child;
      setImmediate(() => child.stdout.emit('data', 'Web UI available at http://127.0.0.1:45678\n'));
    } else setImmediate(async () => {
      await fs.writeFile(path.join(extension, 'package.json'), JSON.stringify({ name: 'gitlens', version: installVersion }));
      await fs.writeFile(path.join(dataDir, 'server', 'extensions', 'extensions.json'), JSON.stringify([{ identifier: { id: 'eamodio.gitlens' }, version: installVersion }]));
      child.emit('close', 0, null);
    });
    return child;
  };
  const runtime = createGitLensRuntime({ dataDir, codeDir, platform: 'win32', execFileImpl: fixtureExecFile, env: { ...process.env, LOCALAPPDATA: '' }, spawnImpl });
  const { server, base } = await serverFor(runtime);
  try {
    const initial = await body(base, '/api/gitlens');
    assert.equal(initial.body.state, 'idle');
    assert.equal(initial.body.acceptLicenseRequired, true);
    assert.equal(initial.body.available, true);
    const denied = await body(base, '/api/gitlens/start', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ path: root }) });
    assert.equal(denied.response.status, 428);
    const started = await body(base, '/api/gitlens/start', { method: 'POST', headers: { 'content-type': 'application/json', origin: base }, body: JSON.stringify({ path: root, acceptLicense: true }) });
    assert.equal(started.response.status, 202);
    for (let i = 0; i < 20; i += 1) {
      const current = await body(base, '/api/gitlens');
      if (current.body.state === 'ready') break;
      await new Promise(resolve => setTimeout(resolve, 10));
    }
    const ready = await body(base, '/api/gitlens');
    assert.equal(ready.body.state, 'ready');
    assert.match(ready.body.instanceId, /^[a-f0-9]{16}$/);
    const installer = commands.find(command => !command.args.includes('serve-web'));
    assert.ok(installer.args.includes('eamodio.gitlens'));
    assert.equal(installer.args[0], path.join(codeDir, '6d62b1d5da', 'resources', 'app', 'out', 'cli.js'));
    assert.equal(installer.args[installer.args.indexOf('--extensions-dir') + 1], path.join(dataDir, 'server', 'extensions'));
    assert.equal(installer.args.includes('--user-data-dir'), true);
    assert.equal(commands.find(command => command.args.includes('serve-web')).args.includes('--accept-server-license-terms'), true);
    assert.equal(tunnelChild.pid > 0, true);
    const saved = JSON.parse(await fs.readFile(path.join(dataDir, 'consent.json'), 'utf8'));
    assert.equal(saved.acceptLicense, true);
    const settings = JSON.parse(await fs.readFile(path.join(dataDir, 'server', 'data', 'Machine', 'settings.json'), 'utf8'));
    assert.equal(settings['extensions.autoUpdate'], true);
    assert.equal(settings['extensions.autoCheckUpdates'], true);
    installVersion = '99.2.0';
    await body(base, '/api/gitlens/update', { method: 'POST', headers: { origin: base }, body: '{}' });
    for (let i = 0; i < 30; i += 1) {
      if ((await body(base, '/api/gitlens')).body.state === 'ready') break;
      await new Promise(resolve => setTimeout(resolve, 10));
    }
    const updated = (await body(base, '/api/gitlens')).body;
    assert.equal(updated.version, '99.2.0');
    assert.equal(updated.activeVersion, '99.1.0');
    assert.equal(updated.reloadRequired, true);
    const installCount = commands.filter(command => !command.args.includes('serve-web')).length;
    const applied = await body(base, '/api/gitlens/apply', { method: 'POST', headers: { 'content-type': 'application/json', origin: base }, body: JSON.stringify({ path: root }) });
    assert.equal(applied.response.status, 202);
    for (let i = 0; i < 20; i += 1) {
      if ((await body(base, '/api/gitlens')).body.state === 'ready') break;
      await new Promise(resolve => setTimeout(resolve, 10));
    }
    const appliedStatus = (await body(base, '/api/gitlens')).body;
    assert.equal(appliedStatus.state, 'ready');
    assert.equal(appliedStatus.activeVersion, '99.2.0');
    assert.notEqual(appliedStatus.instanceId, ready.body.instanceId);
    assert.equal(appliedStatus.reloadRequired, false);
    assert.equal(commands.filter(command => command.args.includes('serve-web')).length, 2);
    assert.equal(commands.filter(command => !command.args.includes('serve-web')).length, installCount);
  } finally { await cleanup(dataDir, runtime, server); await fs.rm(root, { recursive: true, force: true }); }
});

test('same-origin registration is enforced and HTTP/WebSocket proxy injects private token', async () => {
  const root = await fixture();
  const dataDir = await fs.mkdtemp(path.join(os.tmpdir(), 'gitlen-runtime-data-'));
  const codeDir = await fs.mkdtemp(path.join(os.tmpdir(), 'gitlen-code-'));
  await fs.writeFile(path.join(codeDir, 'Code.exe'), 'fake');
  await fs.mkdir(path.join(codeDir, 'bin'), { recursive: true });
  await fs.writeFile(path.join(codeDir, 'bin', 'code-tunnel.exe'), 'fake');
  await fs.writeFile(path.join(dataDir, 'consent.json'), JSON.stringify({ acceptLicense: true }));
  const requests = [];
  const upstream = net.createServer(socket => {
    socket.once('data', data => {
      const request = data.toString();
      requests.push(request);
      const firstLine = request.split('\r\n')[0];
      if (/upgrade:\s*websocket/i.test(request)) {
        assert.match(firstLine, /GET \/gitlens\/socket\?tkn=/);
        socket.write('HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n');
      } else {
        assert.doesNotMatch(firstLine, /[?&]tkn=/);
        assert.match(request, /cookie:.*vscode-tkn=[a-f0-9]+/i);
        assert.match(request, /x-forwarded-host: 127\.0\.0\.1:/i);
        const response = `HTTP/1.1 200 OK\r\ncontent-type: text/plain\r\ncontent-length: ${Buffer.byteLength(`${firstLine}|${request.match(/^Host: (.+)$/mi)?.[1] || ''}`)}\r\n\r\n${firstLine}|${request.match(/^Host: (.+)$/mi)?.[1] || ''}`;
        socket.end(response);
      }
    });
  });
  await new Promise(resolve => upstream.listen(0, '127.0.0.1', resolve));
  const port = upstream.address().port;
  const spawnImpl = (command, args) => {
    const child = fakeChild();
    if (args.includes('serve-web')) setImmediate(() => child.stdout.emit('data', `Web UI available at http://127.0.0.1:${port}\n`));
    else setImmediate(() => child.emit('close', 0, null));
    return child;
  };
  const runtime = createGitLensRuntime({ dataDir, codeDir, platform: 'win32', execFileImpl: fixtureExecFile, env: { ...process.env, LOCALAPPDATA: '' }, spawnImpl });
  const { server, base } = await serverFor(runtime);
  try {
    const evil = await body(base, '/api/gitlens/update', { method: 'POST', headers: { origin: 'https://evil.example' }, body: '{}' });
    assert.equal(evil.response.status, 403);
    await body(base, '/api/gitlens/start', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ path: root }) });
    for (let i = 0; i < 20; i += 1) { if ((await body(base, '/api/gitlens')).body.state === 'ready') break; await new Promise(resolve => setTimeout(resolve, 10)); }
    const proxied = await fetch(`${base}/gitlens/hello?x=1`);
    const value = await proxied.text();
    assert.equal(proxied.status, 200);
    assert.match(value, /GET \/gitlens\/hello\?x=1 HTTP/);
    assert.match(value, /127\.0\.0\.1:/);
    await (await fetch(`${base}/gitlens/hello`, { headers: { cookie: 'pixlens.language=zh-CN; vscode.nls.locale=en', 'accept-language': 'en-US' } })).text();
    assert.match(requests.at(-1), /accept-language: zh-cn/i);
    assert.match(requests.at(-1), /vscode\.nls\.locale=zh-cn/i);
    assert.doesNotMatch(requests.at(-1), /vscode\.nls\.locale=en/);
    await (await fetch(`${base}/gitlens/hello?locale=en`, { headers: { cookie: 'pixlens.language=zh-CN' } })).text();
    assert.match(requests.at(-1), /accept-language: en\r\n/i);
    assert.match(requests.at(-1), /vscode\.nls\.locale=en/);
    const ws = net.connect(server.address().port, '127.0.0.1');
    const handshake = new Promise((resolve, reject) => {
      let text = '';
      ws.on('data', data => { text += data.toString(); if (text.includes('\r\n\r\n')) resolve(text); });
      ws.once('error', reject);
    });
    ws.on('connect', () => ws.write(`GET /gitlens/socket HTTP/1.1\r\nHost: 127.0.0.1:${server.address().port}\r\nOrigin: ${base}\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n`));
    assert.match(await handshake, /101 Switching Protocols/);
    ws.destroy();
  } finally { await cleanup(dataDir, runtime, server); await new Promise(resolve => upstream.close(resolve)); await fs.rm(root, { recursive: true, force: true }); }
});

test('stop cancels an in-flight install before it can spawn the tunnel', async () => {
  const root = await fixture();
  const dataDir = await fs.mkdtemp(path.join(os.tmpdir(), 'gitlen-runtime-data-'));
  const codeDir = await fs.mkdtemp(path.join(os.tmpdir(), 'gitlen-code-'));
  await fs.writeFile(path.join(codeDir, 'Code.exe'), 'fake');
  await fs.mkdir(path.join(codeDir, 'bin'), { recursive: true });
  await fs.writeFile(path.join(codeDir, 'bin', 'code-tunnel.exe'), 'fake');
  await fs.writeFile(path.join(dataDir, 'consent.json'), JSON.stringify({ acceptLicense: true }));
  const extension = path.join(dataDir, 'server', 'extensions', 'eamodio.gitlens-1.0.0');
  await fs.mkdir(extension, { recursive: true });
  await fs.writeFile(path.join(extension, 'package.json'), JSON.stringify({ name: 'eamodio.gitlens', version: '1.0.0' }));
  let tunnelSpawned = false;
  const spawnImpl = (command, args) => {
    const child = fakeChild();
    if (args.includes('serve-web')) tunnelSpawned = true;
    // Installer remains pending until stop kills this owned child.
    return child;
  };
  const runtime = createGitLensRuntime({ dataDir, codeDir, platform: 'win32', execFileImpl: fixtureExecFile, env: { ...process.env, LOCALAPPDATA: '' }, spawnImpl });
  const { server, base } = await serverFor(runtime);
  try {
    const started = await body(base, '/api/gitlens/start', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ path: root }) });
    assert.equal(started.response.status, 202);
    const stopped = await body(base, '/api/gitlens/stop', { method: 'POST', headers: { origin: base }, body: '{}' });
    assert.equal(stopped.response.status, 200);
    await new Promise(resolve => setTimeout(resolve, 30));
    const current = await body(base, '/api/gitlens');
    assert.equal(current.body.state, 'idle');
    assert.equal(tunnelSpawned, false);
  } finally { await cleanup(dataDir, runtime, server); await fs.rm(root, { recursive: true, force: true }); }
});
