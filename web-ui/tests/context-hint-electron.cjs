const assert = require('node:assert/strict')
const path = require('node:path')
const { app, BrowserWindow, protocol } = require('electron')
const mockHost = require('./context-hint-mock.cjs')

const profile = process.env.PIX_CONTEXT_HINT_FIXTURE
if (!profile) throw new Error('Run via context-hint.test.mjs')
for (const key of ['userData', 'sessionData', 'crashDumps']) app.setPath(key, profile)
app.commandLine.appendSwitch('disable-background-networking')
const scheme = 'pix-context-hint-test'
protocol.registerSchemesAsPrivileged([{ scheme, privileges: { standard: true, secure: true } }])

const initial = { project: '__projectless__', sessionFile: 'C:\\fixture\\initial.jsonl' }
const other = { project: 'D:\\fixture', sessionFile: 'D:\\fixture\\other.jsonl' }
const startedAt = Date.now() - 15_000

async function run() {
  const webRoot = path.resolve(__dirname, '..')
  const { outputFiles } = require(path.join(webRoot, 'node_modules/esbuild')).buildSync({
    absWorkingDir: webRoot, entryPoints: ['src/main.tsx'], bundle: true, jsx: 'automatic',
    format: 'esm', outdir: profile, write: false,
  })
  protocol.handle(scheme, req => {
    const route = new URL(req.url).pathname
    if (route === '/') return new Response(`<!doctype html><meta charset="utf-8"><div id="root"></div>
      <link rel="stylesheet" href="/main.css"><script>(${mockHost})(${JSON.stringify({ initial, other, startedAt })})</script>
      <script type="module" src="/main.js"></script>`, { headers: {
      'Content-Type': 'text/html; charset=utf-8',
      'Content-Security-Policy': "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:",
    } })
    const file = outputFiles.find(f => route === '/' + path.basename(f.path))
    return file ? new Response(file.contents, { headers: {
      'Content-Type': route.endsWith('.css') ? 'text/css' : 'text/javascript',
    } }) : new Response('', { status: 404 })
  })
  const win = new BrowserWindow({ show: false, webPreferences: { sandbox: true, backgroundThrottling: false } })
  const js = source => win.webContents.executeJavaScript(source)
  const receive = pkt => js(`taskFixture.receive(${JSON.stringify(pkt)}); true`)
  const pi = (event, view) => receive({ type: 'pi_event', event, view })
  const packets = type => js(`taskFixture.sent.filter(p => p.type === ${JSON.stringify(type)})`)
  const stats = (tokens, window, view) => pi({ type: 'response', success: true, command: 'get_session_stats',
    data: { contextUsage: { tokens, contextWindow: window }, tokens: { total: 999_999_999 }, cost: { total: 0 } } }, view)
  const hint = 'document.querySelector(".context-hint-card")'
  const hintVariant = 'document.querySelector(".context-hint-card")?.dataset.variant'
  const actions = 'document.querySelectorAll(".context-hint-actions button")'
  const status = 'document.querySelector(".status-indicator")?.dataset.status'
  const compactCard = 'document.querySelector(".context-compaction-card")'
  const phase = `${compactCard}?.querySelector('.context-compaction-phase')?.textContent`
  const cancel = `${compactCard}?.querySelector('.context-compaction-cancel')`
  const longWait = `${compactCard}?.querySelector('.context-compaction-hint')`
  const job = { ...initial, title: '', id: 'compact-a', startedAt: Date.now() - 181_000, status: 'running' }
  let revision = 0
  const snapshot = (job, view) => receive({ type: 'context_compactions', revision: ++revision, jobs: [job], view })
  async function until(expr, label = expr, timeout = 4000) {
    const end = Date.now() + timeout
    do {
      const found = await js(expr)
      if (found) return found
      await new Promise(resolve => setTimeout(resolve, 25))
    } while (Date.now() < end)
    throw new Error(`Timed out waiting for ${label}`)
  }
  try {
    await win.loadURL(`${scheme}://renderer/`)
    await until('taskFixture.sent.some(p => p.type === "connect")')
    await receive({ type: 'connected', ok: true, running: false, ...initial, view: 0 })
    await until(`${status} === 'idle'`)

    // 1) settle first, stats later: nothing may show before the stats reply arrives.
    await pi({ type: 'agent_start' }, 0)
    await pi({ type: 'message_end', message: { role: 'assistant', stopReason: 'stop', content: [
      { type: 'text', text: 'Done' }] } }, 0)
    await pi({ type: 'agent_settled', settledAt: startedAt + 1000, outcome: 'success' }, 0)
    await until(`${status} === 'idle'`)
    assert.equal(await js(`!!${hint}`), false, 'no hint before a stats reply')

    // 2) High cumulative usage is irrelevant: just below 250k at a 1M window must not hint.
    await stats(249_999, 1_000_000, 0)
    await new Promise(r => setTimeout(r, 150))
    assert.equal(await js(`!!${hint}`), false, 'context below both thresholds must not hint despite high cumulative usage')

    // 3) stale stats for another view must not hint on the current one.
    await stats(900_000, 1_000_000, 7)
    await new Promise(r => setTimeout(r, 150))
    assert.equal(await js(`!!${hint}`), false, 'stats for another view must not hint')

    // 4) Exactly 250k triggers the new-chat hint even at only 25% of a 1M window.
    await stats(250_000, 1_000_000, 0)
    await until(`!!${hint}`)
    assert.equal(await js(hintVariant), 'new-session')
    assert.match(await js(`${hint}.textContent`), /250k token · 25%/)
    assert.equal((await packets('connect')).length, 1, 'showing a hint does not switch chats')
    // Repeat replies must not re-show after dismissal.
    await js('document.querySelector(".context-hint-card .task-completion-close").click()')
    await until(`!${hint}`)
    await stats(260_000, 1_000_000, 0)
    await new Promise(r => setTimeout(r, 150))
    assert.equal(await js(`!!${hint}`), false, 'dismissed new-session hint must not reappear')

    // 5) ratio >= 80%: compact hint; its button sends the existing compact command.
    await stats(800_000, 1_000_000, 0)
    await until(`!!${hint}`)
    assert.equal(await js(hintVariant), 'compact')
    assert.deepEqual(await js(`Array.from(${actions}, b => b.textContent.trim())`), ['压缩上下文', '新开对话'])
    await js(`${actions}[0].click()`)
    await until(`!${hint}`)
    assert.deepEqual(await packets('compact'), [{ type: 'compact', view: 0, expectedSessionFile: initial.sessionFile }])
    await snapshot(job)
    await until(`${compactCard}?.dataset.status === 'running' && ${status} === 'compacting' && !!${longWait}`)
    assert.match(await js(`${compactCard}.textContent`), /Initial chat/)
    assert.equal(await js(`!!${phase}`), false, 'older hosts do not imply a phase')
    assert.equal(await js(`!!${compactCard}.querySelector('.context-compaction-error')`), false, 'long waits are not failures')
    assert.equal(await js('document.querySelector(".composer-send-btn").title'), '等待上下文压缩完成')
    for (const [update, text] of [
      [{ phase: 'preparing' }, '正在准备'],
      [{ phase: 'queued' }, '正在排队'],
      [{ phase: 'summarizing' }, '正在生成摘要'],
      [{ phase: 'retrying' }, '正在重试'],
      [{ phase: 'retrying', retryAttempt: 1 }, '正在重试 1'],
      [{ phase: 'retrying', retryAttempt: 2, maxRetryAttempts: 3, retryDelayMs: 1500 }, '正在重试 2/3 · 重试间隔：'],
      [{ phase: 'saving' }, '正在确认摘要已写入'],
    ]) {
      await snapshot({ ...job, ...update })
      await until(`(${phase} || '').startsWith(${JSON.stringify(text)})`)
    }
    await receive({ type: 'context_compactions', revision: revision - 1, jobs: [{ ...job, phase: 'retrying' }] })
    assert.equal(await js(phase), '正在确认摘要已写入', 'older snapshots do not roll progress back')
    // compact hint is one-shot too
    await stats(870_000, 1_000_000, 0)
    await new Promise(r => setTimeout(r, 150))
    assert.equal(await js(`!!${hint}`), false, 'dismissed compact hint must not reappear')

    // 6) queued task auto-starts right after settle, stats arrive late: hint must be
    //    gone and must not reappear while the new turn runs. Use the OTHER session
    // (never dismissed a hint) so one-shot dedup doesn't mask the behavior.
    await js(`taskFixture.open(${JSON.stringify(other)})`)
    await until('taskFixture.sent.some(p => p.type === "connect" && p.view === 1)')
    await receive({ type: 'connected', ok: true, running: false, ...other, view: 1 })
    await until(`${status} === 'idle'`)
    assert.equal(await js(`${compactCard}?.dataset.status`), 'running', 'the previous chat keeps its progress card')
    await stats(900_000, 1_000_000, 1)
    await until(`!!${hint}`)
    await pi({ type: 'agent_start' }, 1)
    await until(`!${hint}`)
    await stats(950_000, 1_000_000, 1) // stale reply during the running turn
    await new Promise(r => setTimeout(r, 150))
    assert.equal(await js(`!!${hint}`), false, 'hint must stay hidden while a queued turn runs')

    // 7) switching sessions never carries a hint over.
    await pi({ type: 'agent_settled', settledAt: startedAt + 5000, outcome: 'success' }, 1)
    await until(`${status} === 'idle'`)
    await js(`${compactCard}.querySelector('.task-completion-view').click()`)
    await until('taskFixture.sent.some(p => p.type === "connect" && p.view === 2)')
    await receive({ type: 'connected', ok: true, running: false, ...initial, view: 2 })
    await until(`${status} === 'compacting'`)
    assert.equal(await js(`!!${hint}`), false, 'switching sessions must not inherit a hint')
    await js(`${compactCard}.querySelector('.task-completion-close').click()`)
    await until(`!${compactCard}`)
    assert.equal(await js(status), 'compacting', 'hiding the card does not cancel compression')
    assert.equal((await packets('abort')).length, 0)
    assert.deepEqual(await packets('cancel_compaction'), [])
    await snapshot({ ...job, phase: 'summarizing' })
    assert.equal(await js(`!!${compactCard}`), false, 'phase changes do not undo hiding')
    await snapshot({ ...job, status: 'failed', finishedAt: Date.now(), error: 'fixture failure' })
    await until(`${compactCard}?.dataset.status === 'failed' && ${status} === 'idle'`)
    assert.match(await js(`${compactCard}.textContent`), /fixture failure/)
    await js(`${compactCard}.querySelector('.task-completion-view').click()`)
    await until('taskFixture.sent.filter(p => p.type === "compact").length === 2')
    const retry = { ...job, id: 'compact-b', startedAt: Date.now() }
    await snapshot(retry)
    await until(`${compactCard}?.dataset.status === 'running' && ${status} === 'compacting'`)
    assert.equal(await js(`!!${longWait}`), false, 'short waits do not show the long-wait hint')
    // back to the other session: no hint until fresh stats arrive for it
    await js(`taskFixture.open(${JSON.stringify(other)})`)
    await until('taskFixture.sent.some(p => p.type === "connect" && p.view === 3)')
    await receive({ type: 'connected', ok: true, running: false, ...other, view: 3 })
    await until(`${status} === 'idle'`)
    assert.equal(await js(`!!${hint}`), false, 'reopened session starts without a hint until fresh stats')
    const statsBefore = (await packets('get_stats')).length
    await snapshot({ ...retry, status: 'done', finishedAt: Date.now(), error: '' })
    await until(`${compactCard}?.dataset.status === 'done'`)
    assert.equal((await packets('get_stats')).length, statsBefore, 'background completion must not refresh the selected chat')
    // The percentage rule still works on a small window below 250k.
    await stats(100_000, 200_000, 3)
    await until(`!!${hint}`)
    assert.equal(await js(hintVariant), 'new-session')
    await js(`${actions}[0].click()`)
    await until('taskFixture.sent.some(p => p.type === "connect" && p.view === 4)')
    assert.deepEqual((await packets('connect')).at(-1), {
      type: 'connect', project: other.project, sessionFile: '', startEmpty: true, view: 4,
    })

    // A rejection must restore the draft, not leave a phantom sent bubble.
    await receive({ type: 'connected', ok: true, running: false, ...other, view: 4 })
    await until(`${status} === 'idle'`)
    await js('document.querySelector(".cm-content").focus()')
    await win.webContents.insertText('pending fixture')
    await until('document.querySelector(".cm-content")?.textContent.includes("pending fixture")')
    await js('document.querySelector(".composer-send-btn").click()')
    await until('taskFixture.sent.some(p => p.type === "prompt")')
    const sent = (await packets('prompt')).at(-1)
    assert.equal(sent.expectedSessionFile, other.sessionFile)
    await receive({ type: 'prompt_error', code: 'session_mismatch', client_id: sent.client_id, view: 4 })
    await until('document.querySelector(".cm-content")?.textContent.includes("pending fixture") && !document.querySelector(".msg-user")')

    // A card in a different project can cancel by exact job identity without switching chats.
    const oldJob = { ...retry, id: 'old-job', phase: 'summarizing' }
    const replacement = { ...oldJob, id: 'replacement-job', title: 'Replacement compaction' }
    const cancelPacket = ({ id, project, sessionFile }) => ({ type: 'cancel_compaction', jobId: id, project, sessionFile })
    await snapshot(oldJob, 2)
    await until(`${compactCard}?.dataset.status === 'running' && !!${cancel}`)
    assert.equal(await js(`${cancel}.getAttribute('aria-label')`), '取消压缩：Initial chat')
    assert.equal(await js(`${cancel}.focus(); document.activeElement === ${cancel}`), true, 'cancel is keyboard-focusable')
    await js(`${cancel}.click()`)
    assert.deepEqual(await packets('cancel_compaction'), [cancelPacket(oldJob)])
    assert.equal((await packets('connect')).at(-1).view, 4)
    assert.equal(await js(status), 'idle', 'cancelling the background job does not block the selected chat')

    // A stale click can race another job for the same file. The rejection is global,
    // and must not cancel, hide, or disable the replacement job.
    await snapshot(replacement, 2)
    await until(`${compactCard}?.textContent.includes('Replacement compaction')`)
    await receive({ type: 'compact_cancel_rejected', error: 'Stale compaction job' })
    await until(`document.querySelector('.toast')?.textContent === 'Stale compaction job'`)
    assert.equal(await js(`${cancel}.disabled`), false)
    await js(`${cancel}.click()`)
    const cancelPackets = [cancelPacket(oldJob), cancelPacket(replacement)]
    assert.deepEqual(await packets('cancel_compaction'), cancelPackets)
    await snapshot({ ...replacement, phase: 'cancelling' }, 2)
    await until(`${phase} === '正在取消' && ${cancel}?.disabled`)
    await js(`${cancel}.click()`)
    assert.deepEqual(await packets('cancel_compaction'), cancelPackets, 'no duplicate once cancelling is reported')

    await js(`taskFixture.open(${JSON.stringify(initial)})`)
    await until('taskFixture.sent.some(p => p.type === "connect" && p.view === 5)')
    await receive({ type: 'connected', ok: true, running: false, ...initial, view: 5 })
    await until(`${status} === 'compacting'`)
    const statsBeforeCancel = (await packets('get_stats')).length
    await snapshot({ ...replacement, phase: 'cancelling', status: 'cancelled', finishedAt: Date.now(), error: '' }, 2)
    await until(`${compactCard}?.dataset.status === 'cancelled' && ${status} === 'idle'`)
    assert.match(await js(`${compactCard}.textContent`), /上下文压缩已取消/)
    assert.equal(await js(`!!${cancel} || !!${phase} || !!${longWait}`), false)
    assert.equal(await js(`${compactCard}.querySelector('.task-completion-view').textContent`), '查看对话')
    assert.equal((await packets('get_stats')).length, statsBeforeCancel, 'cancellation is not a successful compaction')
    console.log('Context hint fixture passed')
  } finally {
    win.destroy()
  }
}

app.on('window-all-closed', () => {})
app.whenReady().then(run).then(() => app.exit(0), err => { console.error(err); app.exit(1) })
