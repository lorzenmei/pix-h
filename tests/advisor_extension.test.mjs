import assert from 'node:assert/strict'
import { mkdtempSync, rmSync, utimesSync, writeFileSync } from 'node:fs'
import { registerHooks } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
import { test } from 'node:test'

const profile = mkdtempSync(join(tmpdir(), 'pix-advisor-test-'))
const configFile = join(profile, 'config.json')
process.env.PIX_CONFIG_FILE = configFile
process.env.PIX_ADVISOR_PROJECT = 'A'
writeFileSync(configFile, JSON.stringify({ advisor: { mode: 'off' } }))

// Pi maps these imports to its own modules at runtime; provide the same two
// helpers for a plain Node test of the extension's state machine.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === '@earendil-works/pi-coding-agent') {
      return {
        url: 'data:text/javascript,' + encodeURIComponent(
          'export const convertToLlm = messages => messages;' +
          'export const serializeConversation = messages => JSON.stringify(messages);'),
        shortCircuit: true,
      }
    }
    return nextResolve(specifier, context)
  },
})

const { default: installAdvisor } = await import(pathToFileURL(join(process.cwd(), 'assets/extensions/advisor.mjs')).href)

function fixture() {
  const handlers = new Map()
  const entries = []
  const usage = []
  const tools = {}
  let active = ['read', 'bash']
  const pi = {
    on(name, handler) { handlers.set(name, handler) },
    registerTool(tool) { tools[tool.name] = tool; pi.tool = tool },
    getActiveTools: () => active.slice(),
    setActiveTools(names) { active = [...names] },
    appendEntry(type, data) { entries.push({ type, data }) },
    appendUsage(record) { usage.push(record) },
  }
  const models = [
    { provider: 'p', id: 'main', name: 'Main', input: ['text'], contextWindow: 100_000 },
    { provider: 'p', id: 'gpt-5.2', name: 'Flagship', input: ['text'], contextWindow: 200_000, reasoning: true, maxTokens: 4096 },
  ]
  const calls = []
  let reply = '请先核对认证边界，再继续改登录流程。'
  const ctx = {
    model: models[0],
    modelRegistry: {
      getAvailable: () => models,
      async complete(model, context, options) {
        calls.push({ model, context, options })
        return { content: [{ type: 'text', text: reply }], usage: { input: 10, output: 5 }, stopReason: 'stop' }
      },
    },
    sessionManager: {
      buildSessionContext: () => ({ messages: [
        { role: 'user', content: 'Refactor login' },
        { role: 'assistant', content: 'Changed the endpoint' },
      ] }),
    },
  }
  return { pi, handlers, entries, usage, calls, ctx, tools, setReply: text => { reply = text }, active: () => active }
}

function setAdvisor(value, stamp) {
  writeFileSync(configFile, JSON.stringify({ advisor: value }))
  const now = new Date(2026, 0, 1, 0, 0, stamp)
  utimesSync(configFile, now, now)
}

test.after(() => rmSync(profile, { recursive: true, force: true }))

test('on-demand registers a no-argument advisor tool and injects read-only advice', async () => {
  setAdvisor({ mode: 'on_demand', provider: 'p', model: 'gpt-5.2' }, 1)
  const f = fixture()
  installAdvisor(f.pi)
  await f.handlers.get('session_start')({}, f.ctx)
  assert.ok(f.active().includes('advisor'))
  assert.deepEqual(f.tools.advisor.parameters, { type: 'object', properties: {}, additionalProperties: false })
  const result = await f.tools.advisor.execute('call-1', {}, undefined, undefined, f.ctx)
  assert.match(result.content[0].text, /认证边界/)
  const usage = f.entries.find(entry => entry.type === 'pix-advisor-usage')
  assert.deepEqual([usage.data.model, usage.data.tokens], ['p/gpt-5.2', 15])
  assert.equal(f.calls.length, 1)
  assert.equal(f.calls[0].model.id, 'gpt-5.2')
  assert.equal(f.calls[0].context.tools, undefined, 'advisor must never receive tools')
  assert.equal(f.calls[0].context.messages.at(-1).role, 'user')
  assert.match(f.calls[0].context.messages.at(-1).content[0].text, /transcript/i)
})

