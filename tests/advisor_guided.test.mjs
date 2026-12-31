import assert from 'node:assert/strict'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test, after } from 'node:test'

const home = mkdtempSync(join(tmpdir(), 'pix-guided-'))
after(() => rmSync(home, { recursive: true, force: true }))
const file = join(home, 'chat.jsonl')
const config = join(home, 'config.json')
Object.assign(process.env, { PIX_CONFIG_FILE: config, PIX_ADVISOR_PROJECT: 'repo',
  PI_AUTH_FILE: join(home, 'auth.json'), PI_MODELS_FILE: join(home, 'models.json'), CODEX_AUTH_FILE: join(home, 'other.json') })
const { default: install } = await import('../assets/extensions/advisor.mjs')
const step = { title: 'Check tests', accept: 'All requested checks pass' }
const lead = { provider: 'p', id: 'lead', maxTokens: 4096 }
const decide = (decision, instruction = 'next', plan = [step]) => JSON.stringify({ decision, instruction, plan })
const configure = (advisor, advisorSessions) => writeFileSync(config, JSON.stringify({ advisor, advisorSessions }))
const chat = text => ({ role: 'assistant', stopReason: 'stop', content: [{ type: 'text', text }] })

function fixture(settings = {}, responses = [], extras = []) {
  configure({ mode: 'guided', ...settings })
  const hooks = {}, tools = {}, requests = [], entries = [], messages = []
  let active = ['read', 'write', 'pix_update_plan', 'subagent_run', ...extras]
  const ctx = { sessionManager: { getSessionFile: () => file, buildSessionProjection: () => ({ messages }) },
    model: { provider: 'p', id: 'executor' }, modelRegistry: {
      getAvailable: () => [lead],
      complete: async (model, context, options) => {
        requests.push({ model, context, options, prompt: context.messages[0].content[0].text })
        const r = responses.shift()
        if (typeof r === 'function') return r(options)
        return { content: r || '', usage: { input: 33, output: 11, cost: { total: 0.002 } }, stopReason: 'stop' }
      },
    } }
  install({ on: (k, fn) => { hooks[k] = fn }, registerTool: t => { tools[t.name] = t },
    appendEntry: (key, data) => entries.push({ key, ...data }),
    getActiveTools: () => active, setActiveTools: names => { active = names } })
  hooks.session_start({}, ctx)
  const message = m => hooks.message_end({ message: m }, ctx)
  const start = async (prompt = 'Check task') => {
    const result = await hooks.before_agent_start({ messageType: 'user', prompt }, ctx)
    await message({ role: 'user', content: prompt })
    if (result) await message({ role: 'custom', ...result.message })
    return result?.message.content
  }
  const tool = (toolName, input = {}, parentToolCallId) => hooks.tool_call({ toolName, input, parentToolCallId }, ctx)
  const fact = (toolName, result, isError = false, input = {}, details) =>
    hooks.tool_result({ toolName, input, content: [{ type: 'text', text: result }], isError, details }, ctx)
  const turn = (...names) => hooks.turn_end({ context: { canContinue: false }, toolResults: names.map(toolName => ({ toolName })) }, ctx)
  const checkpoint = id => tools.advisor_checkpoint.execute('check', { id, milestone: 'done' }, null, null, ctx)
  return { ctx, hooks, start, tool, fact, turn, message, checkpoint, requests, entries, messages, active: () => active }
}

test('plan before work, investigate first, block delegation, verify milestones and correct a draft before delivery', async () => {
  const f = fixture({}, [decide('investigate', 'inspect code', [step, step]), decide('execute'), decide('execute'),
    decide('correct', 'Fix the test claim'), decide('approve')])
  assert.match(await f.start(), /inspect code/)
  assert.deepEqual(f.active(), ['read', 'write', 'advisor_checkpoint'])
  assert.equal((await f.tool('write')).block, true)
  assert.equal((await f.tool('subagent_run', {}, 'nested')).block, true)
  assert.equal(f.requests.length, 1)
  assert.equal(await f.tool('read'), undefined)
  f.fact('read', 'example')
  assert.equal(await f.tool('edit', { path: 'demo.py' }), undefined)
  assert.match(f.requests[1].prompt, /demo.py/)
  assert.equal((await f.checkpoint('M2')).details.checkpoint, false)
  assert.equal((await f.checkpoint('M1')).details.checkpoint, true)
  assert.equal((await f.checkpoint('M1')).details.checkpoint, false)
  assert.equal(f.requests.length, 3)
  await f.turn('advisor_checkpoint')
  assert.doesNotMatch((await f.message(chat('erroneous'))).message.content[0].text, /erroneous/)
  assert.match((await f.turn()).entries[0].content, /Fix the test claim/)
  assert.equal(await f.message(chat('correct answer')), undefined)
  const { guided } = f.entries.at(-1)
  assert.equal(guided.status, 'approved')
  assert.ok(guided.steps.every(s => s.status === 'completed'))
  assert.equal(guided.corrections, 1)
  assert.equal(guided.tokens, 220)
  assert.equal(f.requests.every(r => !r.context.tools), true)
  assert.equal(f.entries[0].cost, 0.002)
})

