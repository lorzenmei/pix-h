import { createHash, randomUUID } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';

const MAX_BYTES = 1024 * 1024;
const MAX_DEPTH = 32;
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);

function checkKey(key) {
  if (typeof key !== 'string' || !key || key.length > 1024 || key.includes('\0')
      || /(^|[\\/])\.\.([\\/]|$)/.test(key) || ['__proto__', 'constructor', 'prototype'].includes(key)) {
    throw Error('Invalid DSH persistence key');
  }
  return key;
}

// Bound expansion of shared/cyclic input before JSON.stringify. Never run toJSON
// on plugin objects or retain a reference to a plugin-owned value.
function copy(value) {
  let budget = MAX_BYTES;
  function visit(item, depth) {
    budget -= typeof item === 'string' ? item.length + 2 : 1;
    if (depth > MAX_DEPTH || budget < 0) throw Error('DSH JSON too large or deep');
    if (item === null || typeof item === 'boolean' || typeof item === 'string' || Number.isFinite(item)) return item;
    if (Array.isArray(item)) {
      if (item.length > budget) throw Error('DSH JSON too large');
      const out = [];
      for (let i = 0; i < item.length; i++) out.push(visit(item[i], depth + 1));
      return out;
    }
    if (!object(item) || ![null, Object.prototype].includes(Object.getPrototypeOf(item))) {
      throw Error('Expected DSH JSON value');
    }
    const out = {};
    for (const key of Object.keys(item)) {
      budget -= checkKey(key).length + 3;
      out[key] = visit(item[key], depth + 1);
    }
    return out;
  }
  return visit(value, 0);
}

function document(root, filename, assertLive) {
  const file = path.join(root, filename);
  function checkDirectory() {
    const stat = fs.lstatSync(root, { throwIfNoEntry: false });
    if (stat && !stat.isDirectory()) throw Error('Unsafe DSH persistence directory');
    return !!stat;
  }
  function read() {
    assertLive();
    if (!checkDirectory()) return {};
    const stat = fs.lstatSync(file, { throwIfNoEntry: false });
    if (!stat) return {};
    if (!stat.isFile() || stat.nlink !== 1 || stat.size > MAX_BYTES) throw Error('Unsafe or oversized DSH document');
    const data = JSON.parse(fs.readFileSync(file, 'utf8'));
    if (!object(data)) throw Error('Invalid DSH document');
    return copy(data);
  }
  function save(data) {
    const json = JSON.stringify(copy(data));
    if (Buffer.byteLength(json) > MAX_BYTES) throw Error('DSH document too large');
    assertLive();
    if (!checkDirectory()) fs.mkdirSync(root, { recursive: true, mode: 0o700 });
    const tmp = path.join(root, `${randomUUID()}.tmp`);
    const fd = fs.openSync(tmp, 'wx', 0o600);
    try {
      try { fs.writeFileSync(fd, json); } finally { fs.closeSync(fd); }
      fs.renameSync(tmp, file);
    } catch (error) {
      fs.rmSync(tmp, { force: true });
      throw error;
    }
  }
  return { read, save };
}

// Settings are overlays: deleting an override reveals the original bundle
// config or schema default. Arrays are values, not merged by index.
function merge(base, overrides) {
  for (const [key, value] of Object.entries(overrides)) {
    base[key] = Object.hasOwn(base, key) && object(base[key]) && object(value)
      ? merge(base[key], value) : value;
  }
  return base;
}