test('on-demand performs one initial overview after the first tool turn', async () => {
  setAdvisor({ mode: 'on_demand', provider: 'p', model: 'gpt-5.2' }, 2)
  const f = fixture()
  installAdvisor(f.pi)
  await f.handlers.get('session_start')({}, f.ctx)
  await f.handlers.get('before_agent_start')({ messageType: 'user' }, f.ctx)
  const first = await f.handlers.get('turn_end')({ toolResults: [{}], entries: [] }, f.ctx)
  assert.equal(first.continue, true)
  assert.match(first.entries.at(-1).content, /认证边界/)
  assert.equal(f.calls.length, 1)
  assert.ok(f.entries.some(entry => entry.type === 'pix-advisor' && entry.data.kind === 'initial'))
  const second = await f.handlers.get('turn_end')({ toolResults: [{}], entries: [] }, f.ctx)
  assert.equal(second, undefined, 'initial overview is once per user turn')
  assert.equal(f.calls.length, 1)
  await f.handlers.get('before_agent_start')({ messageType: 'user' }, f.ctx)
  const third = await f.handlers.get('turn_end')({ toolResults: [{}], entries: [] }, f.ctx)
  assert.equal(third.continue, true, 'a new user turn gets a new initial overview')
  assert.equal(f.calls.length, 2)
})

test('periodic mode hides the tool, counts one step per assistant turn, and reviews at the interval', async () => {
  setAdvisor({ mode: 'periodic', provider: 'p', model: 'gpt-5.2', interval: 2 }, 2)
  const f = fixture()
  installAdvisor(f.pi)
  await f.handlers.get('session_start')({}, f.ctx)
  assert.equal(f.active().includes('advisor'), false)
  assert.ok(f.active().includes('advisor_checkpoint'))
  await f.handlers.get('before_agent_start')({ messageType: 'user' }, f.ctx)
  const first = await f.handlers.get('turn_end')({ toolResults: [{}], entries: [] }, f.ctx)
  assert.equal(first.continue, true, 'periodic mode starts with a task-plan overview')
  assert.match(first.entries.at(-1).content, /advisor_checkpoint/)
  assert.equal(f.calls.length, 1)
  assert.ok(f.entries.some(entry => entry.type === 'pix-advisor' && entry.data.kind === 'periodic_initial'))
  const second = await f.handlers.get('turn_end')({ toolResults: [{}, {}], entries: [] }, f.ctx)
  assert.equal(f.calls.length, 2, 'parallel tool results still count as one step')
  assert.equal(second.continue, true)
  assert.equal(second.entries[0].type, 'custom_message')
  assert.equal(second.entries[0].display, false)
  assert.ok(f.entries.some(entry => entry.type === 'pix-advisor-usage' && entry.data.tokens === 15))
  assert.equal(f.entries.at(-1).type, 'pix-advisor')
  assert.equal(f.usage.at(-1).kind, 'advisor')

  const checkpoint = await f.tools.advisor_checkpoint.execute(
    'cp-1', { id: 'M1', milestone: '完成登录接口' }, undefined, undefined, f.ctx)
  assert.equal(checkpoint.details.checkpoint, true)
  assert.equal(checkpoint.details.milestone, '完成登录接口')
  assert.equal(f.calls.length, 3)
  const duplicate = await f.tools.advisor_checkpoint.execute(
    'cp-2', { id: 'M1', milestone: '登录接口已完成（换个描述）' }, undefined, undefined, f.ctx)
  assert.equal(duplicate.details.duplicate, true)
  assert.equal(f.calls.length, 3, 'the same plan node is verified only once')
})

