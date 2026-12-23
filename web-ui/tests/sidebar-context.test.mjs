import test from 'node:test'
import assert from 'node:assert/strict'
import { build } from 'esbuild'
import { fileURLToPath } from 'node:url'

const { outputFiles } = await build({
  stdin: {
    contents: `
      import React from 'react';
      import { renderToStaticMarkup } from 'react-dom/server';
      export { formatRelativeTime, formatFullTimestamp, formatContextTokens, resolveContextWindow, groupSessionsByTime } from './sidebarTime';
      export { resolveStatusMeta, StatusStrip } from './StatusStrip';
      export { Sidebar } from './Sidebar';
      export const renderStatic = (Comp, props) => renderToStaticMarkup(React.createElement(Comp, props));
    `,
    resolveDir: fileURLToPath(new URL('../src/components/', import.meta.url)),
  },
  bundle: true,
  write: false,
  format: 'cjs',
  platform: 'node',
  define: { 'import.meta.url': JSON.stringify('file:///C:/pix-test/Sidebar.tsx') },
})
const mod = { exports: {} }
new Function('module', 'exports', 'require', outputFiles[0].text)(mod, mod.exports, (await import('node:module')).createRequire(import.meta.url))
const {
  formatRelativeTime,
  formatFullTimestamp,
  formatContextTokens,
  resolveContextWindow,
  groupSessionsByTime,
  resolveStatusMeta,
  StatusStrip,
  Sidebar,
  renderStatic,
} = mod.exports

test('formatRelativeTime mirrors original Pix compact timestamps', () => {
  const now = new Date(2026, 10, 23, 15, 30, 0).getTime()
  assert.equal(formatRelativeTime(0, 'zh', now), '')
  assert.equal(formatRelativeTime((now - 20_000) / 1000, 'zh', now), '刚刚')
  assert.equal(formatRelativeTime((now - 20_000) / 1000, 'en', now), 'now')
  assert.equal(formatRelativeTime((now - 5 * 60_000) / 1000, 'zh', now), '5m')
  assert.equal(formatRelativeTime((now - 3 * 3600_000) / 1000, 'zh', now), '3h')
  assert.equal(formatRelativeTime((now - 2 * 86400_000) / 1000, 'zh', now), '2d')
  const sameYear = new Date(2026, 9, 14, 9, 5, 0).getTime()
  assert.equal(formatRelativeTime(sameYear / 1000, 'zh', now), '10-14')
  assert.equal(formatRelativeTime(sameYear / 1000, 'en', now), 'Oct 14')
  const prevYear = new Date(2025, 4, 3, 8, 0, 0).getTime()
  assert.equal(formatRelativeTime(prevYear / 1000, 'zh', now), '2025-05')
  assert.equal(formatFullTimestamp(sameYear), '2026-10-14 09:05')
})

test('formatContextTokens and resolveContextWindow mirror Pix heuristics', () => {
  assert.equal(formatContextTokens(0), '0')
  assert.equal(formatContextTokens(850), '850')
  assert.equal(formatContextTokens(435120), '435k')
  assert.equal(formatContextTokens(944000), '944k')
  assert.equal(resolveContextWindow(500000, 200000, 'gpt-5'), 500000)
  assert.equal(resolveContextWindow(0, 128000, 'gpt-5'), 128000)
  assert.equal(resolveContextWindow(0, 0, 'gemini-2.5-pro'), 1_000_000)
  assert.equal(resolveContextWindow(0, 0, 'gpt-5.2'), 272_000)
  assert.equal(resolveContextWindow(0, 0, 'claude-sonnet'), 200_000)
})

