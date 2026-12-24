const assert = require('node:assert/strict')
const http = require('node:http')
const path = require('node:path')
const { pathToFileURL } = require('node:url')
const electron = require('electron')
const { app, BrowserWindow } = electron

const profile = process.env.PIX_PORT_UI_PROFILE
if (!profile) throw new Error('Run via pix-port-ui.test.mjs')
for (const key of ['userData', 'sessionData', 'crashDumps']) app.setPath(key, profile)
app.commandLine.appendSwitch('disable-background-networking')

const delay = ms => new Promise(resolve => setTimeout(resolve, ms))
async function until(read, label) {
  for (let i = 0; i < 80; i++) {
    const val = await read()
    if (val) return val
    await delay(50)
  }
  throw new Error(`Timed out: ${label}`)
}

const webRoot = path.resolve(__dirname, '..')
const { outputFiles } = require(path.join(webRoot, 'node_modules/esbuild')).buildSync({
  absWorkingDir: webRoot,
  entryPoints: ['tests/pix-port-ui-fixture.tsx'],
  bundle: true,
  jsx: 'automatic',
  outdir: profile,
  write: false,
})

const scheduled = {
  id: 'example', name: 'Daily report', prompt: 'Summarize yesterday', status: 'ACTIVE',
  runs_in: 'dedicated_chat', project_path: '', model: 'legacy-model', repeat_mode: 'custom',
  time_str: '09:00', weekdays: [], interval_minutes: 60, notification_policy: 'all_runs',
  rrule: 'FREQ=DAILY;INTERVAL=2;BYHOUR=9;BYMINUTE=0', runs: [],
}
let schedulePatch
let advisorPatch
let advisorState = { mode: 'off', provider: '', model: '', interval: 10, scope: 'all', projects: [] }
const revealedPaths = []
const server = http.createServer(async (req, res) => {
  if (req.url === '/api/advisor/settings') {
    res.setHeader('Content-Type', 'application/json')
    if (req.method === 'POST') {
      let body = ''
      for await (const chunk of req) body += chunk
      advisorPatch = JSON.parse(body)
      advisorState = { ...advisorState, ...advisorPatch }
    }
    return res.end(JSON.stringify({ ok: true, ...advisorState }))
  }
  if (req.url === '/api/reveal-path' && req.method === 'POST') {
    let body = ''
    for await (const chunk of req) body += chunk
    revealedPaths.push(JSON.parse(body))
    res.setHeader('Content-Type', 'application/json')
    return res.end(JSON.stringify({ ok: true, kind: 'file' }))
  }
  if (req.url === '/api/scheduled' || req.url === '/api/scheduled/example') {
    res.setHeader('Content-Type', 'application/json')
    if (req.method === 'PUT') {
      let body = ''
      for await (const chunk of req) body += chunk
      schedulePatch = JSON.parse(body)
      Object.assign(scheduled, schedulePatch)
      return res.end(JSON.stringify({ ok: true, task: scheduled }))
    }
    return res.end(JSON.stringify({ tasks: [scheduled] }))
  }
  if (req.url === '/api/language') {
    res.setHeader('Content-Type', 'application/json')
    return res.end(JSON.stringify({ lang: 'zh', dictionary: {} }))
  }
  if (req.url?.startsWith('/api/settings/advanced/subagents')) {
    const url = new URL(req.url, 'http://127.0.0.1')
    const aid = url.searchParams.get('agentId')
    res.setHeader('Content-Type', 'application/json')
    if (aid) {
      return res.end(JSON.stringify({
        selected: true, limited: false,
        agents: [{ id: 'sub_2_k4bsa', name: 'sub_2_k4bsa', role: 'worker', model: 'gpt-5', status: 'completed', turns: 2, depth: 1, maxTurns: 60, toolCallsCount: 1, updatedAt: Date.now(), elapsedMs: 1200 }],
        agent: {
          id: 'sub_2_k4bsa', name: 'sub_2_k4bsa', role: 'worker', model: 'gpt-5', status: 'completed',
          turns: 2, depth: 1, maxTurns: 60, toolCallsCount: 1, updatedAt: Date.now(), elapsedMs: 1200,
          task: 'Inspect target', output: 'All verified', error: '',
          transcript: [{ role: 'assistant', toolName: '', text: 'Finished check', pending: false }],
        },
      }))
    }
    return res.end(JSON.stringify({
      selected: true, limited: false,
      agents: [{ id: 'sub_2_k4bsa', name: 'sub_2_k4bsa', role: 'worker', model: 'gpt-5', status: 'completed', turns: 2, depth: 1, maxTurns: 60, toolCallsCount: 1, updatedAt: Date.now(), elapsedMs: 1200 }],
    }))
  }
  if (req.url?.startsWith('/api/project/')) {
    res.setHeader('Content-Type', 'application/json')
    return res.end(JSON.stringify({ is_git: false, branch: '', folders: [], branches: [], worktrees: [] }))
  }
  const asset = outputFiles.find(file => req.url === '/' + path.basename(file.path))
  if (asset) {
    res.setHeader('Content-Type', path.extname(asset.path) === '.css' ? 'text/css' : 'text/javascript')
    return res.end(asset.contents)
  }
  res.setHeader('Content-Type', 'text/html; charset=utf-8')
  res.end('<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/pix-port-ui-fixture.css"><div id="root"></div><script src="/pix-port-ui-fixture.js" defer></script>')
})