test('long log tail and exit status survive two failures, without secrets or repeated drift reviews', async () => {
  const f = fixture({}, [decide('execute'), decide('correct', 'Check fixture')])
  const secret = 'sk-' + 'f'.repeat(35)
  await f.start(`Never share ${secret}`)
  for (let i = 0; i < 2; i++) {
    f.fact('bash', `start ${secret} ${'.'.repeat(12000)} 3 failed`, false, { command: 'npm test' }, { exitCode: 2 })
    await f.turn('bash')
  }
  await f.turn('read')
  assert.equal(f.requests.length, 2)
  assert.ok(f.requests.every(r => !r.prompt.includes(secret)))
  const result = JSON.parse(f.requests[1].prompt).observedTools[0]
  assert.equal(result.exit, 2)
  assert.match(result.result, /3 failed/)
  assert.equal(f.entries.at(-1).guided.corrections, 1)
})

test('soft call and token budgets never block preflight, milestones, correction or acceptance', async () => {
  for (const settings of [{ maxCalls: 1 }, { maxTokens: 44 }, { maxCalls: 2, maxTokens: 1 }]) {
    const f = fixture(settings, [decide('execute', 'inspect', [step, step]), decide('execute'),
      decide('execute'), decide('correct', 'fix claim'), decide('approve')])
    await f.start()
    assert.equal(await f.tool('write', { path: 'demo.py' }), undefined)
    f.fact('write', 'saved', false, { path: 'demo.py' })
    assert.equal((await f.checkpoint('M1')).details.checkpoint, true)
    await f.turn('advisor_checkpoint')
    assert.ok((await f.message(chat('draft'))).message.pixGuidedInterim)
    assert.equal((await f.turn()).continue, true)
    assert.equal(await f.message(chat('fixed')), undefined)
    assert.equal(f.entries.at(-1).guided.status, 'approved')
    assert.equal(f.entries.at(-1).guided.tokens, 220)
    assert.equal(f.requests.length, 5)
    assert.ok(f.requests.every(r => r.options.maxTokens === 1500))
    assert.ok(f.requests.every(r => !r.prompt.includes('callsRemainingIncludingThis')))
  }
})

test('timeout is specific and the next prompt has a fresh plan, no stale stop or usage', async () => {
  const f = fixture({ maxCalls: 1 }, [decide('execute'), () => { throw new DOMException('timed out', 'TimeoutError') },
    decide('execute', 'fresh plan'), decide('approve')])
  await f.start()
  const id = f.entries.at(-1).guided.taskId
  const timeout = await f.message(chat('draft'))
  assert.match(timeout.message.content[0].text, /超时/)
  assert.equal(f.entries.at(-1).kind, 'guided_timeout')
  f.messages.push(timeout.message)
  f.hooks.agent_settled()
  assert.match(await f.start('new question'), /fresh plan/)
  assert.notEqual(f.entries.at(-1).guided.taskId, id)
  assert.equal(f.entries.at(-1).guided.calls, 1)
  assert.doesNotMatch(f.requests[2].prompt, /超时/)
  assert.equal(await f.message(chat('new answer')), undefined)
  assert.equal(f.entries.at(-1).guided.status, 'approved')
})

test('queued follow-up after timeout resets the failed guidance without a separate agent_start', async () => {
  const f = fixture({}, [() => ({ stopReason: 'error', errorMessage: 'provider request timed out' }),
    decide('execute', 'next task'), decide('approve')])
  await f.start()
  assert.equal(f.entries.at(-1).kind, 'guided_timeout')
  await f.message({ role: 'user', content: 'retry in same chat' })
  f.hooks.message_start({ message: { role: 'assistant' } })
  assert.equal(f.entries.at(-1).kind, 'guided_kickoff')
  assert.equal(f.entries.at(-1).guided.calls, 1)
  assert.equal(await f.message(chat('ok')), undefined)
  assert.equal(f.entries.at(-1).guided.status, 'approved')
})

