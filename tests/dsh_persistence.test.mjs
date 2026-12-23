import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { pathToFileURL } from 'node:url';
import { persistence } from '../src/dsh_sidecar/persistence.mjs';
import { ensureDshShims } from '../src/dsh_sidecar/shims.mjs';

function fixture(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'pix-prefs-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const root = path.join(dir, 'state');
  const rec = {
    parent: { id: 'parent', npm_name: '@scope/parent', version: '1' },
    meta: { id: 'generated-id', entry_id: 'child', npm_name: '@scope/plugin' },
    aliases: [undefined, 'plugin-name', 'child'],
  };
  const open = (next = rec, guard = () => {}) => persistence(root, next, guard);
  return { dir, root, rec, open };
}

const set = (key, value) => ({ op: 'set', path: [key], value });

test('generated shim supports live Agentero-style config and atomic alias mutations', async t => {
  const { dir, root, rec, open } = fixture(t);
  ensureDshShims(dir);
  const { default: z } = await import(pathToFileURL(path.join(dir, 'node_modules/@deepseek-ai/schemastery/index.mjs')));
  rec.schema = z.object({
    vault: z.string().default('').volatile(),
    agenteroBin: z.string().volatile().default('agentero'),
    recentVaults: z.array(z.string()).default([]).volatile(),
    enabled: z.boolean().default(false),
  });
  rec.meta.config = { vault: 'preset' };
  const { settings, config } = open();
  assert.equal(config.enabled, false);
  assert.equal(config.vault.get(), 'preset');
  assert.equal(config.agenteroBin.get(), 'agentero');
  config.recentVaults.get().push('discard');
  assert.deepEqual(config.recentVaults.get(), []);
  assert.equal(fs.existsSync(root), false);
  await settings.mutate('plugin-name', [set('vault', 'next'), set('recentVaults', ['next'])]);
  assert.equal(config.vault.get(), 'next');
  assert.deepEqual(config.recentVaults.get(), ['next']);
  open().settings.mutate('child', [set('agenteroBin', 'custom')]);
  assert.equal(config.agenteroBin.get(), 'custom');
  settings.delete('vault');
  assert.equal(config.vault.get(), 'preset');
  assert.deepEqual(open().config.recentVaults.get(), ['next']);
  assert.deepEqual(rec.meta.config, { vault: 'preset' });
  for (const name of ['other', undefined, 'parent', 'toString']) {
    assert.throws(() => settings.mutate(name, [set('vault', 'bad')]), /alias/);
  }
  assert.equal(settings.get('vault'), 'preset');
});

test('direct dict/list metadata and nested defaults combine with config and persisted overrides', t => {
  const { rec, open } = fixture(t);
  rec.schema = { type: 'intersect', list: [
    { type: 'object', dict: { group: { type: 'object', dict: {
      limit: { meta: { default: 0, volatile: true } }, label: { meta: { default: 'base' } },
    } } } },
    { type: 'object', meta: { dict: { extra: { meta: { default: 'other' } } } } },
  ] };
  rec.meta.config = { group: { label: 'bundle' } };
  const { config, settings } = open();
  assert.equal(config.group.limit.get(), 0);
  settings.mutate('child', [{ op: 'set', path: ['group', 'limit'], value: 5 }]);
  assert.equal(config.group.limit.get(), 5);
  assert.equal(config.extra, 'other');
  assert.deepEqual(open().settings.get('group'), { label: 'bundle', limit: 5 });
});

