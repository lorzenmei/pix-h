/**
 * Pix Embedded Node.js DSH Plugin Host Sidecar.
 *
 * Runs real upstream DSH npm packages (host `lib/index.js` + serves unmodified `lib/client.js`)
 * on a loopback HTTP server reverse-proxied by Pix's Python `aiohttp` host.
 */
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { Cordis } from './cordis.mjs';
import { gateway, tools, registered, invokeTool, withSelection } from './gateway.mjs';
import { entries, entryFile, prepare, report } from './cordis-plan.mjs';
import { createPixBridgeServices, ensureDshShims } from './shims.mjs';

const runtimeDir = path.resolve(process.env.PIX_DSH_RUNTIME_DIR || path.join(os.homedir(), '.pi', 'pix', 'dsh-runtime'));
const dshHomeDir = path.resolve(process.env.PIX_DSH_HOME || path.join(os.homedir(), '.pi', 'pix', 'dsh-home'));
const pixDir = path.resolve(process.env.PIX_DIR || path.join(os.homedir(), '.pi', 'pix'));
const piAgentDir = path.resolve(process.env.PI_AGENT_DIR || path.join(os.homedir(), '.pi', 'agent'));
const listenPort = Number(process.env.PIX_DSH_SIDECAR_PORT || 0);

fs.mkdirSync(runtimeDir, { recursive: true });
fs.mkdirSync(dshHomeDir, { recursive: true });
process.env.PIX_DSH_HOME = dshHomeDir;
process.env.DSH_HOME = dshHomeDir;
// Leave desktop-capable plugins free to launch their own helper windows.
// Upstream dsh-pet sets DSH_PET_IN_PROCESS for its standalone app, where the
// window runs in-process; the embedded host still needs a separate overlay.

const pixBridge = createPixBridgeServices(pixDir, piAgentDir);
const gatewayUrl = process.env.PIX_DSH_GATEWAY_URL;
const gatewayToken = process.env.PIX_DSH_GATEWAY_TOKEN;
const toolsToken = process.env.PIX_DSH_TOOLS_TOKEN;
delete process.env.PIX_DSH_GATEWAY_TOKEN;
delete process.env.PIX_DSH_TOOLS_TOKEN;
const eventListeners = new Map(); // event -> Set<fn>
let groups = [];
let serverPort = 0;
let reload = Promise.resolve();

function makeLogger(scope = 'dsh-sidecar') {
  const logObj = {
    info: (...a) => console.error(`[${scope}]`, ...a),
    warn: (...a) => console.error(`[${scope}:warn]`, ...a),
    error: (...a) => console.error(`[${scope}:err]`, ...a),
    debug: () => {},
  };
  const fn = (child) => makeLogger(child ? `${scope}:${child}` : scope);
  return Object.assign(fn, logObj);
}

const rootLogger = makeLogger('dsh-sidecar');
const cordis = new Cordis(createHostApi, rootLogger.warn);

function emitEvent(event, ...args) {
  const set = eventListeners.get(event);
  if (!set) return;
  for (const fn of [...set]) {
    const failed = err => rootLogger.warn(`event ${event} handler failed:`, err?.message || err);
    try { Promise.resolve(fn(...args)).catch(failed); } catch (err) { failed(err); }
  }
}

function readInstalledRegistry() {
  const file = process.env.PIX_DSH_PLAN_FILE || path.join(runtimeDir, 'installed.json');
  try {
    if (!fs.existsSync(file)) return [];
    const data = JSON.parse(fs.readFileSync(file, 'utf8'));
    return Array.isArray(data?.plugins) ? data.plugins : [];
  } catch {
    return [];
  }
}

function allRoutes() {
  const list = [];
  for (const rec of cordis.records) {
    const pluginId = rec.parent.id;
    for (const r of rec.routes) {
      list.push({ pluginId, kind: r.kind || 'prefix', path: r.path, handler: r.handler });
    }
  }
  return list;
}

