import { AsyncLocalStorage } from 'node:async_hooks';
import { setTimeout as delay } from 'node:timers/promises';

const names = (list) => [...new Set((Array.isArray(list) ? list : [list]).filter(n => typeof n === 'string' && n))];
const required = deps => names(deps?.required ?? deps);
const noop = () => {};

// A job is a declaration (apply/inject/effect). Each activation has its own lifetime.
// A lost dependency of an inject callback must not tear down the rest of the plugin.
export class Cordis {
  constructor(hostApi, warn) {
    this.hostApi = hostApi;
    this.warn = warn;
    this.current = new AsyncLocalStorage();
    this.services = new Map();
    this.active = new Set(); // activation order: providers and parents before dependents
    this.records = [];
    this.queue = Promise.resolve();
  }

  enqueue(fn) {
    const result = this.queue.then(fn);
    this.queue = result.catch(this.warn);
    return result;
  }

  // Dynamic provide/revoke, async completion and explicit reload share one writer.
  changed() {
    if (this.dirty) return;
    this.dirty = true;
    this.enqueue(() => this.dirty && this.flush());
  }

  async replace(records) {
    return this.enqueue(async () => {
      const keep = new Set(records);
      for (const rec of this.records) if (!keep.has(rec)) rec.retired = true;
      this.records = records;
      for (const rec of records) {
        if (!rec.apply || rec.jobs) continue;
        rec.root = { rec, label: 'apply', deps: required(rec.inject), fn: rec.apply };
        rec.jobs = new Set([rec.root]);
        // Use this same host API to test built-in services before creating a run.
        try { rec.api = this.hostApi(rec, noop); }
        catch (err) { rec.api = {}; rec.root.error = String(err.message || err); }
      }
      // One short budget for the whole plan, not per plugin. Never wait for a
      // missing service. Late completions request another pass themselves.
      const deadline = Date.now() + 250;
      await this.flush();
      while (Date.now() < deadline && [...this.active].some(run => run.pending)) {
        await delay(10);
        await this.flush();
      }
    });
  }

  // Effective configuration of a live activation, or null before it has started.
  configOf(rec) {
    if (!rec.root?.run || rec.retired || !rec.root.run.config) return null;
    return rec.root.run.config();
  }

  lookup(rec, name) {
    const token = this.services.get(name);
    if (token) return token;
    const [key, ...parts] = name.split('.');
    const base = this.services.get(key) || (Object.hasOwn(rec.api, key) ? { value: rec.api[key] } : null);
    if (this.ready(base) && parts.reduce((obj, part) => obj?.[part], base.value) != null) return base;
  }

  ready(token) {
    if (!token) return false;
    for (let owner = token.owner; owner; owner = owner.job.parent) {
      if (!owner.live || owner.pending || owner.job.error) return false;
    }
    return true;
  }

  async flush() {
    const stopped = new Set();
    do {
      this.dirty = false;
      const stale = new Set();
      for (const run of this.active) {
        const { job, bindings } = run;
        if (job.rec.retired || job.error || !job.rec.jobs.has(job) || stale.has(job.parent)
          || bindings.some(t => stale.has(t.owner) || this.services.get(t.name) !== t)) stale.add(run);
      }
      for (const run of [...stale].reverse()) {
        run.live = false;
        this.active.delete(run);
        const { job } = run;
        // A callback that synchronously replaces its own dependency on every
        // activation must not spin the service reconciliation loop forever.
        if (stopped.has(job)) job.error ||= 'Unstable service dependency cycle';
        stopped.add(job);
        job.run = null;
        for (const child of job.rec.jobs) if (child.parent === run) job.rec.jobs.delete(child);
        for (const fn of run.disposers.reverse()) {
          try { await fn(); } catch (err) { this.warn(`dispose ${job.rec.meta.id}:`, err); }
        }
      }
      for (const rec of this.records) {
        for (const job of rec.jobs || []) this.start(job);
      }
    } while (this.dirty);
  }

  start(job) {
    if (job.run || job.error || job.rec.retired || job.parent?.live === false) return;
    const { rec } = job;
    const deps = job.deps.map(name => this.lookup(rec, name));
    if (!deps.every(t => this.ready(t))) return;
    const run = job.run = { job, live: true, pending: true, disposers: [], bindings: deps.filter(t => t.owner) };
    this.active.add(run);
    const done = (result) => {
      run.pending = false;
      this.changed();
      if (typeof result !== 'function') return result;
      // `return ctx.effect(...)` may also register this cleanup on its parent.
      let called = false;
      const dispose = () => {
        if (called) return;
        called = true;
        return result();
      };
      if (run.live) run.disposers.push(dispose);
      else Promise.resolve().then(dispose).catch(this.warn);
      return dispose;
    };
    try {
      const ctx = this.context(run);
      const result = this.current.run(run, () => job.fn(ctx, job === rec.root && run.config ? run.config() : rec.meta.config || {}));
      if (typeof result?.then === 'function') return Promise.resolve(result).then(done, err => this.fail(run, err));
      return done(result);
    } catch (err) { this.fail(run, err); }
  }