for (const [mode, stamp] of [['on_demand', 10], ['periodic', 11]]) {
  test(`${mode}: plan-only rounds do not trigger automatic reviews or advance cadence`, async () => {
    setAdvisor({ mode, provider: 'p', model: 'gpt-5.2', interval: 3 }, stamp)
    const f = fixture()
    installAdvisor(f.pi)
    await f.handlers.get('session_start')({}, f.ctx)
    const plan = { role: 'toolResult', toolName: 'pix_update_plan' }
    const read = { role: 'toolResult', toolName: 'read' }
    const turn = (...toolResults) => f.handlers.get('turn_end')({ toolResults, entries: [] }, f.ctx)
    assert.equal(await turn(plan), undefined)
    assert.equal(await turn(plan, { ...plan, isError: true }), undefined)
    assert.equal(f.calls.length, 0)
    assert.equal((await turn(plan, read)).continue, true, 'a mixed round triggers the initial review')
    assert.equal(f.calls.length, 1)
    assert.equal(await turn(plan), undefined)
    assert.equal(await turn(read), undefined, 'only the second substantive round')
    assert.equal(f.calls.length, 1)
    const third = await turn(plan, read)
    assert.equal(third?.continue, mode === 'periodic' ? true : undefined)
    assert.equal(f.calls.length, mode === 'periodic' ? 2 : 1)
  })
}

test('does not run a post-summary review after the main model settles', async () => {
  setAdvisor({ mode: 'periodic', provider: 'p', model: 'gpt-5.2', interval: 10 }, 3)
  const f = fixture()
  installAdvisor(f.pi)
  await f.handlers.get('session_start')({}, f.ctx)
  await f.handlers.get('before_agent_start')({ messageType: 'user' }, f.ctx)
  assert.equal(f.handlers.has('agent_before_settle'), false,
    'advisor must intervene inside execution, never after the final summary')
})

test('adoption is recorded through a structured tool, never through assistant text markers', async () => {
  setAdvisor({ mode: 'on_demand', provider: 'p', model: 'gpt-5.2' }, 6)
  const f = fixture()
  installAdvisor(f.pi)
  await f.handlers.get('session_start')({}, f.ctx)
  assert.ok(f.tools.advisor)
  assert.ok(f.tools.advisor_adopted)
  assert.equal(f.tools.advisor.promptGuidelines.some(line => line.includes('ADVISOR_ADOPTED')), false)
  assert.match(f.tools.advisor_adopted.description, /Do not call this when you did not adopt/i)

  const noAdvice = await f.tools.advisor_adopted.execute('adopt-0', { change: '提前记录' }, undefined, undefined, f.ctx)
  assert.match(noAdvice.content[0].text, /没有待采纳/)

  await f.tools.advisor.execute('call-3', {}, undefined, undefined, f.ctx)
  const adopted = await f.tools.advisor_adopted.execute('adopt-1', { change: '补上缺失的空输入边界测试' }, undefined, undefined, f.ctx)
  assert.match(adopted.content[0].text, /已记录采纳/)
  assert.deepEqual([adopted.details.adopted, adopted.details.change],
    [true, '补上缺失的空输入边界测试'])

  const stale = await f.tools.advisor_adopted.execute('adopt-2', { change: '重复上报' }, undefined, undefined, f.ctx)
  assert.match(stale.content[0].text, /没有待采纳/)
})

test('project scope is enforced for the current Pi project identity', async () => {
  setAdvisor({ mode: 'on_demand', provider: 'p', model: 'gpt-5.2', scope: 'selected', projects: ['A'] }, 7)
  const f = fixture()
  installAdvisor(f.pi)
  await f.handlers.get('session_start')({}, f.ctx)
  assert.ok(f.active().includes('advisor'))
  setAdvisor({ mode: 'on_demand', provider: 'p', model: 'gpt-5.2', scope: 'selected', projects: ['B'] }, 8)
  await f.handlers.get('before_agent_start')({ messageType: 'user' }, f.ctx)
  assert.equal(f.active().includes('advisor'), false)
  const result = await f.pi.tool.execute('call-scope', {}, undefined, undefined, f.ctx)
  assert.match(result.content[0].text, /未对当前工程开启/)
  assert.equal(f.calls.length, 0)
})

test('switching to off removes the tool and rejects a stale tool call', async () => {
  setAdvisor({ mode: 'off' }, 4)
  const f = fixture()
  installAdvisor(f.pi)
  await f.handlers.get('session_start')({}, f.ctx)
  assert.equal(f.active().includes('advisor'), false)
  const result = await f.tools.advisor.execute('call-2', {}, undefined, undefined, f.ctx)
  assert.match(result.content[0].text, /未开启/)
  assert.equal(f.calls.length, 0)
})