function allCommands() {
  const list = [];
  for (const rec of cordis.records) {
    const pluginId = rec.parent.id;
    for (const c of rec.commands) {
      list.push({
        pluginId,
        name: c.name,
        description: c.description || '',
        hint: c.input?.hint || '',
      });
    }
  }
  return list;
}

function createHostApi(rec, own, run, assertLive = () => {}) {
  const bridge = gateway(path.join(runtimeDir, 'plugin-data'), gatewayUrl, gatewayToken, rec, own, assertLive);
  if (run) run.config = bridge.config;
  // Keep model discovery, but do not advertise legacy streaming without AI consent.
  const { stream, ...llm } = pixBridge.llm;
  if (bridge.api.agents?.run) {
    llm.stream = async function* (request) {
      assertLive();
      const signals = [bridge.signal, AbortSignal.timeout(90000)];
      if (request?.signal) signals.push(request.signal);
      yield* stream({ ...request, signal: AbortSignal.any(signals) });
    };
  }
  const register = (list, item) => {
    list.push(item);
    return own(() => {
      const idx = list.indexOf(item);
      if (idx >= 0) list.splice(idx, 1);
    });
  };
  return {
    ...bridge.api,
    logger: makeLogger(rec.meta.id),
    webServer: {
      host: '127.0.0.1',
      get port() { return serverPort; },
      getOrigin: () => `http://127.0.0.1:${serverPort}`,
      register(spec) {
        if (typeof spec?.path !== 'string' || typeof spec.handler !== 'function') return () => {};
        return register(rec.routes, { kind: spec.kind || 'prefix', path: spec.path,
          handler: (...args) => withSelection(rec, () => spec.handler(...args)) });
      },
    },
    commands: {
      register(spec) {
        if (typeof spec?.name !== 'string') return () => {};
        return register(rec.commands, spec);
      },
    },
    connection: { authenticatedUrl: (baseUrl) => baseUrl },
    agentDefaultModel: pixBridge.agentDefaultModel,
    credentials: pixBridge.credentials,
    llm,
    on(event, handler) {
      if (typeof handler !== 'function') return () => {};
      if (!eventListeners.has(event)) eventListeners.set(event, new Set());
      const set = eventListeners.get(event);
      set.add(handler);
      return own(() => {
        if (set.delete(handler) && !set.size) eventListeners.delete(event);
      });
    },
    emit: emitEvent,
  };
}

function syncAllPlugins(stopping = false) {
  reload = reload.catch(err => rootLogger.error('previous reload failed:', err)).then(async () => {
    if (!stopping) ensureDshShims(runtimeDir);
    const desired = stopping ? [] : entries(readInstalledRegistry());
    const previous = new Map(cordis.records.map(r => [r.key, r]));
    // Imports may wait on top-level await; activation still follows plan order.
    const imports = [];
    for (const group of desired) {
      for (const [i, rec] of group.records.entries()) {
        const old = previous.get(rec.key);
        if (old && old.status !== 'error' && !old.root?.error) group.records[i] = old;
        else imports.push(prepare(runtimeDir, rec));
      }
    }
    await Promise.all(imports);
    groups = desired;
    await cordis.replace(groups.flatMap(g => g.records));
  });
  return reload;
}

function sendJson(res, status, obj) {
  const body = JSON.stringify(obj);
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
  res.end(body);
}

async function readJsonBody(req, limit = Infinity) {
  const chunks = [];
  for await (const c of req) {
    limit -= c.length;
    if (limit < 0) throw Error('Request too large');
    chunks.push(c);
  }
  if (!chunks.length) return {};
  return JSON.parse(Buffer.concat(chunks).toString('utf8'));
}

