import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { createTranslator, languageFromCookie, normalizeLanguage, translateError, zhCN } from '../public/i18n.mjs';

const placeholders = value => [...new Set([...value.matchAll(/\{(\w+)\}/g)].map(match => match[1]))].sort();

test('English and Simplified Chinese share complete translation placeholders', () => {
  const en = createTranslator('en');
  const zh = createTranslator('zh-CN');
  for (const [source, translated] of Object.entries(zhCN)) {
    assert.ok(translated.trim(), source);
    assert.deepEqual(placeholders(translated), placeholders(source), source);
    assert.equal(en(source), source);
    assert.equal(zh(source), translated);
  }
  assert.equal(zh('{count} branches', { count: 3 }), '3 个分支');
  assert.equal(en('{count} branches', { count: 3 }), '3 branches');
  assert.equal(zh('{name} is connected', { name: 'Overview <repo>' }), '已连接 Overview <repo>');
  assert.equal(zh('untranslated diagnostic'), 'untranslated diagnostic');
  assert.equal(zh('constructor'), 'constructor');
  assert.equal(zh('__proto__'), '__proto__');
});

test('every static dashboard label and direct translation call has a Chinese entry', async () => {
  const html = await readFile(new URL('../public/index.html', import.meta.url), 'utf8');
  const app = await readFile(new URL('../public/app.mjs', import.meta.url), 'utf8');
  const keys = [
    ...[...`${html}\n${app}`.matchAll(/data-i18n(?:-(?:title|aria-label|placeholder|content))?="([^"]+)"/g)].map(match => match[1]),
    ...[...app.matchAll(/\b(?:t|toast)\('([^']+)'/g)].map(match => match[1]),
  ];
  assert.ok(keys.length > 100);
  for (const key of keys) assert.ok(Object.hasOwn(zhCN, key), `Missing translation: ${key}`);
  for (const key of ['Overview', 'Commit graph', 'Worktrees', 'Branches', 'Changes', 'GitLens core', 'All', 'Staged', 'Untracked']) {
    assert.ok(Object.hasOwn(zhCN, key), key);
  }
});

test('saved language cookies take only the two supported values', () => {
  assert.equal(normalizeLanguage('zh-Hans'), 'zh-CN');
  assert.equal(normalizeLanguage('zh-cn'), 'zh-CN');
  assert.equal(normalizeLanguage('en-US'), 'en');
  assert.equal(normalizeLanguage('fr'), 'en');
  assert.equal(languageFromCookie('other=1; pixlens.language=zh-CN; token=2'), 'zh-CN');
  assert.equal(languageFromCookie('pixlens.language=en'), 'en');
  assert.equal(languageFromCookie('pixlens.language=fr'), null);
  assert.equal(languageFromCookie('not-pixlens.language=zh-CN'), null);
  assert.equal(languageFromCookie(), null);
});

test('owned error messages translate while Git diagnostics, paths, and version data are retained', () => {
  const en = createTranslator('en');
  const zh = createTranslator('zh-CN');
  assert.equal(translateError('Not a Git worktree: fatal: C:/source is not a repository', zh),
    '不是 Git 工作树: fatal: C:/source is not a repository');
  assert.equal(translateError('Repository not found', zh), '未找到仓库');
  assert.equal(translateError('Request failed (400)', zh), '请求失败（400）');
  assert.equal(translateError('GitLens runtime exited unexpectedly (3)', zh), 'GitLens 运行时意外退出（3）');
  assert.equal(translateError('GitLens update unavailable; using installed 99.1: offline', zh),
    '无法更新 GitLens，正在使用已安装版本 99.1：offline');
  assert.equal(translateError('GitLens runtime exited 1: debug output', zh), 'GitLens 运行时已退出（1）：debug output');
  assert.equal(translateError('GitLens installation failed: offline. Install VS Code or set PIX_GITLENS_CODE_DIR.', zh),
    'GitLens 安装失败: offline. 请安装 VS Code 或设置 PIX_GITLENS_CODE_DIR。');
  const diagnostic = 'fatal: ambiguous argument main';
  assert.equal(translateError(diagnostic, zh), diagnostic);
  assert.equal(translateError('Not a Git worktree: details', en), 'Not a Git worktree: details');
});
