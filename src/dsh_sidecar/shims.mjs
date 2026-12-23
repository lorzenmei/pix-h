/**
 * Pure-JS DSH Host shims & Pix credential/LLM bridge for the Node DSH Sidecar.
 * Zero external npm dependencies required.
 */
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

function writePkg(baseDir, relName, pkgJson, indexCode) {
  const dir = path.join(baseDir, 'node_modules', ...relName.split('/'));
  fs.mkdirSync(dir, { recursive: true });
  const pkgPath = path.join(dir, 'package.json');
  const idxPath = path.join(dir, 'index.mjs');
  // Never replace an actual package installed by npm with a partial Pix shim.
  // Recognize our previous generated manifest before updating it in place.
  if (fs.existsSync(pkgPath)) {
    let old;
    try { old = JSON.parse(fs.readFileSync(pkgPath, 'utf8')); } catch { return; }
    const legacy = old.name === relName && old.main === './index.mjs' && old.exports?.['.'] === './index.mjs'
      && Object.keys(old).sort().join(',') === 'exports,main,name,type,version' && fs.existsSync(idxPath);
    if (!old.pixDshShim && !legacy) return;
  }
  const nextPkg = JSON.stringify({ ...pkgJson, pixDshShim: true }, null, 2);
  if (!fs.existsSync(pkgPath) || fs.readFileSync(pkgPath, 'utf8') !== nextPkg) {
    fs.writeFileSync(pkgPath, nextPkg, 'utf8');
  }
  if (!fs.existsSync(idxPath) || fs.readFileSync(idxPath, 'utf8') !== indexCode) {
    fs.writeFileSync(idxPath, indexCode, 'utf8');
  }
}

export function ensureDshShims(runtimeDir) {
  const schemasteryCode = `
function makeSchema(type, meta = {}) {
  const fn = (val) => (val === undefined ? meta.default : val);
  fn.type = type;
  fn.meta = { ...meta };
  // Schemastery also exposes structural fields directly on the schema.
  for (const key of ['dict', 'inner', 'list', 'value']) {
    if (Object.hasOwn(meta, key)) fn[key] = meta[key];
  }
  const chain = (key) => (v) => makeSchema(type, { ...fn.meta, [key]: v });
  fn.default = chain('default');
  fn.description = chain('description');
  fn.min = chain('min');
  fn.max = chain('max');
  fn.step = chain('step');
  fn.role = chain('role');
  fn.pattern = chain('pattern');
  fn.volatile = (value = true) => makeSchema(type, { ...fn.meta, volatile: value });
  fn.hidden = () => makeSchema(type, { ...fn.meta, hidden: true });
  fn.deprecated = () => makeSchema(type, { ...fn.meta, deprecated: true });
  fn.required = () => makeSchema(type, { ...fn.meta, required: true });
  fn.optional = () => makeSchema(type, { ...fn.meta, required: false });
  return fn;
}
const Schema = Object.assign(makeSchema('any'), {
  object: (dict = {}) => makeSchema('object', { dict }),
  string: () => makeSchema('string'),
  number: () => makeSchema('number'),
  natural: () => makeSchema('natural'),
  percent: () => makeSchema('percent'),
  boolean: () => makeSchema('boolean'),
  any: () => makeSchema('any'),
  array: (inner) => makeSchema('array', { inner }),
  dict: (inner) => makeSchema('dict', { inner }),
  union: (list = []) => makeSchema('union', { list }),
  intersect: (list = []) => makeSchema('intersect', { list }),
  const: (value) => makeSchema('const', { value }),
  literal: (value) => makeSchema('const', { value }),
  tuple: (list = []) => makeSchema('tuple', { list }),
  path: () => makeSchema('string', { role: 'path' }),
});
export default Schema;
export { Schema };
`;

  const homePathsCode = `
import os from 'node:os';
import path from 'node:path';
export function resolveDshHome() {
  return process.env.PIX_DSH_HOME || process.env.DSH_HOME || path.join(os.homedir(), '.pi', 'pix', 'dsh-home');
}
export default { resolveDshHome };
`;

  const credentialsCode = `
export function credentialRef(ref) { return ref; }
export default { credentialRef };
`;

  const llmCode = `
export function createUserMessage(input) {
  return { role: 'user', content: input?.content, source: input?.source };
}
export function createAssistantMessage(input) {
  return { role: 'assistant', content: input?.content, source: input?.source };
}
export class BlockAssembler {
  constructor() { this._chunks = []; }
  push(chunk) {
    if (chunk && typeof chunk === 'object' && chunk.type === 'text' && typeof chunk.text === 'string') {
      this._chunks.push(chunk.text);
    }
  }
  blocks() {
    const text = this._chunks.join('');
    return text === '' ? [] : [{ type: 'text', text }];
  }
}
export function ReasoningEffortId(id) { return id; }
export default { createUserMessage, createAssistantMessage, BlockAssembler, ReasoningEffortId };
`;

  const cordisCode = `
export class Context {
  constructor() { this._services = new Map(); }
  provide(name, value) { this._services.set(name, value); return () => this._services.delete(name); }
  get(name) { return this._services.get(name); }
}
export class Service {
  constructor(ctx, name) { this.ctx = ctx; this.name = name; }
}
export default { Context, Service };
`;

  writePkg(runtimeDir, '@deepseek-ai/schemastery', { name: '@deepseek-ai/schemastery', version: '3.18.4', type: 'module', main: './index.mjs', exports: { '.': './index.mjs' } }, schemasteryCode);
  writePkg(runtimeDir, '@deepseek-ai/dsh-home-paths', { name: '@deepseek-ai/dsh-home-paths', version: '0.2.0', type: 'module', main: './index.mjs', exports: { '.': './index.mjs' } }, homePathsCode);
  writePkg(runtimeDir, '@deepseek-ai/dsh-credentials', { name: '@deepseek-ai/dsh-credentials', version: '0.2.0', type: 'module', main: './index.mjs', exports: { '.': './index.mjs' } }, credentialsCode);
  writePkg(runtimeDir, '@deepseek-ai/dsh-llm', { name: '@deepseek-ai/dsh-llm', version: '0.2.0', type: 'module', main: './index.mjs', exports: { '.': './index.mjs' } }, llmCode);
  writePkg(runtimeDir, '@deepseek-ai/cordis', { name: '@deepseek-ai/cordis', version: '4.0.4', type: 'module', main: './index.mjs', exports: { '.': './index.mjs' } }, cordisCode);
}

