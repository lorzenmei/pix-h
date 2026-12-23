import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

let revision = 0;

// Python resolves the patch; the Node host only consumes the resulting plan.
export function entries(plugins) {
  const groups = [];
  for (const parent of plugins) {
    if (!parent?.enabled || !parent.id || parent.adapter === 'pix-dsh-market-v1') continue;
    const bundle = Object.hasOwn(parent, 'bundle_entries');
    const items = !bundle ? [parent] : Array.isArray(parent.bundle_entries) ? parent.bundle_entries : [];
    const records = items.map(item => {
      const meta = item || {};
      const key = JSON.stringify([parent.id, parent.version, parent.installed_at, parent.enabled_at, parent.gateway, meta]);
      const rec = { parent, meta, key, failures: [], missing: [], routes: [], commands: [] };
      if (meta.error || !meta.id || (bundle && !meta.entry_id)) {
        rec.status = 'error';
        rec.failures.push(String(meta.error || 'Invalid bundle entry'));
      } else if (bundle && meta.enabled !== true) rec.status = 'blocked';
      return rec;
    });
    groups.push({ parent, bundle, records });
  }
  return groups;
}

// Resolve both the package and file under node_modules. Reject escapes through
// Windows drive paths, traversal and directory junctions, not just missing files.
export function entryFile(runtimeDir, { parent, meta }, rel) {
  const name = meta.npm_name;
  const pkg = meta === parent ? name : meta.package_path;
  if (typeof name !== 'string' || typeof pkg !== 'string' || typeof rel !== 'string') return null;
  const parts = pkg.split('/node_modules/');
  // A nested bundle may itself be hoisted, so only the final npm name is fixed.
  if (parts.at(-1) !== name || parts.some(p => !/^(?:@[\w-][\w.-]*\/)?[\w-][\w.-]*$/.test(p))) return null;
  if (!rel || /[\\:\0]/.test(rel) || rel.startsWith('/') || rel.split('/').includes('..')) return null;
  try {
    const modules = fs.realpathSync(path.join(runtimeDir, 'node_modules'));
    const root = path.resolve(modules, pkg);
    const file = fs.realpathSync(path.resolve(root, rel));
    if (fs.realpathSync(root) !== root || !file.startsWith(root + path.sep) || /\.ya?ml$/i.test(file)) return null;
    return fs.statSync(file).isFile() ? file : null;
  } catch { return null; }
}

export async function prepare(runtimeDir, rec) {
  if (rec.status) return;
  const { meta } = rec;
  try {
    if (meta.client_entry && !entryFile(runtimeDir, rec, meta.client_entry)) {
      throw Error(`client entry not found or unsafe: ${meta.client_entry}`);
    }
    if (!meta.host_entry) {
      if (meta.client_entry) rec.status = 'client-only';
      else {
        rec.status = 'unsupported';
        rec.failures.push('No DSH host or client entry');
        rec.missing.push('entry');
      }
      return;
    }
    const file = entryFile(runtimeDir, rec, meta.host_entry);
    if (!file) throw Error(`host entry not found or unsafe: ${meta.host_entry}`);
    // Top-level await in one module must not prevent the port announcement.
    let timer;
    const mod = await Promise.race([
      import(`${pathToFileURL(file).href}?r=${++revision}`),
      new Promise((_, reject) => { timer = setTimeout(() => reject(Error('Host import timed out')), 2000); }),
    ]).finally(() => clearTimeout(timer));
    // A bare function inherits Function.prototype.apply, not a plugin entry.
    rec.apply = mod.apply ?? (typeof mod.default === 'object' ? mod.default?.apply : null);
    if (typeof rec.apply !== 'function') {
      rec.apply = null;
      rec.status = 'unsupported';
      rec.failures.push('DSH host does not export apply');
      rec.missing.push('host:apply');
      return;
    }
    rec.schema = mod.Config ?? mod.default?.Config;
    rec.inject = mod.inject ?? mod.default?.inject;
    rec.aliases = [mod.provides, mod.provide, mod.default?.provides, mod.default?.provide, rec.inject?.provides,
      mod.name, mod.default?.name, meta.id, meta.entry_id, meta.npm_name].flat();
  } catch (err) {
    rec.status = 'error';
    rec.apply = null;
    rec.failures.push(err?.message || String(err));
  }
}

export function report({ parent, bundle, records }, cordis) {
  const { id, npm_name, version, installed_at, enabled_at } = parent;
  const diagnostics = records.map(rec => cordis.describe(rec));
  const routes = records.flatMap(rec => rec.routes.map(({ kind, path }) => ({ kind, path })));
  const base = { id, npm_name, version, installed_at, enabled_at, routes };
  if (!bundle) return { ...base, ...diagnostics[0] };

  const active = diagnostics.filter((d, i) => records[i].meta.enabled || d.failures.length);
  const failures = active.flatMap(d => d.failures.map(msg => `${d.entry_id || d.id}: ${msg}`));
  const merge = key => [...new Set(active.flatMap(d => d[key]))];
  const statuses = merge('status');
  let status;
  if (!active.length) {
    status = 'blocked';
    failures.push('No enabled bundle entries');
  } else if (statuses.includes('partial') || (failures.length && statuses.some(s => s === 'running' || s === 'client-only'))) {
    status = 'partial';
  } else {
    status = ['error', 'blocked', 'unsupported', 'running', 'client-only'].find(s => statuses.includes(s));
  }
  return { ...base, status, failures, missing_capabilities: merge('missing_capabilities'),
    requires: merge('requires'), provides: merge('provides'), bundle_entries: diagnostics };
}