function schemaDefaults(schema, refs, keys = []) {
  if (keys.length > MAX_DEPTH) throw Error('DSH schema too deep');
  const meta = schema?.meta || {};
  if (keys.length && meta.volatile) refs.push(keys);
  const fallback = meta.default === undefined ? undefined : copy(meta.default);
  const fields = schema?.dict ?? meta.dict;
  if (!fields && schema?.type !== 'intersect') return fallback;
  const out = {};
  if (schema?.type === 'intersect') {
    for (const part of schema.list ?? meta.list ?? []) {
      const defaults = schemaDefaults(part, refs, keys);
      if (object(defaults)) merge(out, defaults);
    }
  } else {
    for (const [key, child] of Object.entries(fields)) {
      const value = schemaDefaults(child, refs, [...keys, checkKey(key)]);
      if (value !== undefined) out[key] = value;
    }
  }
  return object(fallback) ? merge(out, fallback) : out;
}

function store(doc, values = data => data) {
  return {
    get(key, fallback) {
      const data = values(doc.read());
      return Object.hasOwn(data, checkKey(key)) ? data[key] : fallback;
    },
    has(key) { return Object.hasOwn(values(doc.read()), checkKey(key)); },
    keys() { return Object.keys(values(doc.read())); },
    entries() { return Object.entries(values(doc.read())); },
    set(key, value) {
      const data = doc.read();
      data[checkKey(key)] = value;
      doc.save(data);
    },
    delete(key) {
      const data = doc.read();
      if (!Object.hasOwn(data, checkKey(key))) return false;
      delete data[key];
      doc.save(data);
      return true;
    },
    clear() {
      doc.read(); // Also reject unsafe or corrupt documents before replacing them.
      doc.save({});
    },
  };
}

function change(data, { op, path: keys, value }) {
  if (!Array.isArray(keys) || !keys.length || keys.length > MAX_DEPTH
      || (op !== 'delete' && (op !== 'set' || value === undefined))) {
    throw Error('Invalid DSH settings mutation');
  }
  const parts = Array.from(keys, checkKey);
  const last = parts.pop();
  for (const key of parts) {
    if (!Object.hasOwn(data, key)) {
      if (op === 'delete') return;
      data[key] = {};
    }
    if (!object(data[key])) throw Error('Invalid DSH settings path');
    data = data[key];
  }
  if (op === 'delete') delete data[last];
  else data[last] = value;
}

export function persistence(root, rec, assertLive) {
  const { parent, meta } = rec;
  const identity = [parent.npm_name || parent.id, parent.id, meta.entry_id || meta.id, meta.npm_name || meta.id];
  const namespace = createHash('sha256').update(JSON.stringify(identity)).digest('hex');
  // No alias or user key ever becomes a path. A fresh synchronous read before
  // each edit also covers overlapping generations of a reloaded component.
  const prefs = document(root, `${namespace}.settings.json`, assertLive);
  const storage = store(document(root, `${namespace}.storage.json`, assertLive));
  const aliases = new Set(rec.aliases);
  const refs = [];
  const defaults = schemaDefaults(rec.schema, refs);
  // A volatile parent wraps the entire raw value, including its children.
  refs.sort((a, b) => b.length - a.length);
  const base = merge(object(defaults) ? defaults : {}, copy(meta.config ?? {}));
  const effective = data => merge(copy(base), data);
  const settings = store(prefs, effective);
  settings.mutate = (name, operations) => {
    const data = prefs.read();
    if (typeof name !== 'string' || !name || !aliases.has(name)) throw Error('Unknown DSH settings alias');
    if (!Array.isArray(operations) || operations.length > 256) throw Error('Invalid DSH settings mutations');
    for (const operation of copy(operations)) change(data, operation);
    prefs.save(data);
  };
  return {
    settings, storage,
    get config() {
      const config = effective(prefs.read());
      for (const keys of refs) {
        let target = config;
        for (const key of keys.slice(0, -1)) {
          target = object(target) && Object.hasOwn(target, key) ? target[key] : undefined;
        }
        if (!object(target)) continue;
        target[keys.at(-1)] = {
          get() {
            let current = effective(prefs.read());
            for (const key of keys) {
              if (!object(current) || !Object.hasOwn(current, key)) return undefined;
              current = current[key];
            }
            return current;
          },
        };
      }
      return config;
    },
  };
}