function readJsonSafe(filePath, fallback = {}) {
  try {
    if (!fs.existsSync(filePath)) return fallback;
    const data = JSON.parse(fs.readFileSync(filePath, 'utf8'));
    return data && typeof data === 'object' ? data : fallback;
  } catch {
    return fallback;
  }
}

export function createPixBridgeServices(pixDir, piAgentDir) {
  const authPath = path.join(piAgentDir, 'auth.json');
  const modelsPath = path.join(piAgentDir, 'models.json');
  const pixCfgPath = path.join(pixDir, 'config.json');

  function getAuth() { return readJsonSafe(authPath, {}); }
  function getModelsCfg() { return readJsonSafe(modelsPath, {}); }
  function getPixCfg() { return readJsonSafe(pixCfgPath, {}); }

  function resolveApiKey(provider) {
    const p = String(provider || '').trim();
    const auth = getAuth();
    const entry = auth[p] || auth[p.toLowerCase()];
    if (typeof entry === 'string' && entry.trim()) return entry.trim();
    if (entry && typeof entry === 'object') {
      const k = entry.key || entry.apiKey || entry.access || entry.token;
      if (typeof k === 'string' && k.trim()) return k.trim();
    }
    const envMap = {
      deepseek: 'DEEPSEEK_API_KEY',
      openai: 'OPENAI_API_KEY',
      anthropic: 'ANTHROPIC_API_KEY',
      openrouter: 'OPENROUTER_API_KEY',
    };
    const envName = envMap[p.toLowerCase()] || `${p.toUpperCase().replace(/[^A-Z0-9]/g, '_')}_API_KEY`;
    return (process.env[envName] || '').trim() || undefined;
  }

  function resolveBaseUrl(provider) {
    const p = String(provider || '').trim();
    const mcfg = getModelsCfg();
    const providers = mcfg.providers && typeof mcfg.providers === 'object' ? mcfg.providers : {};
    const prov = providers[p] || providers[p.toLowerCase()];
    if (prov && typeof prov.baseUrl === 'string' && prov.baseUrl.trim()) {
      return prov.baseUrl.trim().replace(/\/+$/, '');
    }
    if (p.toLowerCase() === 'deepseek') return 'https://api.deepseek.com/v1';
    if (p.toLowerCase() === 'openai') return 'https://api.openai.com/v1';
    if (p.toLowerCase() === 'openrouter') return 'https://openrouter.ai/api/v1';
    return '';
  }

  function currentSelection() {
    const cfg = getPixCfg();
    const dm = cfg.default_model;
    if (Array.isArray(dm) && dm.length >= 2) {
      return { provider: String(dm[0] || ''), model: String(dm[1] || '') };
    }
    if (dm && typeof dm === 'object') {
      return { provider: String(dm.provider || ''), model: String(dm.id || dm.model || '') };
    }
    if (typeof dm === 'string' && dm.includes('/')) {
      const [provider, ...rest] = dm.split('/');
      return { provider, model: rest.join('/') };
    }
    return { provider: 'deepseek', model: 'deepseek-chat' };
  }

  function listProviders() {
    const auth = getAuth();
    const mcfg = getModelsCfg();
    const provs = mcfg.providers && typeof mcfg.providers === 'object' ? mcfg.providers : {};
    const names = new Set([...Object.keys(auth), ...Object.keys(provs)]);
    return [...names].map((id) => ({ id, name: id }));
  }

  async function listModels(provider) {
    const mcfg = getModelsCfg();
    const provs = mcfg.providers && typeof mcfg.providers === 'object' ? mcfg.providers : {};
    const prov = provs[provider] || provs[String(provider || '').toLowerCase()];
    const list = Array.isArray(prov?.models) ? prov.models : [];
    return list.map((m) => (typeof m === 'string' ? { id: m, name: m } : { id: m.id, name: m.name || m.id }));
  }

  async function resolveModelInfo(provider, model) {
    const sel = currentSelection();
    const p = provider || sel.provider;
    const m = model || sel.model;
    if (!p || !m) return undefined;
    return { provider: p, id: m, model: m, name: m };
  }

  function flattenContent(content) {
    if (typeof content === 'string') return content;
    if (Array.isArray(content)) {
      return content.map((b) => (typeof b === 'string' ? b : (b?.text || ''))).filter(Boolean).join('\n');
    }
    return String(content ?? '');
  }

  function stream(request) {
    return {
      async *[Symbol.asyncIterator]() {
        const sel = currentSelection();
        const provider = request?.provider || sel.provider;
        const model = request?.model || sel.model;
        const apiKey = resolveApiKey(provider);
        const baseUrl = resolveBaseUrl(provider);
        if (!apiKey || !baseUrl) {
          throw new Error(`Pix LLM 未配置可用密钥或地址 (${provider}/${model})`);
        }
        const messages = [];
        if (request?.system) messages.push({ role: 'system', content: flattenContent(request.system) });
        for (const msg of request?.messages || []) {
          messages.push({ role: msg.role || 'user', content: flattenContent(msg.content) });
        }
        const resp = await fetch(`${baseUrl}/chat/completions`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${apiKey}` },
          body: JSON.stringify({ model, messages, stream: false, max_tokens: request?.maxTokens || 512 }),
          signal: request?.signal,
        });
        if (!resp.ok) {
          const txt = await resp.text().catch(() => '');
          throw new Error(`LLM HTTP ${resp.status}: ${txt.slice(0, 200)}`);
        }
        const data = await resp.json();
        const text = data?.choices?.[0]?.message?.content || '';
        if (text) yield { type: 'text', text };
      },
    };
  }

  return {
    agentDefaultModel: { currentSelection },
    credentials: {
      // Pix has no exportable DSH credentials. Only the host's internal transport
      // can resolve a provider key; a reference is never an environment lookup.
      async resolve() { return undefined; },
    },
    llm: { listProviders, listModels, resolveModelInfo, stream },
  };
}