async function run() {
  await app.whenReady()

  // Verify splash.html loads cleanly
  const splash = new BrowserWindow({ width: 420, height: 250, show: false, frame: false })
  await splash.loadURL(pathToFileURL(path.resolve(__dirname, '../../desktop-electron/splash.html')).href)
  assert.equal(await splash.webContents.executeJavaScript('document.querySelector(".title")?.textContent'), 'Pix-H')
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  const origin = `http://127.0.0.1:${server.address().port}`
  const win = new BrowserWindow({
    width: 1120, height: 760, show: false,
    webPreferences: { sandbox: true, contextIsolation: true, backgroundThrottling: false },
  })
  splash.destroy()
  // Renderer exceptions can otherwise lose the calling fixture line across IPC.
  const js = async s => {
    const caller = new Error('Renderer evaluation failed')
    try {
      return await win.webContents.executeJavaScript(s)
    } catch (cause) {
      caller.cause = cause
      throw caller
    }
  }
  try {
    await win.loadURL(origin)
    // This hidden window must accept keyboard and pointer input without a desktop session.
    win.webContents.debugger.attach('1.3')
    await win.webContents.debugger.sendCommand('Emulation.setFocusEmulationEnabled', { enabled: true })
    const input = 'document.querySelector(".composer-textarea [contenteditable=true]")'
    const draft = () => js('document.getElementById("draft").textContent')
    await until(() => js(`Boolean(${input})`), 'composer ready')

    // 1. Icon-only stop button (no "停止" text)
    const stopText = await js('document.querySelector(".task-stop-button")?.textContent?.trim()')
    assert.equal(stopText, '')

    // 1b. Pix `_update_send_btn_state`: streaming + empty composer => accent button is Stop;
    //     typing a follow-up => accent Send (steer) returns + separate red Stop appears.
    const key = (key, options = {}) => js(`${input}.dispatchEvent(new KeyboardEvent('keydown', ${JSON.stringify({ key, bubbles: true, cancelable: true, ...options })}))`)
    const setDraft = async text => {
      await js(`${input}.focus()`)
      await key('a', { ctrlKey: true })
      await key('Backspace')
      if (text) await js(`document.execCommand('insertText', false, ${JSON.stringify(text)})`)
      await until(async () => await draft() === text, 'draft updated')
    }
    await setDraft('')
    await until(() => js('document.querySelector(".composer-send-btn")?.getAttribute("title")?.includes("停止当前正在运行的生成")'), 'empty composer while running → accent Stop')
    assert.equal(await js('!!document.querySelector(".task-stop-button")'), false, 'no separate Stop when the accent button already is Stop')
    await setDraft('mid-task follow-up')
    // Fixture preference: enter_queues_while_running = true → Enter queues, Ctrl+Enter steers.
    await until(() => js('/加入队列|发送中途追问/.test(document.querySelector(".composer-send-btn")?.getAttribute("title") || "")'), 'send arrow back while running with text')
    assert.ok(await js('!!document.querySelector(".task-stop-button")'), 'separate red Stop present')
    assert.ok(await js(`${input}.getAttribute('aria-placeholder').includes('Enter 加入队列')`), 'placeholder explains steer/queue')
    // Clicking the accent Send while running follows the same Enter preference (queue here).
    await js('document.querySelector(".composer-send-btn").click()')
    await until(async () => await draft() === '', 'accent Send while running submits per preference')
    // 2. Queue chip UI: edit + send now
    assert.ok(await js('document.querySelector(".queue-chip")?.textContent.includes("queued task one")'))
    await js('document.querySelector(".queue-chip [aria-label=\\"修改排期内容\\"]").click()')
    await until(() => js('Boolean(document.querySelector("#pix-edit-queue"))'), 'edit dialog open')
    await js(`(() => {
      const ta = document.querySelector("#pix-edit-queue");
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set.call(ta, "edited queued task");
      ta.dispatchEvent(new Event("input", { bubbles: true }));
    })()`)
    await js('document.querySelector("dialog.pix-dialog .dsw-btn-primary").click()')
    await until(() => js('document.querySelector(".queue-chip")?.textContent.includes("edited queued task")'), 'queue edited')
    await js('document.querySelector(".queue-steer-btn").click()')
    assert.equal(await js('document.getElementById("steered").textContent'), 'edited queued task')

    // 3. Right-click context menu on composer (type first so Select All is enabled)
    await setDraft('context menu sample')
    const openContext = () => js(`${input}.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 120, clientY: 120 }))`)
    await openContext()
    await until(() => js('Boolean(document.querySelector(".pix-ctx-menu"))'), 'context menu open')
    const ctxText = await js('document.querySelector(".pix-ctx-menu").innerText')
    for (const label of ['撤销', '重做', '剪切', '复制', '粘贴', '粘贴为纯文本', '删除', '全选']) {
      assert.ok(ctxText.includes(label), `Missing context menu item: ${label}`)
    }
    const menusBefore = await js('document.querySelectorAll(".pix-ctx-menu").length')
    await js('document.querySelectorAll(".pix-ctx-menu")[document.querySelectorAll(".pix-ctx-menu").length - 1].querySelector(".pix-ctx-item:last-child").click()')
    await until(() => js(`document.querySelectorAll(".pix-ctx-menu").length < ${menusBefore}`), 'context menu closed')
    assert.equal(await js('getSelection().toString()'), 'context menu sample', 'Select All selected the text')

    // 3b. Pasted paths are inline chips; draft, clipboard, and queued message retain the full path.
    const pathText = 'C:/Users/demo/PythonCode/git_code/Glove_Web'
    const prefix = '1.模型先采用 '
    const paste = text => js(`(() => {
      const clipboardData = new DataTransfer();
      clipboardData.setData('text/plain', ${JSON.stringify(text)});
      ${input}.dispatchEvent(new ClipboardEvent('paste', { clipboardData, bubbles: true, cancelable: true }));
    })()`)
    await setDraft(prefix)
    await paste(pathText)
    const chip = 'document.querySelector(".composer-path-chip")'
    await until(() => js(`Boolean(${chip})`), 'path chip appears')
    assert.equal(await draft(), prefix + pathText)
    assert.equal(await js(`${chip}.querySelector('span').textContent`), 'Glove_Web')
    assert.equal(await js(`${chip}.title`), pathText, 'hover tooltip has the whole path')
    assert.ok(!(await js(`${input}.innerText`)).includes(pathText), 'full path is not shown inline')
    await js(`${chip}.querySelector('button').click()`)
    await until(async () => await draft() === prefix, 'remove button deletes only the path')
    await key('z', { ctrlKey: true })
    await until(() => js(`Boolean(${chip})`), 'undo restores the chip')
    await key('Backspace')
    await until(async () => await draft() === prefix, 'Backspace deletes the entire chip')
    await paste(pathText)
    await key('a', { ctrlKey: true })
    assert.equal(await js(`(() => {
      const clipboardData = new DataTransfer();
      ${input}.dispatchEvent(new ClipboardEvent('copy', { clipboardData, bubbles: true, cancelable: true }));
      return clipboardData.getData('text/plain');
    })()`), prefix + pathText)
    await key('Enter')
    await until(() => js(`Array.from(document.querySelectorAll('.queue-chip')).some(el => el.title === ${JSON.stringify(prefix + pathText)})`), 'queued text retains full path')

    await js(`window.pixDesktop = { readClipboardText: async () => ${JSON.stringify(pathText)} }; ${input}.focus()`)
    await openContext()
    await js(`Array.from(document.querySelectorAll('.pix-ctx-menu button')).find(b => b.querySelector('span')?.textContent === '粘贴为纯文本').click()`)
    await until(async () => await draft() === pathText, 'plain-text paste inserts the path unchanged')
    assert.equal(await js(`Boolean(${chip})`), false)
    // Dispatch through Chromium: a hidden native window cannot own OS keyboard focus.
    for (const type of ['rawKeyDown', 'keyUp']) {
      await win.webContents.debugger.sendCommand('Input.dispatchKeyEvent', {
        type, key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, modifiers: 8,
      })
    }
    await until(async () => await draft() === pathText + '\n', 'Shift+Enter inserts a newline')
    await setDraft('')

    // 4. Video poster card & clickable filepath in markdown
    assert.ok(await js('Boolean(document.querySelector("[data-pix-video]"))'))
    assert.ok(await js('Boolean(document.querySelector("[data-pix-filepath=\\"src/App.tsx:42\\"]"))'))
    const citation = 'document.querySelector("a.pix-filepath-link")'
    for (const shiftKey of [false, true]) {
      await js(`${citation}.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, shiftKey: ${shiftKey} }))`)
      await until(() => revealedPaths.length === (shiftKey ? 2 : 1), 'citation activation reaches the local-path API')
      assert.deepEqual(revealedPaths.at(-1), {
        path: '/C:/fixture/Work%20Tree/src/App.tsx#L42C8', project: '__projectless__', reveal_only: shiftKey,
      })
      assert.equal(await js('location.origin'), origin)
    }

    // 5. Subagent step header & "查看子智能体 ↗" opens right sidebar inspector
    if (!await js('Boolean(document.querySelector(".step-subagent-btn"))')) {
      await js('document.querySelector(".work-summary").click()')
    }
    await until(() => js('Boolean(document.querySelector(".step-subagent-btn"))'), 'subagent button visible')
    assert.ok(await js('document.querySelector(".step-title")?.textContent.includes("已收集子智能体结果")'))
    await js('document.querySelector(".step-subagent-btn").click()')
    await until(() => js('document.querySelector(".right-sidebar")?.innerText.includes("All verified")'), 'right sidebar subagent detail loaded')

    // 6. Skills three-state toggle icon cycles auto (green) -> ask (yellow) -> off (gray) -> auto without opening extensions
    assert.equal(await js('document.querySelector(".skills-mode-btn")?.dataset.skillsMode'), 'auto')
    await js('document.querySelector(".skills-mode-btn").click()')
    await until(() => js('document.querySelector(".skills-mode-btn")?.dataset.skillsMode === "ask"'), 'skills switched to ask')
    assert.ok(await js('document.querySelector(".skills-mode-btn")?.title.includes("自选")'))
    await js('document.querySelector(".skills-mode-btn").click()')
    await until(() => js('document.querySelector(".skills-mode-btn")?.dataset.skillsMode === "off"'), 'skills switched to off')
    assert.ok(await js('document.querySelector(".skills-mode-btn")?.title.includes("已关闭")'))
    await js('document.querySelector(".skills-mode-btn").click()')
    await until(() => js('document.querySelector(".skills-mode-btn")?.dataset.skillsMode === "auto"'), 'skills cycled back to auto')
    assert.equal(await js('document.getElementById("skills-panel-opened").textContent'), '0', 'skills icon must not open extensions panel')

    // Switching conversations remounts the editor. Check the caret after actual mouse clicks,
    // both on the empty input and after returning to a conversation with a saved draft.
    const clickComposer = async theme => {
      const point = await js(`(() => {
        document.documentElement.dataset.theme = ${JSON.stringify(theme)};
        const r = ${input}.getBoundingClientRect();
        return { x: Math.round(r.left + 6), y: Math.round(r.top + 10) };
      })()`)
      for (const type of ['mousePressed', 'mouseReleased']) {
        await win.webContents.debugger.sendCommand('Input.dispatchMouseEvent', { type, ...point, button: 'left', clickCount: 1 })
      }
      await until(() => js(`document.activeElement === ${input} && getSelection().isCollapsed && ${input}.contains(getSelection().anchorNode)`), 'visible editor focused with a collapsed selection')
      const style = await js(`(() => {
        const { caretColor, color } = getComputedStyle(${input}); return { caretColor, color };
      })()`)
      assert.equal(style.caretColor, style.color, `${theme} theme caret uses the readable input text color`)
    }
    await setDraft('Draft before switching')
    const switchChat = () => js('document.getElementById("switch-chat").click()')
    await switchChat()
    await until(async () => await draft() === '', 'second chat has an empty draft')
    await clickComposer('dark')
    await switchChat()
    await until(async () => await draft() === 'Draft before switching', 'first chat restores its draft')
    await clickComposer('dark')
    await clickComposer('light')
    await win.webContents.insertText('X')
    await until(async () => (await draft()).replace('X', '') === 'Draft before switching' && (await draft()).includes('X'), 'typing continues at the caret')

    // 7. Advisor mode icon opens the mode/model menu and persists changes without restarting Pi.
    const advisorBtn = 'document.querySelector(".advisor-btn")'
    await until(() => js(`Boolean(${advisorBtn})`), 'advisor icon available')
    assert.equal(await js(`${advisorBtn}.dataset.advisorMode`), 'off')
    await js(`${advisorBtn}.click()`)
    await until(() => js('Boolean(document.querySelector(".advisor-pop"))'), 'advisor menu open')
    await js('document.querySelector(".advisor-mode[data-mode=periodic]").click()')
    await until(() => js(`${advisorBtn}.dataset.advisorMode === 'periodic'`), 'periodic mode applied')
    assert.deepEqual(advisorPatch, { mode: 'periodic' })
    assert.ok(await js('Boolean(document.querySelector(".advisor-field select"))'), 'periodic exposes interval')
    await js('document.querySelector(".advisor-model-trigger").click()')
    await until(() => js('Boolean(document.querySelector(".advisor-model-search input"))'), 'searchable model picker open')
    await js(`(() => {
      const input = document.querySelector('.advisor-model-search input');
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, 'claude');
      input.dispatchEvent(new Event('input', { bubbles: true }));
    })()`)
    await until(() => js('document.querySelectorAll(".advisor-model-option").length === 2'), 'model search filters the list')
    assert.ok(await js('document.querySelector(".advisor-model-list")?.textContent.includes("Claude Opus 4")'))
    assert.equal(await js('document.querySelector(".advisor-model-list")?.textContent.includes("GPT")'), false)
    await js('Array.from(document.querySelectorAll(".advisor-model-option")).find(b => b.textContent.includes("Claude Opus 4")).click()')
    await until(() => advisorPatch?.model === 'claude-opus-4', 'advisor model saved')
    assert.deepEqual(advisorPatch, { provider: 'anthropic', model: 'claude-opus-4' })
    await until(() => js('!document.querySelector(".advisor-scope-btn").disabled'), 'advisor settings saved')
    await js('Array.from(document.querySelectorAll(".advisor-scope-btn")).find(b => b.textContent.includes("仅选中工程")).click()')
    await until(() => advisorPatch?.scope === 'selected', 'advisor scope changed')
    assert.deepEqual(advisorPatch, { scope: 'selected', projects: ['__projectless__'] })
    // The mock receives the POST before React renders and enables the new controls.
    const repoCheckbox = 'Array.from(document.querySelectorAll(".advisor-project")).find(label => label.textContent.includes("Fixture repo"))?.querySelector("input")'
    await until(() => js(`(${repoCheckbox})?.disabled === false`), 'advisor project checkbox ready')
    await js(`(${repoCheckbox}).click()`)
    await until(() => Array.isArray(advisorPatch?.projects) && advisorPatch.projects.includes('C:/repo'), 'project added to advisor scope')
    assert.deepEqual(advisorPatch.projects, ['__projectless__', 'C:/repo'])
    await until(() => js('!document.querySelector(".advisor-override").disabled'), 'advisor override ready')
    const advisorClick = selector => js(`document.querySelector(${JSON.stringify(selector)}).click()`)
    assert.equal(await js('document.querySelector(".advisor-consent input").checked'), false)
    await advisorClick('.advisor-override')
    await until(() => js('!document.querySelector(".advisor-scope")'), 'chat override hides project scope')
    await advisorClick('.advisor-mode[data-mode=guided]')
    await until(() => js(`${advisorBtn}.dataset.advisorMode === 'guided'`), 'guided enabled')
    assert.match(await js('document.querySelector(".advisor-budget").textContent'), /8 次或累计 100000 tokens/)
    const setLimit = (name, value) => js(`(() => {
      const input = document.querySelector('.advisor-limits input[name=${name}]');
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, '${value}');
      input.dispatchEvent(new Event('input', { bubbles: true }));
    })()`)
    const budgetText = () => js('document.querySelector(".advisor-budget").textContent')
    assert.match(await budgetText(), /超额后仍会调用顾问完成当前任务/)
    for (const [style, hint] of [['supervised', '每次文件修改前'], ['autonomous', '阶段内可继续编辑']]) {
      await js(`(() => {
        const select = document.querySelector('.advisor-budget select[name=style]');
        select.value = '${style}'; select.dispatchEvent(new Event('change', { bubbles: true }));
      })()`)
      await until(async () => (await budgetText()).includes(hint), style)
    }
    for (const [strategy, limit] of [['economy', '3 次或累计 15000 tokens'], ['strict', '15 次或累计 300000 tokens']]) {
      await js(`(() => {
        const select = document.querySelector('.advisor-budget select[name=strategy]');
        select.value = '${strategy}'; select.dispatchEvent(new Event('change', { bubbles: true }));
      })()`)
      await until(async () => (await budgetText()).includes(limit), strategy)
    }
    await setLimit('maxCalls', 50)
    await setLimit('maxTokens', 999)
    assert.equal(await js('document.querySelector(".advisor-limits button").disabled'), true)
    await setLimit('maxTokens', 1000)
    await advisorClick('.advisor-limits button')
    await until(async () => (await budgetText()).includes('50 次或累计 1000 tokens'), 'custom limits')
    await setLimit('maxCalls', 0)
    await setLimit('maxTokens', 0)
    await advisorClick('.advisor-limits button')
    await until(async () => (await budgetText()).includes('15 次或累计 300000 tokens'), 'reset limits')
    await advisorClick('.advisor-consent input')
    await until(() => js('document.querySelector(".advisor-consent input").checked'), 'explicit consent')
    await advisorClick('.advisor-mode[data-mode=on_demand]')
    await until(() => js(`${advisorBtn}.dataset.advisorMode === 'on_demand'`), 'on demand enabled')
    assert.equal(await js('document.querySelector(".advisor-consent input").checked'), true)
    await advisorClick('.advisor-override')
    await until(() => js(`${advisorBtn}.dataset.advisorMode === 'periodic'`), 'restored global settings')
    assert.equal(await js('document.querySelector(".advisor-consent input").checked'), false)
    await js(`document.querySelector('.advisor-pop').dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))`)
    await js(`window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))`)
    await until(() => js('!document.querySelector(".advisor-pop")'), 'advisor menu closed with Escape')

    // 8. Edit the model on an existing scheduled task, preserving its untouched custom schedule.
    await win.loadURL(`${origin}/?scheduled`)
    const editTask = 'document.querySelector(\'.sched-card button[title="编辑"]\')'
    const taskModel = `document.querySelector('.sched-form select[name="model"]')`
    await until(() => js(`Boolean(${editTask})`), 'scheduled task loaded')
    await js(`${editTask}.click()`)
    await until(() => js(`Boolean(${taskModel})`), 'model selector available in Edit')
    assert.equal(await js(`${taskModel}.value`), 'legacy-model', 'old model outside the catalog stays selected')
    assert.deepEqual(await js(`Array.from(${taskModel}.options).filter(o => o.textContent.includes('Shared')).map(o => o.value)`), ['first/shared', 'second/shared'])
    await js(`${taskModel}.value = 'second/shared'; ${taskModel}.dispatchEvent(new Event('change', { bubbles: true }))`)
    await js(`document.querySelector('.sched-form button[type=submit]').click()`)
    await until(() => js(`document.querySelector('.sched-card')?.textContent.includes('second/shared')`), 'card shows saved model')
    assert.deepEqual(schedulePatch, { model: 'second/shared' })
    await js(`${editTask}.click()`)
    await until(() => js(`${taskModel}?.value === 'second/shared'`), 'reopening Edit loads the saved model')
  } finally {
    if (!win.isDestroyed()) win.destroy()
  }
}

const timer = setTimeout(() => { console.error('PixPortUI fixture timed out'); app.exit(1) }, 22_000)
run().then(() => { clearTimeout(timer); console.log('PixPortUI fixture passed'); server.close(() => app.exit(0)) }, err => { clearTimeout(timer); console.error(err); app.exit(1) })
