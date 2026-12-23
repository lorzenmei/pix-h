import { AsyncLocalStorage } from 'node:async_hooks';
import { createHash, randomUUID } from 'node:crypto';
import { persistence } from './persistence.mjs';

const selected = new AsyncLocalStorage();
const records = new Map();
function live(row) {
  if (row.rec.retired || !row.owner) return false;
  for (let run = row.owner; run; run = run.job.parent) {
    if (!run.live || run.pending || run.job.error) return false;
  }
  return true;
}

function register(rec, spec, own, assertLive) {
  const owner = assertLive();
  if (typeof spec?.name !== 'string' || !/^[a-zA-Z0-9_-]{1,128}$/.test(spec.name)
      || typeof spec.execute !== 'function' || spec.parameters?.type !== 'object') {
    throw Error('Expected a named tool with object parameters and execute(args)');
  }
  const prefix = createHash('sha256').update(JSON.stringify([rec.parent.id, rec.meta.id, spec.name])).digest('hex').slice(0, 12);
  const name = `dsh_${prefix}_${spec.name.slice(0, 47)}`;
  if (records.has(name)) throw Error(`Duplicate tool: ${name}`);
  const description = `[${rec.meta.npm_name}] ${String(spec.description || spec.name)}`.slice(0, 2048);
  const schema = JSON.stringify(spec.parameters);
  if (Buffer.byteLength(schema) > 32768 || records.size >= 128) throw Error('Tool quota exceeded');
  const descriptor = { name, description, parameters: JSON.parse(schema), registration: randomUUID() };
  const row = { rec, owner, descriptor, spec, calls: new Set() };
  records.set(name, row);
  return own(() => {
    if (records.get(name) !== row) return;
    records.delete(name);
    for (const call of row.calls) call.abort();
  });
}

export function tools() {
  return [...records.values()].filter(live).map(r => r.descriptor);
}

export function registered(parent) {
  return [...records.values()].filter(r => live(r) && r.rec.parent.id === parent).map(r => r.descriptor.name);
}

export async function invokeTool({ name, registration, args }, signal) {
  const row = records.get(name);
  if (!row || !live(row) || registration !== row.descriptor.registration) throw Error('Tool expired');
  if (!args || Array.isArray(args) || typeof args !== 'object') throw Error('Invalid arguments');
  if (row.calls.size >= 8) throw Error('Too many concurrent calls');
  const call = new AbortController();
  const lifetime = AbortSignal.any([signal, call.signal, AbortSignal.timeout(60000)]);
  row.calls.add(call);
  try {
    const { spec } = row;
    // Bound the dispatcher even when a third-party handler ignores cancellation.
    const aborted = new Promise((_, reject) => {
      lifetime.addEventListener('abort', () => reject(Error('Tool cancelled')), { once: true });
    });
    lifetime.throwIfAborted();
    const value = await Promise.race([spec.execute(args, { signal: lifetime }), aborted]);
    lifetime.throwIfAborted();
    const blocks = spec.output?.render ? await Promise.race([spec.output.render(args, value), aborted])
      : [{ type: 'text', text: typeof value === 'string' ? value : JSON.stringify(value ?? null) }];
    lifetime.throwIfAborted();
    const content = blocks.filter(b => b?.type === 'text' && typeof b.text === 'string')
      .map(({ text }) => ({ type: 'text', text }));
    if (!content.length || Buffer.byteLength(JSON.stringify(content)) > 256 * 1024) throw Error('Invalid tool result');
    return { content };
  } finally { row.calls.delete(call); }
}

// Bind synchronous agents.get(id) to a fresh selection for this route/command only.
export async function withSelection(rec, fn) {
  if (!rec.selectChat) return fn();
  const chat = await rec.selectChat().catch(() => null);
  return selected.run(chat, fn);
}

export function gateway(root, url, token, rec, own, assertLive) {
  const store = persistence(root, rec, assertLive);
  const { settings, storage } = store;
  const api = { settings, storage };
  const { revision, grants = [] } = rec.parent.gateway || {};
  const lifetime = new AbortController();
  own(() => lifetime.abort());
  const request = async (op, action, payload = {}) => {
    assertLive();
    const res = await fetch(url, {
      method: 'POST', redirect: 'error',
      headers: { authorization: `Bearer ${token}`, 'content-type': 'application/json' },
      body: JSON.stringify({ ...payload, op, action, id: rec.parent.id, revision }),
      signal: AbortSignal.any([lifetime.signal, AbortSignal.timeout(action === 'run' ? 125000 : 5000)]),
    });
    if (!res.ok) {
      // Keep the HTTP status on the Error: DSH hosts like dsh-session-copy branch on `error.status`
      // (409 = the selected chat changed, 403 = capability not granted) before falling back.
      const err = Error(`${op}.${action}: ${res.status} ${res.statusText}`);
      err.status = res.status;
      throw err;
    }
    const value = await res.json();
    assertLive();
    return value;
  };
  if (grants.includes('tools')) api.tools = { register: spec => register(rec, spec, own, assertLive) };
  if (url && grants.includes('sessionQuery')) {
    const current = () => request('sessionQuery', 'current');
    api.sessionQuery = { current, list: async () => [await current()].filter(Boolean),
      messages: (sessionId, limit) => request('sessionQuery', 'messages', { sessionId, limit }),
      // DSH host contract used by transcript plugins (dsh-session-copy): the replay-validated log
      // as events. Pix has no separate model surface, so readSurface is the same active branch.
      readSession: sessionId => request('sessionQuery', 'readSession', { sessionId }),
      readSurface: sessionId => request('sessionQuery', 'readSession', { sessionId }) };
  }
  if (url && grants.includes('agents')) {
    const current = () => request('agents', 'current');
    const makeAgent = chat => chat && ({
      id: chat.id,
      inject(message) {
        const text = message?.content?.filter(b => b?.type === 'text').map(b => b.text).join('\n');
        if (message?.role !== 'user' || !text?.trim() || text.length > 8192) throw Error('Expected a user text draft');
        const result = request('agents', 'draft', { sessionId: chat.id, text });
        // Some DSH plugins enqueue synchronously and never await the review receipt.
        result.catch(err => console.error('Draft rejected:', err.message));
        return result;
      },
    });
    api.agents = {
      current: async () => makeAgent(await current()),
      get(sessionId) {
        const chat = selected.getStore();
        return chat && chat.id === sessionId ? makeAgent(chat) : undefined;
      },
    };
    if (grants.includes('agents.run')) api.agents.run = prompt => request('agents.run', 'run', { prompt });
    if (rec.root.run && !rec.selectChat) {
      rec.selectChat = current;
      own(() => { delete rec.selectChat; });
    }
  }
  return { api, config: () => store.config, signal: lifetime.signal };
}
