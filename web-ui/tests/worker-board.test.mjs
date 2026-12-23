import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const { outputFiles } = await build({
  stdin: { contents: `
    import { renderToStaticMarkup } from 'react-dom/server'
    import { WorkerCard, BatchCards, BatchReportDialog } from './WorkerBoardCards'
    import { WorkerBoard } from './WorkerBoard'
    export { summarizeWorkers, stageGroups, targetProject, summarizeGoal, shortFolderName, formatDuration, summarizeStage } from './workerBoardData'
    const actions = {busy: () => false, open: () => {}, act: () => {}, followup: async () => true}
    export const workerHTML = worker => renderToStaticMarkup(<WorkerCard worker={worker} actions={actions}/>)
    export const batchHTML = (batch, workers = [], defaultCollapsed = false) =>
      renderToStaticMarkup(<BatchCards batch={batch} workers={workers} actions={actions} defaultCollapsed={defaultCollapsed} openReport={() => {}} retryReport={() => {}} retrying={false}/>)
    export const reportDialogHTML = batch =>
      renderToStaticMarkup(<BatchReportDialog batch={batch} close={() => {}}/>)
    export const boardHTML = (projects, blueprintEnabled = false) => renderToStaticMarkup(
      <WorkerBoard projects={projects} active="project" back={() => {}} blueprintEnabled={blueprintEnabled}/>)
    `, loader: 'tsx', resolveDir: fileURLToPath(new URL('../src/components/', import.meta.url)) },
  bundle: true, packages: 'external', loader: { '.css': 'empty' }, jsx: 'automatic',
  platform: 'node', format: 'cjs', write: false,
})
const module = { exports: {} }
new Function('require', 'module', 'exports', outputFiles[0].text)(createRequire(import.meta.url), module, module.exports)
const { summarizeWorkers, stageGroups, targetProject, summarizeGoal, shortFolderName, formatDuration, summarizeStage, workerHTML, batchHTML, reportDialogHTML, boardHTML } = module.exports

const running = {workerId: 'w-1', name: 'docs-worker', task: '<img src=x onerror=alert(1)>', turns: 3,
  stage: 1, phase: 'executing_tool', status: 'running', taskKey: 'docs', dependsOn: [], lastActivity: 'read README.md',
  lastProgressAt: 100, changeCount: 1, clearable: false, interrupted: false}
const planned = {...running, workerId: 'w-2', stage: 2, phase: 'waiting_stage', status: 'queued', dependsOn: ['docs']}
const done = {...running, workerId: 'w-3', status: 'done', clearable: true}
const interrupted = {...running, workerId: 'w-4', status: 'aborted', clearable: true, interrupted: true}

test('summaries and stage groups distinguish future-stage jobs from the capacity queue', () => {
  const queued = {...running, workerId: 'w-5', phase: 'waiting_dependency', status: 'queued'}
  const attention = {...running, workerId: 'w-6', phase: 'awaiting_answer', status: 'awaiting_answer', attentionQuestion: 'Keep legacy API?'}
  const doneReview = {...done, needsReview: true}
  assert.deepEqual(summarizeWorkers([planned, queued, running, doneReview, interrupted, attention]),
    {queued: 1, planned: 1, done: 1, blocked: 0, stopped: 1, awaitingAnswer: 1, needsReview: 1, total: 6})
  assert.deepEqual(stageGroups([planned, queued, running]).map(([stage, group]) => [stage, group.map(worker => worker.workerId)]),
    [[1, ['w-5', 'w-1']], [2, ['w-2']]])
})

test('cards escape worker and batch text and offer only state-appropriate controls', () => {
  const live = workerHTML(running)
  assert.match(live, /&lt;img src=x onerror=alert\(1\)&gt;/)
  assert.doesNotMatch(live, /<img/)
  assert.match(live, /查岗/)
  assert.match(live, /终止/)
  assert.match(live, /3回合/)
  assert.doesNotMatch(live, /移除/)
  assert.match(workerHTML(planned), /待阶段.*<code>docs<\/code>/s)
  assert.match(workerHTML(interrupted), /中断.*移除/s)
  assert.doesNotMatch(workerHTML(done), /查岗|终止/)
  const batch = {batchId: 'b-1', userGoal: '<script>alert(1)</script>', cwd: 'C:\\repo\\local', status: 'save_failed',
    workerCount: 2, counts: {queued: 0, running: 0, done: 1, failed: 1, aborted: 0},
    verifiedCount: 1, requiredChecks: 2, createdAt: 100, finishedAt: 120}
  const report = batchHTML(batch)
  assert.match(report, /汇总失败.*local.*20s.*1\/2.*重试保存/s)
  assert.match(report, /role="img"/)
  assert.match(report, /&lt;script&gt;/)
  assert.doesNotMatch(report, /<script>/)
})