test('groupSessionsByTime groups sessions into Pinned, Ongoing, Today, Yesterday, ISO dates, and Earlier', () => {
  const now = new Date(2026, 10, 24, 15, 0, 0).getTime()
  const sec = (y, m, d, hh = 10) => Math.floor(new Date(y, m - 1, d, hh, 0, 0).getTime() / 1000)
  const projects = [
    {
      path: '__projectless__',
      name: '通用对话',
      kind: 'projectless',
      sessions: [
        { file: 'c:\\s\\old.jsonl', title: 'Old general task', updated_at: sec(2026, 11, 20) },
        { file: 'c:\\s\\pin2.jsonl', title: 'Pinned second', updated_at: sec(2026, 11, 18), pinned: true, pin_order: 1 },
        { file: 'c:\\s\\zero.jsonl', title: 'Missing timestamp', updated_at: 0 },
      ],
    },
    {
      path: 'C:\\repo\\alpha',
      name: 'AlphaRepo',
      kind: 'project',
      sessions: [
        { file: 'c:\\s\\run.jsonl', title: 'Running job', updated_at: sec(2026, 11, 21) },
        { file: 'c:\\s\\today.jsonl', title: 'Today fix', updated_at: sec(2026, 11, 24, 9) },
        { file: 'c:\\s\\yest.jsonl', title: 'Yesterday review', updated_at: sec(2026, 11, 23, 18) },
        { file: 'c:\\s\\pin1.jsonl', title: 'Pinned first', updated_at: sec(2026, 11, 15), pinned: true, pin_order: 0 },
      ],
    },
  ]

  const zhGroups = groupSessionsByTime(projects, ['c:\\s\\run.jsonl'], '', 'zh', now)
  assert.deepEqual(
    zhGroups.map(g => [g.key, g.title, g.items.map(it => it.session.title)]),
    [
      ['pinned', '置顶', ['Pinned first', 'Pinned second']],
      ['ongoing', '进行中', ['Running job']],
      ['2026-11-24', '今天', ['Today fix']],
      ['2026-11-23', '昨天', ['Yesterday review']],
      ['2026-11-20', '2026-11-20', ['Old general task']],
      ['earlier', '更早', ['Missing timestamp']],
    ],
  )

  const enGroups = groupSessionsByTime(projects, ['c:\\s\\run.jsonl'], 'alpharepo', 'en', now)
  assert.deepEqual(
    enGroups.map(g => [g.title, g.items.map(it => it.session.title)]),
    [
      ['Pinned', ['Pinned first']],
      ['Ongoing', ['Running job']],
      ['Today', ['Today fix']],
      ['Yesterday', ['Yesterday review']],
    ],
  )
})

test('resolveStatusMeta maps native Pix status bar labels and tones without spinners or tool details', () => {
  const tr = (zh, en) => en ?? zh
  assert.deepEqual(resolveStatusMeta('disconnected'), { tone: 'idle', label: '● 未连接' })
  assert.deepEqual(resolveStatusMeta('connecting'), { tone: 'connecting', label: '● 连接中…' })
  assert.deepEqual(resolveStatusMeta('idle'), { tone: 'ok', label: '● 空闲' })
  assert.deepEqual(resolveStatusMeta('running'), { tone: 'streaming', label: '● 运行中' })
  assert.deepEqual(resolveStatusMeta('stopping'), { tone: 'streaming', label: '● 正在停止…' })
  assert.deepEqual(resolveStatusMeta('compacting'), { tone: 'streaming', label: '● 上下文压缩中…' })
  assert.deepEqual(resolveStatusMeta('failed'), { tone: 'error', label: '● 连接失败' })
  assert.deepEqual(resolveStatusMeta('offline'), { tone: 'error', label: '● 连接断开' })
  assert.deepEqual(resolveStatusMeta('idle', tr), { tone: 'ok', label: '● Idle' })
  assert.deepEqual(resolveStatusMeta('running', tr), { tone: 'streaming', label: '● Running' })

  const idleHtml = renderStatic(StatusStrip, { connected: true, busy: false, status: 'idle', version: '0.9.0' })
  assert.match(idleHtml, /● 空闲/)
  assert.equal(idleHtml.includes('run-ring'), false)

  const runHtml = renderStatic(StatusStrip, { connected: true, busy: true, status: 'running', version: '0.9.0' })
  assert.match(runHtml, /● 运行中/)
  assert.equal(runHtml.includes('run-ring'), false)

  const nowSec = Math.floor(Date.now() / 1000)
  const sideHtml = renderStatic(Sidebar, {
    version: '0.9.0',
    projects: [{
      path: 'C:\\repo\\demo',
      name: 'demo',
      kind: 'project',
      sessions: [
        { file: 'C:\\s\\a.jsonl', title: 'Today Chat', updated_at: nowSec },
        { file: 'C:\\s\\b.jsonl', title: 'Old Chat', updated_at: nowSec - 3 * 86400 },
      ],
    }],
    runningFiles: [],
    activeProject: 'C:\\repo\\demo',
    activeSessionFile: 'C:\\s\\a.jsonl',
    page: 'chat',
    theme: 'dark',
    codemode: 'off',
    taskListView: 'time',
    pluginCount: 0,
    onSelectSession: () => {},
    onNewChat: () => {},
    onAddProject: async () => {},
    onOpenMarket: () => {},
    onScheduled: () => {},
    onSkills: () => {},
    onOpenMemory: () => {},
    onOpenCredentials: () => {},
    onToggleTheme: () => {},
    onCycleCodemode: () => {},
  })
  assert.match(sideHtml, /今天/)
  assert.match(sideHtml, /Today Chat/)
  assert.match(sideHtml, /Old Chat/)
})
