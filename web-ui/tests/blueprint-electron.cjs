const assert = require('node:assert/strict')
const path = require('node:path')
const { app, BrowserWindow, protocol } = require('electron')
const mockHost = require('./context-hint-mock.cjs')

const profile = process.env.PIX_BLUEPRINT_FIXTURE
if (!profile) throw new Error('Run via blueprint.test.mjs')
for (const key of ['userData', 'sessionData', 'crashDumps']) app.setPath(key, profile)
app.commandLine.appendSwitch('disable-background-networking')
const scheme = 'pix-blueprint-test'
protocol.registerSchemesAsPrivileged([{ scheme, privileges: { standard: true, secure: true } }])

function fixture() {
  const initial = 'C:\\Project ID', other = 'D:\\Other'
  const projects = [
    { path: initial, folders: ['C:\\Work A'], main_folder: 'C:\\Work A', name: 'One', kind: 'project', sessions: [{ file: 'C:\\Chats\\one.jsonl', title: 'Original', timestamp: 1 }] },
    { path: other, name: 'Two', kind: 'project', sessions: [] },
  ]
  const batch = (id, cwd, goal) => ({ batchId: id, cwd, userGoal: goal, status: 'running', counts: {}, createdAt: 1 })
  const worker = (id, batchId, name, stage, taskKey, dependsOn) => ({ workerId: id, batchId, name, stage, taskKey, dependsOn,
    task: `Goal ${name}`, status: stage === 2 ? 'awaiting_answer' : 'running', phase: stage === 2 ? 'awaiting_answer' : 'running',
    needsHuman: stage === 2, attentionQuestion: 'Proceed with the second step?', turns: 1 })
  const batches = [batch('a', 'c:/work a', 'Goal A'), batch('b', other, 'Goal B')]
  const workers = [worker('a-1', 'a', 'Agent Alpha', 1, 'prep', []),
    worker('a-2', 'a', 'Agent Beta', 2, 'verify', ['prep']), worker('b-1', 'b', 'Agent Gamma', 1, 'new', [])]
  const original = window.fetch
  window.actions = []
  const drafts = new Map(), links = {}
  window.drafts = drafts
  window.schedules = []
  window.documentsSaved = []
  window.confirm = () => true
  let enabled = true
  window.fetch = async (input, init) => {
    const { pathname } = new URL(input, location.href)
    if (pathname === '/api/bootstrap') return Response.json({ version: 'test', active_project: initial, projects,
      plugins: [], models: [], blueprint_enabled: enabled, superagent_enabled: true })
    if (pathname === '/api/projects') return Response.json({ projects })
    if (pathname === '/api/superagent') return Response.json({ enabled: true, capacity: [1, 3], batches, workers })
    if (pathname === '/api/superagent/batches/chat/report') return Response.json({ text: 'All integration tests passed.' })
    if (pathname === '/api/superagent/workers/chat-1') return Response.json({ task: 'Failed check', toolCalls: [],
      changedFiles: [], writePaths: ['src/view.ts'], checks: [
        { command: 'npm test', exitCode: 0, state: 'observed', startedAt: 100 },
        { command: 'pytest', state: 'missing' }], result: 'Try again' })
    if (pathname === '/api/superagent/workers/a-2') return Response.json({ task: 'Goal Beta full', toolCalls: [], changedFiles: [], result: 'Result Beta' })
    if (pathname === '/api/native-market') return Response.json({ items: [{ id: 'pix-blueprint', title: '蓝图', source_type: 'pix-native', installed: enabled }] })
    if (pathname === '/api/plugins/inventory') return Response.json({ items: enabled ? [{
      id: 'pix-blueprint', key: 'market:pix-blueprint', runtime: 'market', name: '蓝图',
      source: 'pix-native', enabled, version: '1.0.0', state: 'enabled',
    }] : [] })
    if (init?.method === 'POST') {
      const data = JSON.parse(init.body || '{}')
      if (pathname === '/api/native-market/action') enabled = data.op === 'install'
      if (pathname === '/api/plugins/manage' && data.key === 'market:pix-blueprint' && data.op === 'uninstall') enabled = false
      if (pathname === '/api/blueprint/preview') return Response.json({ ok: true,
        history: data.chat.includeHistory ? 'Selected chat' : '', structure: data.chat.includeStructure ? 'src/demo.ts' : '',
        contextId: data.chat.includeHistory ? 'with-history' : 'without-history' })
      if (pathname.startsWith('/api/blueprint/templates/')) {
        const id = Number(data.id)
        const docs = window.documentsSaved
        const doc = docs[id]
        if (pathname.endsWith('/save')) {
          docs.push(data.document)
          return Response.json({ok:true, id:String(docs.length-1)})
        }
        if (pathname.endsWith('/get')) return Response.json({document: doc})
        if (pathname.endsWith('/list')) return Response.json({templates:docs.map((d,i) => ({
          id:String(i), title:d.title, taskCount:d.tasks.length, parameters:['模块'], updatedAt:100,
        }))})
        if (pathname.endsWith('/skills')) return Response.json(data.name ? {excerpt:'Check in isolation', truncated:true} : {skills:['fixture-skill']})
        if (pathname.endsWith('/render')) return Response.json({plan: {goal:doc.goal.replace('{{模块}}',data.values['模块']),
          maxParallel:doc.maxParallel, tasks:doc.tasks, workspace:'C:\\Work A'}})
      }
      if (pathname.startsWith('/api/blueprint/schedule/')) {
        if (pathname.endsWith('/create')) {
          const schedule = {...data, id:'booking', status:'pending'}
          window.schedules.push(schedule)
          return Response.json({ok:true, schedule})
        }
        if (pathname.endsWith('/cancel')) window.schedules = window.schedules.filter(s => s.id !== data.id)
        return Response.json({ok:true, schedules:window.schedules})
      }
      if (pathname.startsWith('/api/blueprint/drafts/')) {
        const old = drafts.get(data.id)
        if (pathname.endsWith('/list')) return Response.json({ drafts: [...drafts.values()].filter(d => d.project === data.project), links })
        if (pathname.endsWith('/conversation')) return Response.json({ ok: true, enabled: true,
          drafts: [...drafts.values()].filter(d => d.sessionFile === data.sessionFile),
          batches: batches.filter(b => links[b.batchId] === data.sessionFile).reverse().map(b => ({ ...b,
            ...(b.batchId === 'chat' && window.settled ? { finishedAt: 10, status: 'completed', counts: { done: 1 }, hasReport: true }
              : { counts: { done: 0, running: 1 } }), workerCount: 1 })) })
        if (pathname.endsWith('/get')) return Response.json({ ok: true, draft: old })
        if (data.id && (window.failSave || data.revision !== (old?.revision || 0))) return Response.json({ error: 'revision conflict' }, { status: 409 })
        if (pathname.endsWith('/save')) {
          const row = { ...data, revision: data.revision + 1, updatedAt: 1, taskCount: data.tasks.length }
          drafts.set(data.id, row)
          return Response.json({ ok: true, revision: row.revision })
        }
        if (data.id) drafts.delete(data.id)
        return Response.json({ ok: true })
      }
      if (pathname === '/api/blueprint/history') return Response.json({ goal: 'Copy original batch', workspace: 'C:\\Work A', tasks: [
        { taskKey: 'prep', name: 'Alpha', task: 'Full instruction, not a preview', stage: 1, writePaths: ['src/'], acceptance: ['npm test'] },
      ] })
      if (pathname.startsWith('/api/superagent/') || pathname.startsWith('/api/blueprint/')) window.actions.push([pathname, data])
      if (pathname === '/api/superagent/chat-1/retry') {
        batches.push(batch('retry-chat', 'C:\\Work A', 'Only failed node'))
        workers.push(worker('retry-1', 'retry-chat', 'Retry worker', 1, 'generated', []))
        return Response.json({ ok: true, batchId: 'retry-chat' })
      }
      if (pathname === '/api/superagent/dispatch' && data.reviewConflicts && data.goal === 'Overlap') {
        return Response.json({ok: true, review: {workspace: 'C:\\Work A', tasks: [
          {taskKey: 'api', task: 'server', name: 'API', writePaths: ['src']},
          {taskKey: 'ui', task: 'client', name: 'UI', writePaths: ['src/view.ts']},
        ], conflicts: [{leftKey: 'api', rightKey: 'ui', leftPath: 'src', rightPath: 'src/view.ts'}]}})
      }
      if (pathname === '/api/superagent/dispatch') return Response.json({ ok: true, batchId: 'a' })
      if (pathname === '/api/blueprint/plan' && data.adjustment) {
        if (data.adjustment === 'Wait') await new Promise(resolve => { window.finishPlan = resolve })
        if (data.adjustment === 'Moved') return Response.json({ workspace: other, tasks: data.tasks })
        return Response.json({ workspace: data.workspace, tasks: [
          { taskKey: 'prep', name: 'Prepare', stage: 1, task: 'Prepare fixtures', writePaths: [] },
          { ...data.tasks[0], task: 'Run checks', stage: 2, dependsOn: ['prep'], writePaths: ['tests/'],
            acceptance: ['npm test'], retryGuidance: 'Check the fixtures' },
        ] })
      }
      if (pathname === '/api/blueprint/plan') return Response.json({ ok: true, workspace: 'C:\\Work A', tasks: [
        { taskKey: 'generated', name: 'Draft Worker', task: 'Before edit', stage: 1, writePaths: [] },
      ] })
      if (pathname === '/api/blueprint/launch') {
        const source = drafts.get(data.requestId)
        if (!source || source.revision !== data.draftRevision) return Response.json({error: 'stale'}, {status: 409})
        if (source.goal === 'Chat draft') {
          links.chat = source.sessionFile; drafts.delete(data.requestId)
          batches.push({ ...batch('chat', source.workspace, source.goal), workerCount: 1,
            maxParallel: 2, reportedTokens: 134, reportingWorkers: 1 })
          workers.push({ ...worker('chat-1', 'chat', 'Chat worker', 1, 'generated', []), status: 'failed',
            error: 'Needs rework', usage: { input: 103, output: 31, totalTokens: 134 },
            elapsedSeconds: 72, verifiedCount: 0, requiredChecks: 2 })
          return Response.json({ ok: true, batchId: 'chat' })
        }
        links.c = source.sessionFile
        drafts.delete(data.requestId)
        batches.push(batch('c', 'C:\\Work A', 'Launched draft'))
        workers.push({ ...worker('c-1', 'c', 'Launched Worker', 1, 'generated', []), task: data.tasks[0].task })
        return Response.json({ ok: true, batchId: 'c' })
      }
      return Response.json({ ok: true })
    }
    return original(input, init)
  }
}