function resolveClientPath(pkgId) {
  for (const { records } of entries(readInstalledRegistry())) {
    const rec = records.find(r => r.meta.id === pkgId || r.meta.npm_name === pkgId);
    if (rec && !rec.status && rec.meta.client_entry) return entryFile(runtimeDir, rec, rec.meta.client_entry);
  }
  return null;
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url || '/', `http://127.0.0.1:${serverPort || 80}`);
  const p = url.pathname;

  // Pi extension only. Do not expose a tool execution endpoint to the browser proxy.
  if (p === '/_pix/tools' || p === '/_pix/tools/call') {
    if (!toolsToken || req.headers.origin || req.headers.authorization !== `Bearer ${toolsToken}`) {
      return sendJson(res, 403, { error: 'Forbidden' });
    }
    if (p === '/_pix/tools' && req.method === 'GET') return sendJson(res, 200, tools());
    if (p !== '/_pix/tools/call' || req.method !== 'POST') return sendJson(res, 405, {});
    const call = new AbortController();
    res.on('close', () => call.abort());
    try {
      const result = await invokeTool(await readJsonBody(req, 128 * 1024), call.signal);
      return sendJson(res, 200, result);
    } catch (err) {
      return sendJson(res, 400, { error: String(err?.message || 'Tool failed').slice(0, 512) });
    }
  }

  // Internal control routes
  if (p.startsWith('/_pix/') && gatewayToken && (req.headers.origin || req.headers.authorization !== 'Bearer ' + gatewayToken)) {
    return sendJson(res, 403, { error: 'Forbidden' });
  }
  // Browser SDK reads form schemas/values here; writes still go through the plugin's own settings.
  if (p === '/_pix/config' && req.method === 'GET') {
    const url2 = new URL(req.url || '/', `http://127.0.0.1:${serverPort || 80}`);
    const id = url2.searchParams.get('entry');
    const rec = cordis.records.find(r => (r.meta.entry_id || r.meta.id) === id && !r.retired);
    if (!rec) return sendJson(res, 404, { error: 'Unknown DSH entry' });
    const bundle = rec.parent.bundle_entries?.some(e => e.entry_id === (rec.meta.entry_id || rec.meta.id));
    // The browser may read form schemas only for components that own a client entry.
    if (!bundle && !rec.meta.client_entry) return sendJson(res, 403, { error: 'Entry has no client' });
    // Volatile fields arrive as { get() {} } live references; the browser wants their current text.
    const serializable = value => {
      const plain = item => {
        if (item === null || typeof item !== 'object') return item
        if (typeof item.get === 'function' && Object.keys(item).length === 1) return plain(item.get())
        if (Array.isArray(item)) return item.map(plain)
        return Object.fromEntries(Object.entries(item).map(([k, v]) => [k, plain(v)]))
      }
      try { return JSON.parse(JSON.stringify(plain(value) ?? null)); } catch { return null; }
    };
    return sendJson(res, 200, {
      ok: true, entry: rec.meta.entry_id || rec.meta.id, name: rec.meta.npm_name,
      schema: serializable(rec.schema && { type: rec.schema.type, dict: Object.fromEntries(
        Object.entries(rec.schema.dict ?? rec.schema.meta?.dict ?? {}).map(([k, s]) => [k, { ...s?.meta, type: s?.type }])) }),
      value: (() => { try { return serializable(cordis.configOf(rec)); } catch (err) { return { error: String(err.message || err) }; } })(),
    });
  }
  if (p === '/_pix/settings' && req.method === 'POST') {
    // Browser form save. Only the entry's own alias may be mutated, never an arbitrary namespace.
    try {
      const body = await readJsonBody(req, 64 * 1024);
      const rec = cordis.records.find(r => (r.meta.entry_id || r.meta.id) === body.entry && !r.retired);
      const api = rec && cordis.configOf(rec) !== null && rec.root.run && rec.api;
      if (!api || typeof api.settings?.mutate !== 'function') return sendJson(res, 409, { error: 'Entry is not active' });
      await api.settings.mutate(rec.meta.id, body.operations);
      return sendJson(res, 200, { ok: true });
    } catch (err) {
      return sendJson(res, 400, { ok: false, error: String(err?.message || err).slice(0, 300) });
    }
  }
  if (p === '/_pix/health' && req.method === 'GET') {
    const plugins = groups.map(group => ({ ...report(group, cordis), tools: registered(group.parent.id),
      gatewayRevision: group.parent.gateway?.revision }));
    return sendJson(res, 200, {
      ok: true,
      port: serverPort,
      plugins,
      routes: allRoutes().map(({ pluginId, kind, path: rp }) => ({ pluginId, kind, path: rp })),
      commands: allCommands(),
    });
  }

  if (p === '/_pix/reload' && req.method === 'POST') {
    try { await syncAllPlugins(); }
    catch (err) { return sendJson(res, 500, { ok: false, error: String(err) }); }
    return sendJson(res, 200, {
      ok: true,
      routes: allRoutes().map(({ pluginId, kind, path: rp }) => ({ pluginId, kind, path: rp })),
    });
  }

  if (p === '/_pix/event' && req.method === 'POST') {
    try {
      const body = await readJsonBody(req);
      if (typeof body.event === 'string') emitEvent(body.event, body.data);
      return sendJson(res, 200, { ok: true });
    } catch (err) {
      return sendJson(res, 400, { ok: false, error: String(err) });
    }
  }

  if (p === '/_pix/command' && req.method === 'POST') {
    try {
      const body = await readJsonBody(req);
      const name = String(body.name || '').replace(/^\//, '').trim();
      const rawInput = String(body.rawInput || '');
      for (const rec of cordis.records) {
        if (body.pluginId && rec.parent.id !== body.pluginId) continue;
        const hit = rec.commands.find((c) => c.name === name);
        if (hit && typeof hit.handler === 'function') {
          const out = await withSelection(rec, () => hit.handler({ rawInput, args: body.args || [], sessionId: body.sessionId || '' }));
          return sendJson(res, 200, { ok: true, result: out });
        }
      }
      return sendJson(res, 404, { ok: false, error: `command not found: /${name}` });
    } catch (err) {
      return sendJson(res, 500, { ok: false, error: String(err) });
    }
  }

  if (p.startsWith('/_pix/client/') && req.method === 'GET') {
    const pkgId = decodeURIComponent(p.slice('/_pix/client/'.length));
    const file = resolveClientPath(pkgId);
    if (!file) return sendJson(res, 404, { ok: false, error: 'client bundle not found' });
    res.writeHead(200, { 'Content-Type': 'application/javascript; charset=utf-8', 'Cache-Control': 'no-store' });
    return fs.createReadStream(file).pipe(res);
  }

  // Dispatch to plugin-registered HTTP routes (exact first, then longest prefix)
  const routes = allRoutes();
  let matched = routes.find((r) => r.kind === 'exact' && p === r.path);
  if (!matched) {
    const prefixes = routes
      .filter((r) => r.kind !== 'exact' && (p === r.path || p.startsWith(r.path.endsWith('/') ? r.path : r.path + '/')))
      .sort((a, b) => b.path.length - a.path.length);
    matched = prefixes[0];
  }
  if (matched) {
    try {
      await matched.handler(req, res);
    } catch (err) {
      if (!res.headersSent) sendJson(res, 500, { ok: false, error: String(err?.message || err) });
    }
    return;
  }

  return sendJson(res, 404, { ok: false, error: `no DSH plugin route for ${p}` });
});

async function shutdown() {
  await syncAllPlugins(true);
  server.close(() => process.exit(0));
  setTimeout(() => process.exit(0), 2000).unref();
}

process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);

server.listen(listenPort, '127.0.0.1', async () => {
  const addr = server.address();
  serverPort = typeof addr === 'object' && addr ? addr.port : listenPort;
  await syncAllPlugins();
  console.log(`PIX_DSH_SIDECAR_PORT=${serverPort}`);
});
