const assert = require('node:assert/strict')
const path = require('node:path')
const { app, BrowserWindow, protocol } = require('electron')
const mockHost = require('./task-completion-mock.cjs')

const profile = process.env.PIX_TASK_FIXTURE
if (!profile) throw new Error('Run via task-completion.test.mjs')
for (const key of ['userData', 'sessionData', 'crashDumps']) app.setPath(key, profile)
app.commandLine.appendSwitch('disable-background-networking')
const scheme = 'pix-task-test'
protocol.registerSchemesAsPrivileged([{ scheme, privileges: { standard: true, secure: true } }])

const initial = { project: '__projectless__', sessionFile: 'C:\\fixture\\initial.jsonl' }
const other = { project: 'D:\\fixture', sessionFile: 'D:\\fixture\\completed 会话.jsonl' }
const delayed = { ...other, sessionFile: 'D:\\fixture\\delayed.jsonl' }
const missing = { ...other, sessionFile: 'D:\\fixture\\missing.jsonl' }
const startedAt = Date.now() - 15_000
const settledAt = startedAt + 4100

async function run() {
  const webRoot = path.resolve(__dirname, '..')
  const { outputFiles } = require(path.join(webRoot, 'node_modules/esbuild')).buildSync({
    absWorkingDir: webRoot, entryPoints: ['src/main.tsx'], bundle: true, jsx: 'automatic',
    format: 'esm', outdir: profile, write: false,
  })
  // Private custom origin + a fake host: no real fetches, sockets, or desktop IPC.
  protocol.handle(scheme, req => {
    const route = new URL(req.url).pathname
    if (route === '/') return new Response(`<!doctype html><meta charset="utf-8"><div id="root"></div>
      <link rel="stylesheet" href="/main.css"><script>(${mockHost})(${JSON.stringify({ initial, other, missing, delayed, startedAt })})</script>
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
  const open = target => js(`taskFixture.open(${JSON.stringify(target)})`)
  const packets = type => js(`taskFixture.sent.filter(p => p.type === ${JSON.stringify(type)})`)
  const status = 'document.querySelector(".status-indicator")?.dataset.status'
  const work = 'document.querySelector(".work-summary")?.textContent'
  const chat = 'document.querySelector(".chat-inner")?.textContent'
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
    assert.equal(await js('document.querySelector(".desktop-title-brand").textContent'), 'Pix-H')
    assert.deepEqual(await packets('connect'), [{ type: 'connect', ...initial, startEmpty: false, view: 0 }])

    // No view field is also valid for older hosts. The final reply and unrelated RPC errors aren't settlement.
    await receive({ type: 'connected', ok: true, running: true, queue: ['Queued task'] })
    await until('taskFixture.sent.some(p => p.type === "view" && p.view === 0 && p.visible)')
    await pi({ type: 'message_end', message: { role: 'assistant', stopReason: 'stop', content: [
      { type: 'thinking', thinking: 'Worked' }, { type: 'text', text: 'Initial answer' },
    ] } })
    await receive({ type: 'system_notice', text: 'Unrelated notice' })
    await pi({ type: 'response', success: false, command: 'prompt', error: 'Follow-up rejected' })
    await until(`${chat}.includes('Follow-up rejected') && ${work}.includes('正在收尾') && ${status} === 'running'`)
    assert.equal(await js('!!document.querySelector(".reply-footer")'), false)
    await pi({ type: 'agent_settled', settledAt, outcome: 'success' }, 0)
    await until(`${status} === 'idle'`)
    assert.equal(await js('document.querySelector(".reply-footer time").dateTime'), new Date(settledAt).toISOString())
    assert.match(await js(work), / · 4s ·/)

    // Advisor usage entries render in the completed summary immediately, without reload.
    await pi({ type: 'entry_appended', entry: {
      id: 'usage-1', customType: 'pix-advisor-usage', data: { tokens: 8614, model: 'p/strong' },
    } })
    await pi({ type: 'entry_appended', entry: {
      id: 'usage-2', customType: 'pix-advisor-usage', data: { tokens: 1200, model: 'p/other' },
    } })
    await until(`(() => {
      const text = document.querySelector('.work-advisor-usage')?.textContent || '';
      return text.includes('p/strong') && text.includes('8.6K') &&
        text.includes('p/other') && text.includes('1.2K');
    })()`, 'advisor usage rendered in the completed summary')
    const summaryStyle = await js(`(() => {
      const el = document.querySelector('.work-summary-text');
      const style = getComputedStyle(el);
      return { clamp: style.webkitLineClamp, height: el.clientHeight, line: parseFloat(style.lineHeight) };
    })()`)
    assert.equal(summaryStyle.clamp, '2')
    assert.ok(summaryStyle.height <= summaryStyle.line * 2 + 2, 'completed summary is capped at two lines')

    const finish = (id, target, background) => receive({
      type: 'task_finished', id, ...target, projectName: 'Fixture', title: id, elapsedMs: 4100, background,
    })
    await finish('Foreground done', initial, false)
    await finish('Background done', other, true)
    await finish('Background done', other, true)
    await finish('Unbound done', { project: other.project, sessionFile: '' }, true)
    await until('document.querySelectorAll(".task-completion-card").length === 3')
    assert.equal(await js('document.querySelectorAll(".task-completion-view").length'), 1)
    assert.deepEqual(await packets('connect'), [{ type: 'connect', ...initial, startEmpty: false, view: 0 }])
    const notifications = await js('taskFixture.notifications')
    assert.deepEqual(notifications.filter(p => p.id === 'Background done'), [{
      id: 'Background done',
      ...other,
      projectName: 'Fixture',
      title: 'Background done',
      elapsedMs: 4100,
    }])
    assert.equal(notifications.some(p => p.id === 'Foreground done'), false)

    await js('document.querySelector(".queue-chip button[title^=修改]").click()')
    await until('!!document.querySelector("#pix-edit-queue")')
    await js('document.querySelector(".task-completion-view").click()')
    await until('taskFixture.sent.some(p => p.type === "connect" && p.view === 1)')
    assert.deepEqual((await packets('connect')).at(-1), { type: 'connect', ...other, startEmpty: false, view: 1 })
    assert.deepEqual(await packets('queue_editing'), [true, false].map(active => ({ type: 'queue_editing', active, view: 0, expectedSessionFile: initial.sessionFile })))
    assert.deepEqual((await packets('view')).at(-1), { type: 'view', visible: false, view: 0 })
    assert.equal(await js('!!document.querySelector("#pix-edit-queue")'), false)
    await receive({ type: 'connected', ok: true, finishing: true, ...other, view: 1 })
    await until(`${chat}.includes('Other history') && ${work}.includes('正在收尾')`)
    await until('taskFixture.sent.some(p => p.type === "view" && p.view === 1 && p.visible)')
    await pi({ type: 'agent_settled', settledAt }, 0)
    await receive({ type: 'connected', ok: true, ...initial, view: 0 })
    await receive({ type: 'system_notice', text: 'Old view notice', view: 0 })
    await receive({ type: 'system_notice', text: 'Current view notice', view: 1 })
    await until(`${chat}.includes('Current view notice')`)
    assert.equal(await js(`${chat}.includes('Old view notice')`), false)
    assert.equal(await js(status), 'running')

    await open(delayed)
    await until('typeof taskFixture.releaseHistory === "function"')
    await until('taskFixture.sent.some(p => p.type === "connect" && p.view === 2)', 'Pi connect does not wait for history')
    await open(missing)
    await until('taskFixture.sent.some(p => p.type === "connect" && p.view === 3)')
    await js('taskFixture.releaseHistory()')
    await receive({ type: 'connected', ok: false, ...missing, error: 'Fixture session not found', view: 3 })
    await until(`${status} === 'failed' && document.querySelector('.toast')?.textContent === 'Fixture session not found'`)
    assert.equal(await js(`${chat}.includes('Stale delayed history') || ${chat}.includes('Other history')`), false)
    assert.deepEqual((await packets('connect')).slice(2), [
      { type: 'connect', ...delayed, startEmpty: false, view: 2 },
      { type: 'connect', ...missing, startEmpty: false, view: 3 },
    ])

    // Switching back to a chat must restore advisor entries from history, and a stale
    // delayed history response for the abandoned chat must not overwrite the active one.
    const advisorText = () => js(`((${chat} || '').includes('唯一的顾问介入文本-保持可见') ? 'yes' : 'no')`)
    await open(initial)
    await until(`${chat}?.includes('Initial history')`, 'chat A history loaded')
    const connectCount = (await packets('connect')).length
    await open(other)
    await until(`taskFixture.sent.filter(p => p.type === "connect").length >= ${connectCount + 1}`)
    const lastView = await js('taskFixture.sent.filter(p => p.type === "connect").at(-1).view')
    await receive({ type: 'connected', ok: true, ...other, view: lastView })
    await until(`${chat}?.includes('Other history')`, 'chat B opened')
    assert.equal(await advisorText(), 'no', 'advisor entry must not leak into chat B')
    assert.equal(await js("(document.querySelector('.work-advisor-count')?.textContent || '').includes('1')"), false)
    const connectCount2 = (await packets('connect')).length
    await open(initial)
    await until(`taskFixture.sent.filter(p => p.type === "connect").length >= ${connectCount2 + 1}`)
    const lastView2 = await js('taskFixture.sent.filter(p => p.type === "connect").at(-1).view')
    await receive({ type: 'connected', ok: true, ...initial, view: lastView2 })
    await until(`${chat}?.includes('Initial history')`, 'chat A history reloaded')
    await until("(document.querySelector('.work-advisor-count')?.textContent || '').includes('1')", 'advisor step present')
    await js('document.querySelector(".work-summary").click()')
    await until(`${chat}?.includes('唯一的顾问介入文本-保持可见')`, 'advisor entry body restored after switching back')
    const occurrences = await js(`((${chat} || '').match(/唯一的顾问介入文本-保持可见/g) || []).length`)
    assert.equal(occurrences, 1, 'advisor entry restored exactly once')
    assert.equal(await js(`${chat}.includes('Other history')`), false)

    await until('document.querySelectorAll(".task-completion-card").length === 1', 'foreground card expiry', 7500)
    assert.match(await js('document.querySelector(".task-completion-stack").textContent'), /Unbound done/)
    // Workstation jobs stay separate from the existing Pix-only upload/download flow.
    const clickLabel = async (selector, label) => {
      const button = 'Array.from(document.querySelectorAll(' + JSON.stringify(selector) + ')).find(b => !b.disabled && b.textContent.trim() === ' + JSON.stringify(label) + ')'
      await until('!!(' + button + ')')
      await js('(' + button + ').click()')
    }
    await clickLabel('.desktop-menubar button', '帮助')
    await clickLabel('.desktop-menu-popup button', '工作站迁移与重建')
    await until('document.querySelector("dialog[open] .dsw-btn-primary")?.disabled')
    await clickLabel('dialog[open] button', '添加目录')
    const dock = 'document.querySelector(".workstation-dock")'
    const minimize = 'document.querySelector(".workstation-minimize").click()'
    const closeKit = 'document.querySelector("dialog[open] header button[aria-label=关闭]").click()'
    await js('document.querySelector("dialog[open] input[type=checkbox]").click()')
    await clickLabel('dialog[open] button', '选择保存位置并打包校验')
    await until('taskFixture.kitRuns === 1')
    await js(minimize)
    await until(`!document.querySelector("dialog[open]") && ${dock}?.dataset.state === "busy"`)
    assert.ok(await js(`Math.abs(${dock}.getBoundingClientRect().right - innerWidth) < 2`))
    await js('document.querySelector(".desktop-menubar button").focus()')
    assert.ok(await js('document.activeElement.matches(".desktop-menubar button")'))
    await js('taskFixture.kitProgress({stage:"pack", size:1073741824, files:42, skipped:0})')
    await until(`${dock}.textContent.includes("42 文件") && ${dock}.textContent.includes("GiB")`)
    await js(`${dock}.click()`)
    await until('document.querySelector("dialog[open] .migration-result")?.textContent.includes("42 文件")')
    assert.ok(await js('document.querySelector("dialog[open] input[type=checkbox]").checked'))
    assert.deepEqual(await js('taskFixture.kit'), { roots: ['D:/fixture'], fast: true, pix: false })
    await clickLabel('dialog[open] button', '追加目录')
    await until('document.querySelector("dialog[open] .migration-items")?.textContent.includes("D:/missing")')
    await until('document.querySelector("dialog[open] .migration-error")?.textContent.includes("D:/fixture")')
    assert.equal(await js('taskFixture.kitRuns'), 1)
    await js(closeKit)
    await until(`!!${dock}`)
    await js('taskFixture.kitProgress({stage:"verify", size:16, total:32, files:0, skipped:0})')
    await until(`${dock}.textContent.includes("50%")`)
    await clickLabel('.desktop-menubar button', '帮助')
    await clickLabel('.desktop-menu-popup button', '工作站迁移与重建')
    await until('document.querySelector("dialog[open] .migration-items")?.textContent.includes("D:/missing")')
    const append = 'Array.from(document.querySelectorAll("dialog[open] button")).find(b => b.textContent.trim() === "追加目录")'
    await until('(' + append + ')?.disabled === false')
    await js('taskFixture.kitProgress({stage:"seal", size:32, total:33, files:0, skipped:0})')
    await until('(' + append + ')?.disabled === true')
    await js(minimize)
    await js('taskFixture.finishKit()')
    await until(`${dock}?.dataset.state === "done" && !document.querySelector("dialog[open]")`)
    await clickLabel('.desktop-menubar button', '帮助')
    await clickLabel('.desktop-menu-popup button', '工作站迁移与重建')
    await until('document.querySelector("dialog[open] .migration-result")?.textContent.includes("E:/Pix-Workstation-test")')
    assert.equal(await js('taskFixture.kitRuns'), 1)
    await clickLabel('dialog[open] button', '仅校验')
    await until('taskFixture.kitRuns === 2')
    await js(minimize)
    await js('taskFixture.finishKit({ unavailable: 1, unavailableExamples: ["data/01-demo/locked.tmp"] })')
    await until(`${dock}?.dataset.state === "error" && ${dock}.textContent.includes("未读取")`)
    await js(`${dock}.click()`)
    await until('document.querySelector("dialog[open] .migration-error")?.textContent.includes("locked.tmp")')
    assert.ok(await js('document.querySelector("dialog[open] .migration-result").textContent.includes("excluded.jsonl")'))
    await clickLabel('dialog[open] button', '仅校验')
    await until('taskFixture.kitRuns === 3')
    await js(minimize)
    await js('taskFixture.failKit()')
    await until(`${dock}?.dataset.state === "error"`)
    await js(`${dock}.click()`)
    await until('document.querySelector("dialog[open] .migration-error")?.textContent.includes("test failure")')
    await js(closeKit)
    await until(`!document.querySelector("dialog[open]") && !${dock} && !taskFixture.kitProgress`)

    // Migration closes the dialog, keeps progress in the real shell and exposes the saved location.
    const card = 'document.querySelector(".migration-download")'
    async function startMigration() {
      await js(`Array.from(document.querySelectorAll('.desktop-menubar button')).find(b => b.textContent.trim() === '帮助').click()`)
      await until('document.querySelector(".desktop-menu-popup")?.textContent.includes("打包 / 迁移本地数据")')
      await js(`Array.from(document.querySelectorAll('.desktop-menu-popup button')).find(b => b.textContent.includes("打包 / 迁移本地数据")).click()`)
      const button = 'Array.from(document.querySelectorAll("dialog[open] button")).find(b => !b.disabled && b.textContent.includes("生成并下载迁移包"))'
      await until(`!!(${button})`)
      await until("document.querySelector('.migration-excluded')?.textContent.includes('回合检查点')")
      assert.equal(await js('!!document.querySelector("dialog[open] input[type=checkbox]")'), false)
      await js(`(${button}).click()`)
      await until(`!document.querySelector("dialog[open]") && ${card}?.dataset.stage === "packing"`)
      assert.equal(await js(`${card}.querySelector("progress").hasAttribute("value")`), false)
    }
    await startMigration()
    await js('taskFixture.migrationProgress({ received: 256, total: 1024 })')
    await until(`${card}?.querySelector("progress")?.value === 25`)
    const saved = 'C:\\fixture\\Downloads\\pix-migration.zip'
    await js(`taskFixture.finishMigration(${JSON.stringify(saved)})`)
    await until(`${card}?.dataset.stage === "done"`)
    assert.ok((await js(`${card}.textContent`)).includes(saved))
    await js(`${card}.querySelector(".dsw-btn-secondary").click()`)
    await until('taskFixture.revealedMigration')
    await js(`${card}.querySelector("header button").click()`)
    await until(`!${card}`)
    await startMigration()
    await js('taskFixture.failMigration(new Error("HTTP 500"))')
    await until(`${card}?.dataset.stage === "error" && ${card}.textContent.includes("HTTP 500")`)

    const chatEvent = event => pi(event, lastView2)
    const providerError = errorMessage => chatEvent({ type: 'message_end', message: {
      role: 'assistant', content: [], stopReason: 'error', errorMessage, timestamp: Date.now(),
    } })
    const beginTurn = async content => {
      await chatEvent({ type: 'agent_start' })
      await chatEvent({ type: 'message_end', message: { role: 'user', content, timestamp: Date.now() } })
    }
    const liveStatus = 'document.querySelector(".work-live-status")?.textContent'
    const errorBanner = 'document.querySelector(".chat-error")'
    await beginTurn('Retried request')
    await providerError('Transient gateway error')
    await chatEvent({ type: 'agent_end', willRetry: true })
    await chatEvent({ type: 'auto_retry_start', attempt: 1, maxAttempts: 3, delayMs: 1000 })
    await until(`${liveStatus}?.includes('自动重试 1/3') && ${status} === 'running'`)
    assert.equal(await js(`!!${errorBanner} || ${chat}.includes('Transient gateway error')`), false)
    await chatEvent({ type: 'agent_start' })
    await chatEvent({ type: 'message_end', message: { role: 'assistant', content: 'Recovered answer', stopReason: 'stop' } })
    await chatEvent({ type: 'auto_retry_end', success: true, attempt: 1 })
    await chatEvent({ type: 'agent_settled', outcome: 'success' })
    await until(`${status} === 'idle' && ${chat}.includes('Recovered answer')`)
    assert.equal(await js(`!!${errorBanner}`), false)

    await beginTurn('Failed request')
    await providerError('Last assistant attempt error')
    await chatEvent({ type: 'agent_end', willRetry: false })
    await until(`${liveStatus}?.includes('正在收尾')`)
    assert.equal(await js(`!!${errorBanner}`), false)
    await chatEvent({ type: 'agent_settled', outcome: 'error', finalError: 'Confirmed final provider failure' })
    await until(`${status} === 'idle' && ${errorBanner}?.textContent.includes('Confirmed final provider failure')`)
    assert.equal(await js(`${chat}.includes('Last assistant attempt error')`), false)

    console.log('Task completion fixture passed')
  } finally {
    win.destroy()
  }
}

app.on('window-all-closed', () => {})
app.whenReady().then(run).then(() => app.exit(0), err => { console.error(err); app.exit(1) })