  fail(run, err) {
    if (!run.live) return;
    const { job } = run;
    job.error = `${job.label}: ${err?.message || String(err)}`;
    this.warn(`${job.rec.meta.id}: ${job.error}`);
    this.changed();
  }

  context(run) {
    const { rec } = run.job;
    // Also scope calls through a captured outer ctx to the current inject/effect.
    const owner = () => {
      const active = this.current.getStore();
      return active?.job.rec === rec ? active : run;
    };
    const own = (dispose) => {
      const scope = owner();
      if (typeof dispose !== 'function') return;
      if (scope.live) scope.disposers.push(dispose);
      else Promise.resolve().then(dispose).catch(this.warn);
      return dispose;
    };
    const bind = (fn, deps, label) => {
      const parent = owner();
      if (!parent.live) return noop;
      const job = { rec, parent, fn, deps: required(deps), label };
      rec.jobs.add(job);
      const result = this.start(job);
      if (!deps) return result;
      return () => { if (rec.jobs.delete(job)) this.changed(); };
    };
    const api = {
      ...this.hostApi(rec, own, run, () => {
        const scope = owner();
        if (!scope.live || rec.retired) throw Error('Plugin activation expired');
        return scope;
      }),
      effect: (fn, label) => bind(() => fn(), null, label || 'effect'),
      inject: (deps, fn) => bind(fn, deps || [], 'inject'),
      onDispose: fn => { own(fn); },
      get: name => ctx[name] ?? name.split('.').reduce((obj, part) => obj?.[part], ctx),
      provide: (name, value) => {
        const scope = owner();
        if (!scope.live) return noop;
        if (typeof name !== 'string' || !name || value == null) {
          this.fail(scope, `Invalid service: ${name}`);
          return noop;
        }
        const prev = this.lookup(rec, name);
        if (prev || name in api || /^(settings|storage|sessionQuery|agents|tools)(\.|$)/.test(name)) {
          this.fail(scope, `Duplicate service provider: ${name} (already provided by ${prev?.owner?.job.rec.meta.id || 'host'})`);
          return noop;
        }
        const token = { name, value, owner: scope };
        this.services.set(name, token);
        this.changed();
        return own(() => {
          if (this.services.get(name) === token) {
            this.services.delete(name);
            this.changed();
          }
        });
      },
    };
    const ctx = new Proxy(api, {
      get: (target, name) => {
        if (Reflect.has(target, name)) return target[name];
        const token = this.services.get(name);
        if (token && (token.owner.job.rec === rec || this.ready(token))) return token.value;
      },
    });
    return ctx;
  }

  describe(rec) {
    const jobs = [...(rec.jobs || [])];
    const requires = names(jobs.flatMap(job => job.deps));
    const provides = [...this.services.values()].filter(t => t.owner.job.rec === rec && this.ready(t)).map(t => t.name);
    const missing = requires.filter(name => !this.ready(this.lookup(rec, name)));
    const failures = [...rec.failures];
    for (const job of jobs) {
      if (job.error) failures.push(job.error);
      else if (job.run?.pending) failures.push(`Async host ${job.label} pending`);
    }
    for (const name of missing) failures.push(`Missing host service: ${name}`);
    if (missing.length && this.cyclic(rec)) failures.push('Dependency cycle: ' + missing.join(', '));
    const status = rec.status || (rec.root.error ? 'error' : !rec.root.run ? 'blocked' : failures.length ? 'partial' : 'running');
    const { id, entry_id, npm_name = '', version = '' } = rec.meta;
    return { id, entry_id, npm_name, version, status, failures, requires, provides,
      missing_capabilities: [...rec.missing, ...missing.map(name => `service:${name}`)] };
  }

  // Declarations/names are only hints for cycle diagnostics, never actual services.
  cyclic(rec, path = new Set(), visited = new Set()) {
    if (path.has(rec)) return true;
    if (visited.has(rec)) return false;
    visited.add(rec);
    path.add(rec);
    for (const job of rec.jobs) {
      for (const name of job.deps) {
        if (this.ready(this.lookup(rec, name))) continue;
        for (const other of this.records) {
          if (other.jobs && other.aliases.includes(name) && this.cyclic(other, path, visited)) return true;
        }
      }
    }
    path.delete(rec);
    return false;
  }
}