test('editing a reminder mid-run does not invalidate approval', async () => {
  const f = fixture({}, [decide('execute'), () => {
    configure({ mode: 'guided', strategy: 'economy', maxCalls: 1 })
    return { content: decide('execute') }
  }, decide('approve')])
  await f.start()
  assert.equal(await f.tool('write'), undefined)
  assert.equal(await f.message(chat('done')), undefined)
  assert.equal(f.entries.at(-1).guided.status, 'approved')
})

test('an output length stop requests a shorter answer, without repeating an operation', async () => {
  const f = fixture({ maxCalls: 1 }, [decide('execute'), decide('approve')])
  await f.start()
  assert.equal((await f.message({ ...chat('incomple'), stopReason: 'length' })).message.pixGuidedInterim, true)
  assert.match((await f.turn()).entries[0].content, /shorter/)
  assert.equal(await f.message(chat('brief')), undefined)
  assert.equal(f.entries.at(-1).guided.status, 'approved')
})

test('no-progress correction does not spend indefinitely or deliver a rejected draft', async () => {
  const f = fixture({ maxCalls: 1 }, [decide('execute'), decide('correct'), decide('correct')])
  await f.start()
  await f.message(chat('wrong'))
  assert.equal((await f.turn()).continue, true)
  const stopped = await f.message(chat('wrong'))
  assert.doesNotMatch(stopped.message.content[0].text, /wrong/)
  assert.equal(f.entries.at(-1).guided.status, 'unverified')
  assert.equal(await f.turn(), undefined)
})

test('non-timeout review failure keeps a completed answer without claiming approval', async () => {
  const f = fixture({}, [decide('execute'), 'not a decision'])
  await f.start()
  const result = await f.message(chat('verified test result'))
  assert.equal(result, undefined)
  assert.equal(f.entries.at(-1).guided.status, 'unverified')
  assert.match(f.entries.at(-1).text, /未核验/)
})

test('missing consent, malformed output and aborted requests never authorize a write', async () => {
  const f = fixture({ provider: 'external', model: 'lead' })
  f.ctx.modelRegistry.getAvailable = () => [{ ...lead, provider: 'external' }]
  assert.match(await f.start(), /未授权/)
  assert.equal(f.requests.length, 0)
  assert.equal((await f.tool('edit')).block, true)
  for (const [settings, response] of [[{}, 'not json'], [{}, decide('approve')],
    [{}, () => ({ stopReason: 'aborted' })], [{}, () => ({ stopReason: 'length', content: decide('execute') })]]) {
    const x = fixture(settings, [response])
    await x.start()
    assert.ok(['paused', 'unverified'].includes(x.entries.at(-1).guided.status))
    assert.equal((await x.tool('bash')).block, true)
    assert.equal((await x.tool('write')).block, true)
    if (x.entries.at(-1).guided.status === 'paused') {
      assert.match((await x.message(chat('done'))).message.content[0].text, /暂停/)
    } else {
      assert.equal(await x.tool('read'), undefined)
      assert.equal(await x.message(chat('read-only answer')), undefined)
    }
    assert.equal(x.requests.length, 1)
  }
})

test('chat overrides project, follows live consent, restores executor tools and ignores stale decisions', async () => {
  const f = fixture({}, [decide('execute'), () => {
    configure({ mode: 'off' })
    return { content: decide('execute'), stopReason: 'stop' }
  }])
  f.ctx.modelRegistry.getAvailable = () => [{ ...lead, provider: 'external' }]
  configure({ mode: 'off' }, { [process.platform === 'win32' ? file.toLowerCase() : file]: {
    mode: 'guided', strategy: 'economy', allowCrossProvider: true } })
  await f.start()
  assert.equal(f.requests[0].options.maxTokens, 800)
  assert.equal((await f.tool('write')).block, true)
  assert.equal(f.entries.at(-1).guided.status, 'paused')
  await f.start()
  assert.deepEqual(f.active(), ['read', 'write', 'pix_update_plan', 'subagent_run'])
  assert.equal(await f.tool('write'), undefined)
  assert.equal(f.requests.length, 2)
})

test('nested tool calls and destructive operations cannot bypass a new preflight', async () => {
  const f = fixture({}, [decide('execute'), decide('execute'), decide('pause', 'confirm with user')])
  await f.start()
  assert.equal(await f.tool('codemode'), undefined)
  assert.equal(await f.tool('bash', { command: 'npm test' }, 'outer'), undefined)
  assert.equal((await f.tool('mcp__demo_delete', {}, 'outer')).block, true)
  assert.equal(f.requests.length, 3)
  assert.equal(f.entries.at(-1).guided.status, 'paused')
})