async function run() {
  const { outputFiles } = require('esbuild').buildSync({ entryPoints: ['src/main.tsx'], bundle: true,
    jsx: 'automatic', format: 'esm', outdir: profile, write: false })
  const host = { initial: { project: '__projectless__', sessionFile: '' }, other: { project: '', sessionFile: '' }, startedAt: 1 }
  protocol.handle(scheme, req => {
    const route = new URL(req.url).pathname
    if (route === '/') return new Response(`<!doctype html><meta charset="utf-8"><div id="root"></div>
      <link rel="stylesheet" href="/main.css"><script>(${mockHost})(${JSON.stringify(host)});(${fixture})()</script>
      <script type="module" src="/main.js"></script>`, { headers: { 'Content-Type': 'text/html',
        'Content-Security-Policy': "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:" } })
    const file = outputFiles.find(f => route === '/' + path.basename(f.path))
    return file ? new Response(file.contents, { headers: { 'Content-Type': route.endsWith('.css') ? 'text/css' : 'text/javascript' } })
      : new Response('', { status: 404 })
  })
  const win = new BrowserWindow({ width: 1100, height: 760, show: false, webPreferences: { sandbox: true, backgroundThrottling: false } })
  const js = source => win.webContents.executeJavaScript(source)
  const button = (label, scope = 'button') => `[...document.querySelectorAll(${JSON.stringify(scope)})].find(x => x.textContent.trim() === ${JSON.stringify(label)})`
  async function until(expr) {
    const end = Date.now() + 4000
    do {
      if (await js(expr)) return
      await new Promise(resolve => setTimeout(resolve, 25))
    } while (Date.now() < end)
    throw new Error(`Timed out waiting for ${expr}`)
  }
  const click = async expr => { await until(`!!(${expr}) && !(${expr}).disabled`); await js(`(${expr}).click(); true`) }
  const fill = (selector, value) => js(`{
    const input = document.querySelector(${JSON.stringify(selector)});
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(input), 'value').set.call(input, ${JSON.stringify(value)});
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }`)
  try {
    await win.loadURL(`${scheme}://renderer/`)
    assert.equal(await js(`!!${button('个人知识库')}`), false)
    assert.equal(await js(`!!${button('蓝图', '.sidebar-actions button')}`), false)
    await click(button('任务中心', '.sidebar-actions button'))
    await click(button('查看蓝图', '.sa2-batch-actions button'))
    await until(`document.querySelectorAll('.pix-blueprint-node').length === 2`)
    assert.equal(await js(`document.querySelectorAll('.pix-blueprint-edge').length`), 1)
    assert.equal(await js('actions.length'), 0, 'Opening Blueprint must not dispatch jobs')
    await click(`document.querySelectorAll('.pix-blueprint-node')[1]`)
    await until(`document.querySelector('dialog[open]')?.textContent.includes('Result Beta')`)
    await js(`{ const input = document.querySelector('.sa-followup-input'); Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input, 'Proceed'); input.dispatchEvent(new Event('input', { bubbles: true })); }`)
    await click(button('回复并继续'))
    await until('actions.length === 1')
    assert.deepEqual(await js('actions[0]'), ['/api/superagent/a-2/followup', { message: 'Proceed' }])
    await click(`document.querySelector('dialog[open] [aria-label="关闭"]')`)
    await click(button('新建任务', '.sa2-head button'))
    await fill('.sa2-form textarea', 'Draft goal')
    await click(button('先审核计划'))
    await until(`document.querySelector('.pix-blueprint-draft > label textarea')?.value === 'Draft goal'`)
    assert.equal(await js('actions.length'), 1)
    await click(button('帮我分工'))
    await until(`document.querySelector('.pix-blueprint-draft .pix-blueprint-node')?.textContent.includes('Draft Worker')`)
    assert.deepEqual(await js('actions.map(action => action[0])'), ['/api/superagent/a-2/followup', '/api/blueprint/plan'])
    await fill('.pix-blueprint-fields > label textarea', 'After edit')
    await click(button('添加节点'))
    await until(`document.querySelectorAll('.pix-blueprint-draft .pix-blueprint-node').length === 2`)
    await click(button('移除此节点'))
    await until(`document.querySelectorAll('.pix-blueprint-draft .pix-blueprint-node').length === 1`)
    await until(`[...drafts.values()][0]?.tasks[0]?.task === 'After edit'`)
    await fill('.pix-blueprint-fields > label textarea', 'Saved on close')
    await click(button('保存并关闭'))
    await click(button('继续编辑'))
    await until(`document.querySelector('.pix-blueprint-fields > label textarea')?.value === 'Saved on close'`)
    await click(button('添加节点'))
    await fill('.pix-blueprint-fields > label textarea', 'Obsolete work')
    await until(`[...drafts.values()][0]?.tasks[1]?.task === 'Obsolete work'`)
    const original = await js('[...drafts.values()][0].tasks')
    await click(button('用自然语言调整'))
    const instructions = '.pix-blueprint-adjust textarea'
    const launch = button('确认计划并执行')
    await fill(instructions, 'Wait')
    assert.equal(await js('actions.length'), 2, 'Typing instructions must not plan')
    await click(button('生成建议'))
    await until(`!!window.finishPlan && ${launch}.disabled`)
    await click(button('取消等待'))
    await fill(instructions, 'Moved')
    await click(button('生成建议'))
    await until(`document.querySelector('.pix-blueprint-adjust [role=alert]')?.textContent.includes('工作目录已变化')`)
    await js('finishPlan()') // The mock deliberately ignores abort and replies late.
    await until(`!${launch}.disabled`)
    assert.equal(await js(`!!${button('应用调整')}`), false)
    await fill(instructions, 'Replace obsolete node')
    await click(button('生成建议'))
    await until(`!!${button('应用调整')}`)
    assert.deepEqual(await js('actions.at(-1)'), ['/api/blueprint/plan', {
      project: 'C:\\Project ID', goal: 'Draft goal', workspace: 'C:\\Work A', tasks: original, adjustment: 'Replace obsolete node',
    }])
    const diff = await js(`document.querySelector('.pix-blueprint-diff').textContent`)
    for (const text of ['新增 · prep', '删除 · task-1', '修改 · generated', 'Obsolete work', 'Saved on close', 'Run checks',
      '阶段12', '依赖—prep', '写入范围只读tests/', '测试命令—npm test', '返工说明—Check the fixtures']) assert.ok(diff.includes(text), diff)
    assert.ok(await js(`${launch}.disabled && document.querySelector('.pix-blueprint-fields').disabled`))
    await click(button('放弃调整'))
    await until(`!${launch}.disabled`)
    assert.equal(await js(`document.querySelector('.pix-blueprint-fields > label textarea').value`), 'Obsolete work')
    assert.deepEqual(await js('[...drafts.values()][0].tasks'), original)
    await click(button('生成建议'))
    await click(button('应用调整'))
    await until(`[...drafts.values()][0]?.tasks[1]?.task === 'Run checks'`)
    assert.deepEqual(await js('[...drafts.values()][0].tasks[1].dependsOn'), ['prep'])
    const beforeLaunch = await js('actions.length')
    assert.deepEqual(await js('actions.slice(2).map(a => a[0])'), Array(4).fill('/api/blueprint/plan'), 'Adjusting must not dispatch')
    await js('window.failSave = true')
    await fill('.pix-blueprint-fields > label textarea', 'After edit')
    await click(button('确认计划并执行'))
    await until(`document.querySelector('dialog')?.textContent.includes('revision conflict')`)
    assert.equal(await js('actions.length'), beforeLaunch)
    await js('window.failSave = false')
    await click(button('确认计划并执行'))
    await until(`document.querySelector('.pix-blueprint-caption')?.textContent.includes('Launched draft')`)
    assert.equal(await js('actions.at(-1)[0]'), '/api/blueprint/launch')
    assert.equal(await js('actions.at(-1)[1].tasks[0].task'), 'After edit')
    assert.equal(await js('actions.at(-1)[1].tasks[1].task'), 'Run checks')
    await until('drafts.size === 0')
    await click(button('任务看板'))
    await click(button('执行蓝图'))
    await until(`document.querySelector('.pix-blueprint-caption')?.textContent.includes('Launched draft')`)
    await click(button('返回对话', '.pix-blueprint-caption button'))
    await until(`!document.querySelector('.sa2-root')`)
    await click(button('任务中心', '.sidebar-actions button'))
    await click(button('执行蓝图'))
    await click(button('复制为草案'))
    await until(`document.querySelector('.pix-blueprint-fields > label textarea')?.value === 'Full instruction, not a preview'`)
    await click(button('保存并关闭'))
    await until('drafts.size === 1')
    assert.deepEqual(await js('[...drafts.values()][0].tasks[0].acceptance'), ['npm test'])
    assert.equal(await js('actions.length'), beforeLaunch + 1, 'Copying must not plan or dispatch')
    await click(button('删除', '.pix-draft-row button'))
    await until('drafts.size === 0')
    await click(button('执行蓝图'))
    await js(`{ const select = document.querySelector('.pix-blueprint-controls select'); select.selectedIndex = 1; select.dispatchEvent(new Event('change', { bubbles: true })); }`)
    await until(`document.querySelector('.pix-blueprint-node')?.textContent.includes('Agent Gamma')`)
    assert.equal(await js(`document.querySelectorAll('.pix-blueprint-edge').length`), 0)
    await click(button('插件市场', '.sidebar-actions button'))
    await click(button('已安装 (1)', '.pix-market-nav button'))
    await click(button('停用', '.pix-market-card button'))
    await until(`!${button('停用', '.pix-market-card button')}`)
    await click(button('任务中心', '.sidebar-actions button'))
    await until(`!!document.querySelector('.sa2-head')`)
    assert.equal(await js(`!!${button('执行蓝图')}`), false)
    await click(button('新建任务', '.sa2-head button'))
    await until(`!!document.querySelector('.sa2-form')`)
    assert.equal(await js(`!!${button('先审核计划')}`), false)
    await fill('.sa2-form textarea', 'Direct')
    await click(button('直接派工'))
    await until(`actions.at(-1)?.[0] === '/api/superagent/dispatch'`)
    await click(button('插件市场', '.sidebar-actions button'))
    await click(button('原生与局域网', '.pix-market-nav button'))
    await click(button('订阅', '.pix-market-card button'))
    await click(button('打开蓝图'))
    await until(`!!document.querySelector('.pix-blueprint')`)
    await click(`document.querySelector('.sa2-head [aria-label="返回"]')`)
    await until(`!!document.querySelector('.composer-textarea [contenteditable=true]')`)
    await js(`taskFixture.receive({ type: 'connected', ok: true, running: false, view: 0,
      sessionFile: 'C:\\\\Chats\\\\one.jsonl', project: 'C:\\\\Project ID' })`)
    const compose = text => js(`{ const el = document.querySelector('.composer-textarea [contenteditable=true]');
      el.focus(); document.execCommand('selectAll'); document.execCommand('insertText', false, ${JSON.stringify(text)}) }`)
    const total = await js('actions.length')
    await compose('请协调前端、后端和回归测试')
    await click(`document.querySelector('.chat-bp-hint button')`)
    await until(`document.querySelector('.chat-bp-planner pre')?.textContent.includes('Selected chat')`)
    await click(button('取消', '.chat-bp-planner button'))
    assert.equal(await js('actions.length'), total)
    await click(`document.querySelector('[aria-label="添加与拓展"]')`)
    await click(`[...document.querySelectorAll('.pix-add-item')].find(el => el.textContent.includes('从对话生成蓝图'))`)
    await until(`document.querySelector('.chat-bp-planner textarea')?.value.includes('前端')`)
    await click(button('取消', '.chat-bp-planner button'))
    await compose('/blueprint')
    await until(`document.querySelector('.slash-item')?.textContent.includes('blueprint')`)
    win.webContents.sendInputEvent({type: 'keyDown', keyCode: 'Return'})
    await until(`document.querySelector('.chat-bp-planner textarea')?.value.includes('根据当前对话')`)
    await click(button('取消', '.chat-bp-planner button'))
    assert.equal(await js('actions.length'), total, 'Menu, slash preview and cancel stay local')
    await until(`!document.querySelector('dialog[open]')`)
    await compose('/蓝图 Chat draft')
    // execCommand writes the DOM before CodeMirror's observer notifies React.
    await js('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))')
    await until(`document.querySelector('.composer-textarea [contenteditable=true]')?.textContent === '/蓝图 Chat draft'`)
    await click(`document.querySelector('.composer-send-btn')`)
    await until(`document.querySelector('.chat-bp-planner textarea')?.value === 'Chat draft'`)
    await click(`document.querySelector('.chat-bp-planner input')`)
    await until(`document.querySelector('.chat-bp-planner pre')?.textContent === 'src/demo.ts'`)
    await click(button('生成草案'))
    await click(button('审核与调整'))
    assert.equal(await js('actions.length'), total + 1)
    assert.equal(await js('actions.at(-1)[1].contextId'), 'without-history')
    assert.equal(await js('actions.at(-1)[1].chat.includeHistory'), false)
    assert.equal(await js('taskFixture.sent.some(p => p.type === "prompt")'), false)
    await click(button('确认计划并执行'))
    await until(`document.querySelector('[data-batch=chat]')?.textContent.includes('运行中')`)
    await js('window.settled = true')
    await until(`document.querySelector('[data-batch=chat] .chat-bp-result')?.textContent.includes('integration tests passed')`)
    await click(`document.querySelector('[data-batch=chat] summary')`)
    await until(`document.querySelector('[data-batch=chat] pre')?.textContent.includes('integration tests passed')`)
    await click(button('查看执行蓝图', '[data-batch=chat] button'))
    await until(`document.querySelector('.pix-blueprint-caption')?.textContent.includes('Chat draft')`)
    await until(`document.querySelector('.pix-blueprint-caption')?.textContent.includes('并发上限 2')`)
    const node = await js(`document.querySelector('.pix-blueprint-node').textContent`)
    assert.match(node, /Needs rework.*1m 12s.*134 Token.*0\/2/)
    await click(`document.querySelector('.pix-blueprint-node')`)
    await until(`document.querySelector('.pix-worker-evidence')?.textContent.includes('npm test')`)
    const evidence = await js(`document.querySelector('.pix-worker-evidence').textContent`)
    assert.match(evidence, /输入 103.*输出 31.*src\/view.ts.*exit 0.*pytest.*尚无通过证据/)
    await click(button('仅重试此节点'))
    await until(`document.querySelector('.pix-blueprint-caption')?.textContent.includes('Only failed node')`)
    assert.equal(await js('actions.at(-1)[0]'), '/api/superagent/chat-1/retry')
    await click(button('新建任务', '.sa2-head button'))
    await fill('.sa2-form textarea', 'Overlap')
    await js(`{const s = document.querySelector('.pix-parallel-limit select'); s.value = '2'; s.dispatchEvent(new Event('change', {bubbles:true}))}`)
    await click(button('直接派工'))
    await until(`document.querySelector('.pix-write-warning')?.textContent.includes('src/view.ts')`)
    assert.equal(await js('actions.at(-1)[1].maxParallel'), 2)
    await click(button('改为串行'))
    await until(`!document.querySelector('.pix-write-warning')`)
    await click(button('保存并关闭'))
    await click(button('继续编辑'))
    await until(`document.querySelector('.pix-parallel-limit select')?.value === '1'`)
    assert.equal(await js('actions.at(-1)[0]'), '/api/superagent/dispatch', 'Conflict handling must not auto-launch')
    const beforeReuse = await js('actions.length')
    await fill('.pix-blueprint-draft > label textarea', 'Review {{模块}}')
    await until(`(${button('确认计划并执行')}).disabled`)
    await click(button('引用本地 Skill', 'summary'))
    await until(`document.querySelector('.pix-reuse select')?.options.length === 2`)
    await js(`{const s = document.querySelector('.pix-reuse select'); s.value = 'fixture-skill'; s.dispatchEvent(new Event('change', {bubbles:true}))}`)
    await click(button('插入当前任务'))
    await until(`document.querySelector('.pix-blueprint-fields > label textarea').value.includes('Check in isolation')`)
    await click(button('另存模板与单次预约', 'summary'))
    await fill('.pix-reuse input[maxlength="100"]', 'Reusable flow')
    await click(button('另存为模板'))
    await until(`documentsSaved.length === 1`)
    const doc = await js('documentsSaved[0]')
    assert.deepEqual(Object.keys(doc).sort(), ['format', 'goal', 'maxParallel', 'tasks', 'title'])
    assert.equal(doc.maxParallel, 1)
    assert.equal(doc.format, 'pix-blueprint/v1')
    await click(button('保存并关闭'))
    await click(button('模板'))
    await click(button('填写参数'))
    await fill('.pix-templates .pix-template-fields input', 'Gateway')
    await click(button('创建草案'))
    await until(`document.querySelector('.pix-blueprint-draft > label textarea')?.value === 'Review Gateway'`)
    await click(button('另存模板与单次预约', 'summary'))
    const date = new Date(Date.now() + 3600000)
    const at = new Date(+date - date.getTimezoneOffset() * 60000).toISOString().slice(0,16)
    await fill('.pix-reuse input[type=datetime-local]', at)
    await js('window.confirm = () => false; true')
    await click(button('授权预约一次'))
    assert.equal(await js('schedules.length'), 0)
    await js('window.confirm = () => true; true')
    await click(button('授权预约一次'))
    await until(`document.querySelector('.pix-schedules')?.textContent.includes('Review Gateway')`)
    assert.equal(await js('schedules[0].authorized && schedules[0].draftRevision === drafts.get(schedules[0].requestId).revision'), true)
    await click(button('取消预约'))
    await until(`!document.querySelector('.pix-schedules')`)
    assert.equal(await js('actions.length'), beforeReuse, 'Template reuse and reservation must not dispatch')
    console.log('Blueprint fixture passed')
  } finally { win.destroy() }
}

app.whenReady().then(run).then(() => app.exit(0), error => { console.error(error); app.exit(1) })