test('batches render compact stage pipelines, collapse idle stages and history, and summarize metadata', () => {
  assert.equal(summarizeGoal('# Refactor auth\nsecond line'), 'Refactor auth')
  assert.equal(shortFolderName('C:\\Users\\demo\\pix-h\\'), 'pix-h')
  assert.equal(formatDuration(125), '2m 5s')
  assert.equal(summarizeStage([done]).allDone, true)
  const batch = {batchId: 'b-2', userGoal: 'Multi-stage delivery', cwd: '/work/pix-h', status: 'running',
    workerCount: 2, counts: {queued: 1, running: 1, done: 0, failed: 0, aborted: 0},
    verifiedCount: 0, requiredChecks: 0, createdAt: 100, finishedAt: 0}
  const expanded = batchHTML(batch, [running, planned], false)
  // Stage pipeline renders S1 and S2 nodes; active S1 is expanded while pending S2 is collapsed into preview chips
  assert.match(expanded, /sa-pipeline.*S1.*S2/s)
  assert.match(expanded, /aria-expanded="true"[^>]*title="第 1 阶段"/)
  assert.match(expanded, /aria-expanded="false"[^>]*title="第 2 阶段"/)
  assert.match(expanded, /sa-stage-preview/)
  const collapsed = batchHTML({...batch, status: 'completed'}, [done], true)
  assert.match(collapsed, /is-collapsed/)
  assert.doesNotMatch(collapsed, /class="sa-grid"/)
  const dlg = reportDialogHTML(batch)
  assert.match(dlg, /<dialog class="pix-dialog"[^>]*><header><strong>批次报告<\/strong><button type="button" class="dsw-icon-btn" aria-label="关闭">.*<\/button><\/header><div class="pix-dialog-body"><div class="sa-dialog-content">/)

  // Attention (awaiting_answer) renders inline question box & reply form, and auto-expands its stage; done+needsReview renders review button & follow-up
  const attentionWorker = {...running, workerId: 'w-att', stage: 2, status: 'awaiting_answer', phase: 'awaiting_answer',
    attentionQuestion: '是否保留 v1 路由？', followupRounds: 1}
  const attentionHtml = workerHTML(attentionWorker)
  assert.match(attentionHtml, /待确认/)
  assert.match(attentionHtml, /sa-attention-box.*是否保留 v1 路由？/s)
  assert.match(attentionHtml, /sa-followup-form.*回复/s)
  assert.match(attentionHtml, /R2/)
  const reviewHtml = workerHTML({...done, needsReview: true})
  assert.match(reviewHtml, /待审阅.*确认.*追问/s)
  const multiStageWithAttention = batchHTML(batch, [done, attentionWorker], false)
  assert.match(multiStageWithAttention, /aria-expanded="false"[^>]*title="第 1 阶段"/)
  assert.match(multiStageWithAttention, /aria-expanded="true"[^>]*title="第 2 阶段"/)
})

test('project selection retains a choice, recovers from removed projects, and keeps dispatch disabled before loading', () => {
  assert.equal(targetProject([], '', 'missing'), '')
  assert.equal(targetProject(['a', 'b'], '', 'b'), 'b')
  assert.equal(targetProject(['a', 'b'], 'a', 'b'), 'a')
  assert.equal(targetProject(['a'], 'removed', 'missing'), 'a')
  const html = boardHTML([{kind: 'projectless', path: 'misc', name: 'Misc'}, {kind: 'project', path: 'project', name: 'Docs'}])
  // Project selection and submit are inside the new-task dialog; the closed board
  // must not offer direct dispatch until the runtime has loaded.
  assert.match(html, /<h1>任务中心<\/h1>/)
  assert.doesNotMatch(html, /Misc|执行蓝图|先审核计划/)
  assert.match(html, /class="dsw-btn-primary sa2-btn-sm" disabled=""/)
  assert.match(html, /class="sa2-events-toggle" aria-expanded="false"/)
  const withDrafts = boardHTML([{kind: 'project', path: 'project', name: 'Docs'}], true)
  assert.match(withDrafts, /任务看板.*执行蓝图.*草案/s)
  assert.doesNotMatch(withDrafts, /class="dsw-btn-primary sa2-btn-sm" disabled=""/)
})