test('hash isolates parents, entries, npm names and stores but persists across upgrades', t => {
  const { rec, root, open } = fixture(t);
  rec.meta.entry_id = '../../unsafe';
  const { settings, storage } = open();
  const value = { n: [1] };
  storage.set('item', value);
  value.n.push(2);
  settings.set('item', 'other');
  rec.parent.version = '2';
  rec.meta.version = '3';
  rec.meta.id = 'regenerated';
  assert.deepEqual(open().storage.get('item'), { n: [1] });
  assert.equal(open().settings.get('item'), 'other');
  for (const [section, field] of [['parent', 'id'], ['parent', 'npm_name'], ['meta', 'entry_id'], ['meta', 'npm_name']]) {
    const other = open({ ...rec, [section]: { ...rec[section], [field]: 'different' } });
    assert.equal(other.storage.has('item'), false);
    assert.equal(other.settings.get('item'), undefined);
  }
  for (const file of fs.readdirSync(root)) assert.match(file, /^[a-f0-9]{64}\.(storage|settings)\.json$/);
  open().storage.set('new', true);
  assert.deepEqual(storage.keys(), ['item', 'new']);
  assert.equal(storage.delete('item'), true);
  assert.equal(storage.delete('item'), false);
  assert.deepEqual(storage.entries(), [['new', true]]);
  storage.clear();
  assert.deepEqual(open().storage.keys(), []);
});

test('invalid paths, objects, batches and oversized documents leave previous data untouched', t => {
  const { root, open } = fixture(t);
  const { settings, storage } = open();
  settings.set('ok', 1);
  for (const key of ['__proto__', 'constructor', 'prototype', '../outside', '..\\outside', '', null]) {
    assert.throws(() => storage.set(key, true));
    assert.throws(() => settings.mutate('child', [set('ok', 2), { op: 'set', path: [key, 'bad'], value: true }]));
  }
  for (const bad of [JSON.parse('{"__proto__":{}}'), undefined, NaN, 1n, new Date(), '😀'.repeat(300000)]) {
    assert.throws(() => settings.set('ok', bad));
  }
  for (const bad of [{ op: 'unset', path: ['ok'] }, { op: 'set', path: [] }, { op: 'set', path: 'ok' }]) {
    assert.throws(() => settings.mutate('child', [set('ok', 2), bad]));
  }
  assert.equal(Object.prototype.bad, undefined);
  assert.equal(open().settings.get('ok'), 1);
  assert.equal(fs.readdirSync(root).length, 1);
  const file = path.join(root, fs.readdirSync(root)[0]);
  fs.writeFileSync(file, '{broken');
  assert.throws(() => settings.set('ok', 3));
  assert.equal(fs.readFileSync(file, 'utf8'), '{broken');
  fs.writeFileSync(file, ' '.repeat(1024 * 1024 + 1));
  assert.throws(() => settings.get('ok'), /oversized/);
});

test('failed atomic replace preserves the previous document and removes the temporary file', t => {
  const { root, open } = fixture(t);
  const { storage } = open();
  storage.set('key', 'before');
  const files = fs.readdirSync(root);
  t.mock.method(fs, 'renameSync', () => { throw Error('rename failed'); });
  assert.throws(() => storage.set('key', 'after'), /rename failed/);
  assert.deepEqual(fs.readdirSync(root), files);
  assert.equal(open().storage.get('key'), 'before');
});

test('reject linked document and redirected state directory', t => {
  const { dir, root, open } = fixture(t);
  const { storage } = open();
  storage.set('key', true);
  const file = path.join(root, fs.readdirSync(root)[0]);
  fs.linkSync(file, path.join(dir, 'link'));
  assert.throws(() => storage.get('key'), /Unsafe/);
  fs.renameSync(root, path.join(dir, 'other'));
  fs.symlinkSync(path.join(dir, 'other'), root, 'junction');
  assert.throws(() => storage.set('new', 2), /Unsafe/);
});

test('retired generation cannot access storage, settings, config or retained live refs', t => {
  const { rec, open, root } = fixture(t);
  rec.schema = { dict: { live: { meta: { volatile: true } } } };
  let active = true;
  const api = open(rec, () => { if (!active) throw Error('retired'); });
  const { config, storage, settings } = api;
  active = false;
  for (const store of [storage, settings]) {
    for (const operation of Object.values(store)) assert.throws(() => operation('child', []), /retired/);
  }
  assert.throws(() => api.config, /retired/);
  assert.throws(() => config.live.get(), /retired/);
  assert.equal(fs.existsSync(root), false);
});