test('shared plan survives context replacement and cannot leak into a later ordinary task', async () => {
  const f = fixture({}, [decide('execute', 'one-task-only')])
  await f.start()
  const current = f.hooks.context({ messages: [] }).messages
  assert.match(current[0].content, /one-task-only/)
  configure({ mode: 'off' })
  await f.start()
  assert.deepEqual(f.hooks.context({ messages: current }).messages, [])
})

const autonomous = { style: 'autonomous', maxTokens: 1, maxCalls: 1 }
const promptAt = (f, i) => JSON.parse(f.requests.at(i).prompt)

test('real tool inventory, separate search consent, selective scope, no grant across milestones', async () => {
  const grant = JSON.stringify({ decision: 'execute', instruction: 'implement', scope: ['b.js', 'unseen.js'] })
  const f = fixture(autonomous, [decide('investigate', 'locate input', [step, step]), decide('execute'),
    grant, decide('execute'), decide('pause')], ['bash', 'edit', 'codemode'])
  await f.start()
  const caps = promptAt(f, 0).capabilities
  assert.ok(caps.direct.includes('bash') && !caps.direct.includes('grep') && !caps.direct.includes('subagent_run'))
  assert.equal((await f.tool('bash', { command: 'find . -delete' })).block, true)
  assert.equal((await f.tool('bash', { command: 'rg ok; echo change > x' })).block, true)
  const input = { command: 'rg -n Popup src' }
  assert.equal(await f.tool('bash', input, 'nested'), undefined)
  assert.equal(promptAt(f, 1).inspectionOnly, true)
  f.fact('bash', 'Popup', false, input)
  f.fact('read', 'Popup', false, { path: 'b.js' })
  assert.equal(await f.tool('edit', { path: 'a.js' }), undefined)
  assert.equal(await f.tool('edit', { path: 'b.js' }, 'nested'), undefined)
  assert.equal(await f.tool('edit', { path: 'a.js' }), undefined)
  assert.equal(f.requests.length, 3)
  const interim = await f.message(chat('first stage done'))
  assert.ok(interim.message.pixGuidedInterim)
  assert.equal(f.entries.at(-1).guided.checkpoints, 1)
  assert.equal(promptAt(f, 3).kind, 'checkpoint')
  assert.equal(promptAt(f, 3).reportOrDraft, 'first stage done')
  assert.match((await f.turn()).entries[0].content, /M2/)
  assert.equal((await f.tool('edit', { path: 'a.js' })).block, true)
  assert.equal(f.entries.at(-1).guided.status, 'paused')
})

test('supervised rechecks each edit, autonomous never grants unseen paths or arbitrary shell', async () => {
  for (const [style, tool, input] of [['supervised', 'edit', { path: 'a' }], ['autonomous', 'write', { path: 'b' }],
    ['autonomous', 'write', { path: 'a' }],
    ['autonomous', 'bash', { command: 'npm test' }], ['autonomous', 'mcp__demo_delete', {}]]) {
    const f = fixture({ style }, [decide('execute'), JSON.stringify({ decision: 'execute', instruction: 'ok', scope: ['b'] }), decide('pause')])
    await f.start()
    await f.tool('edit', { path: 'a' })
    assert.equal((await f.tool(tool, input, 'nested')).block, true)
    assert.equal(f.requests.length, 3)
  }
})

test('clipped evidence is supplemented, confirmed facts survive eviction; repeated investigation redirects once', async () => {
  const check = JSON.stringify({ decision: 'investigate', instruction: 'missing rect', confirmed: ['drag works'] })
  const f = fixture(autonomous, [decide('execute', 'check', [step, step]), check, check,
    decide('execute', 'advance'), decide('approve')])
  await f.start()
  f.fact('read', 'a'.repeat(1700) + 'RECT_RETURN' + 'b'.repeat(1700), false, { path: 'view.cs', offset: 100 })
  await f.checkpoint('M1')
  for (let i = 0; i < 30; i++) f.fact('read', `other ${i}`)
  await f.message(chat('here is my report'))
  assert.ok(promptAt(f, 3).recovery)
  assert.equal(promptAt(f, 3).priorNotes[0].text, 'drag works')
  assert.match(promptAt(f, 3).omittedReadExcerpts[0].excerpt, /RECT_RETURN/)
  assert.equal(f.entries.at(-1).guided.redirects, 1)
  assert.equal(f.entries.at(-1).guided.steps[0].status, 'completed')
  await f.turn()
  assert.equal(await f.message(chat('done')), undefined)
  assert.equal(f.entries.at(-1).guided.status, 'approved')
})

test('only an interactive choice can transfer execution; next queued user requires new approval', async () => {
  const same = decide('investigate', 'recheck')
  for (const choice of [3, 0, -1]) {
    const f = fixture(autonomous, [decide('execute', 'check', [step, step]), same, same, same,
      decide('execute'), decide('pause', 'no')])
    let prompts = 0
    f.ctx.ui = { select: async (title, options) => { prompts++; assert.match(title, /M1/); return options[choice] } }
    await f.start()
    await f.checkpoint('M1')
    await f.message(chat('checked'))
    assert.equal(prompts, 1)
    if (choice !== 3) {
      assert.equal((await f.tool('write')).block, true)
      assert.equal(f.entries.at(-1).guided.status, choice === 0 ? 'paused' : 'unverified')
      continue
    }
    assert.equal(f.entries.at(-1).guided.status, 'handoff')
    assert.equal((await f.turn()).continue, true)
    assert.equal(await f.tool('write'), undefined)
    assert.equal((await f.tool('subagent_run')).block, true)
    assert.equal(await f.message(chat('independent answer')), undefined)
    assert.equal(f.entries.at(-1).guided.status, 'independent')
    assert.equal(f.requests.length, 4)
    await f.message({ role: 'user', content: 'next' })
    f.hooks.message_start({ message: { role: 'assistant' } })
    assert.equal((await f.tool('write')).block, true)
    assert.equal(f.entries.at(-1).guided.status, 'paused')
    assert.equal(prompts, 1)
  }
})

test('review retry uses the same proposal, replan does not replay it; stale consent never authorizes', async () => {
  for (const choice of [1, 2, 3]) {
    const f = fixture(autonomous, [decide('execute'), 'broken', decide('execute', 'new plan'), decide('pause')])
    f.ctx.ui = { select: async (_, options) => {
      if (choice === 3) configure({ mode: 'off' })
      return options[choice]
    } }
    await f.start()
    const result = await f.tool('write', { path: 'target' })
    if (choice === 1) {
      assert.equal(result, undefined)
      assert.equal(promptAt(f, 2).reportOrDraft, promptAt(f, 1).reportOrDraft)
    } else {
      assert.equal(result.block, true)
      if (choice === 2) assert.equal(promptAt(f, 2).kind, 'kickoff')
      assert.equal((await f.tool('write', { path: 'target' })).block, true)
      assert.equal(f.entries.at(-1).guided.status, 'paused')
    }
  }
})

test('repeated identical reads trigger redirection and then stop without interactive consent', async () => {
  const f = fixture(autonomous, [decide('execute'), decide('investigate', 'look elsewhere')])
  await f.start()
  for (let i = 0; i < 6; i++) {
    f.fact('read', 'same', false, { path: 'view.cs' })
    await f.turn('read')
  }
  assert.equal(f.requests.length, 2)
  assert.equal(f.entries.at(-1).guided.status, 'unverified')
  assert.equal((await f.tool('write')).block, true)
})

test('alternating reads and repeated failed tools cannot consume unbounded drift reviews', async () => {
  for (const reads of [true, false]) {
    const f = fixture(autonomous, Array(5).fill(decide('execute')))
    await f.start()
    for (let i = 0; i < (reads ? 10 : 6); i++) {
      if (reads) f.fact('read', 'same', false, { path: String(i % 2) })
      else f.fact('bash', 'failed', true, { command: 'test' })
      await f.turn()
    }
    assert.ok(f.requests.length <= 3)
    assert.equal(f.entries.at(-1).guided.status, 'unverified')
  }
})

test('old periodic checkpoint can retry after failure without a second periodic consultation', async () => {
  const f = fixture({ mode: 'periodic', interval: 2 }, ['initial', '', 'NO_CONCERNS', 'routine'])
  await f.start()
  await f.turn('read')
  assert.ok((await f.checkpoint('M1')).details.error)
  await f.turn('advisor_checkpoint')
  assert.equal(f.requests.length, 2)
  assert.equal((await f.checkpoint('M1')).details.noConcerns, true)
  assert.equal((await f.checkpoint('M1')).details.duplicate, true)
  await f.turn('advisor_adopted')
  assert.equal(f.requests.length, 3)
  await f.turn('read')
  assert.equal(f.requests.length, 4)
  configure({ mode: 'off' })
  await f.start()
  assert.ok(!f.active().some(n => n.startsWith('advisor')))
})
