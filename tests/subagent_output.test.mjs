import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const root = mkdtempSync(join(tmpdir(), 'pix-subagent-output-'))
const snapshots = join(root, 'subagent')
const secret = 'fake-private-fixture-value'
Object.assign(process.env, { PIX_CONFIG_FILE: join(root, 'config.json'), PIX_SUBAGENT_UI_DIR: snapshots,
  PI_AUTH_FILE: join(root, 'auth.json'), PI_MODELS_FILE: join(root, 'models.json'), CODEX_AUTH_FILE: join(root, 'codex.json') })
writeFileSync(process.env.PI_AUTH_FILE, JSON.stringify({ mock: { key: secret } }))
for (const name of ['PIX_REQUEST_COORDINATOR_URL', 'PIX_REQUEST_COORDINATOR_TOKEN', 'PIX_EXECUTION_RESOURCE_SETTINGS_FILE']) delete process.env[name]
const { default: subagents, closeAllSubagents, persistSubagentSnapshot } = await import('../assets/extensions/subagents.mjs')
const read = id => JSON.parse(readFileSync(join(snapshots, 'agents', `${id}.json`), 'utf8'))

test.after(() => { closeAllSubagents(); rmSync(root, { recursive: true, force: true }) })
const sessionFile = join(root, 'chat.jsonl')
const textBlock = text => [{ type: 'text', text }]
const cap = 48 * 1024

function fixture(reply) {
  const tools = new Map()
  subagents({ registerTool: def => tools.set(def.name, def), on() {} })
  const ctx = { model: { provider: 'mock', id: 'fixture', api: 'openai-completions' }, cwd: root, tools: [],
    sessionManager: { getSessionFile: () => sessionFile },
    modelRegistry: { async *streamSimple(_model, { messages }) {
      yield { type: 'done', message: { role: 'assistant', stopReason: 'stop', content: textBlock(reply(messages)) } }
    } },
  }
  return async (tool, params) => JSON.parse((await tools.get(tool).execute('test', params, undefined, undefined, ctx)).content[0].text)
}

const foreground = { run_in_background: false }
const findUserText = messages => messages.filter(m => m.role === 'user').at(-1).content[0].text
const outputSize = outputs => outputs.reduce((total, output) => total + JSON.stringify(output).length - 2, 0)

test('in-process result survives auto-close; only the callback is paragraph-truncated', async () => {
  let reply
  const execute = fixture(() => reply)
  const spawn = () => execute('subagent_spawn', { task: 'Review results', run_in_background: false, auto_close: true })
  reply = '完整'.repeat(24570) + 'last section'
  assert.equal(reply.length, 48 * 1024)
  assert.equal((await spawn()).output, reply)
  const first = '报告'.repeat(23990) + ' first paragraph'
  reply = first + '\n\n' + '🙂'.repeat(9000) + secret + ' retained tail'
  const { agent_id, output } = await spawn()
  assert.ok(output.startsWith(first + '\n\n[Result truncated.') && output.length <= 48 * 1024)
  const snapshot = read(agent_id)
  assert.equal(snapshot.lastOutput, reply.replace(secret, '[REDACTED_SECRET]'))
  assert.ok(snapshot.callbackTruncated && !snapshot.storageTruncated)
  assert.ok(!JSON.stringify(snapshot).includes(secret))
  assert.equal((await execute('subagent_wait', { agent_ids: [agent_id] })).results[0].output, output)
  assert.ok(!readFileSync(join(snapshots, 'index.json'), 'utf8').includes('retained tail'))
  const cap = 256 * 1024
  persistSubagentSnapshot({ id: 'sub_cap', lastOutput: '文'.repeat(cap - 1) + '🙂' + 'omitted' }, 'completed')
  const capped = read('sub_cap')
  assert.ok(capped.storageTruncated && capped.callbackTruncated)
  assert.equal(capped.lastOutput.length, cap - 1)
  assert.equal(capped.lastOutput.at(-1), '文')
})

for (const source of ['recently closed', 'disk only']) {
  test(`resuming a ${source} worker seeds its previous conclusion only once`, async () => {
    const task = 'Review the original work.'
    const prior = 'Distinct prior conclusion: verified the original result.'
    const followUp = 'Check the follow-up fixture.'
    let resumedMessages
    const execute = fixture(messages => {
      if (findUserText(messages) === task) return prior
      resumedMessages = JSON.parse(JSON.stringify(messages.filter(m => m.role !== 'system')))
      return 'Verified the follow-up fixture and found no new issue.'
    })
    let id
    if (source === 'recently closed') {
      id = (await execute('subagent_spawn', { task, ...foreground, auto_close: true })).agent_id
    } else {
      id = 'sub_disk_fixture'
      persistSubagentSnapshot({ id, task, parentSessionFile: sessionFile, lastOutput: prior,
        messages: [{ role: 'user', content: textBlock(task) }, { role: 'assistant', content: textBlock(prior) }] }, 'completed')
    }
    const result = await execute('subagent_send', { agent_id: id, message: followUp, auto_close: true })
    assert.equal(result.ok, true)
    assert.deepEqual(resumedMessages.map(m => [m.role, m.content[0].text]), [
      ['user', task], ['assistant', prior], ['user', followUp],
    ])
    assert.equal(read(id).task, task)
    assert.deepEqual(read(id).transcript.map(m => m.text), [task, prior, followUp, result.output])
  })
}

test('parallel runs and mixed active/closed waits share a budget without changing individual results', async () => {
  const long = 'Long finding: ' + '"🙂'.repeat(20000) + ' local ending'
  const execute = fixture(() => long)
  const parallel = await execute('subagent_run', { tasks: [{ task: 'One' }, { task: 'Two' }, { task: 'Three' }] })
  const active = await execute('subagent_spawn', { task: 'Active', ...foreground })
  assert.equal((await execute('subagent_run', { task: 'Single' })).output, active.output)
  assert.equal((await execute('subagent_run', { tasks: [{ task: 'One' }] })).results[0].output, active.output)
  const closed = parallel.results[0]
  const waiting = await execute('subagent_wait', { agent_ids: [active.agent_id, closed.agent_id], auto_close: true })
  for (const results of [parallel.results, waiting.results]) {
    assert.ok(outputSize(results.map(r => r.output)) <= cap)
    for (const r of results) {
      assert.ok(r.output_truncated)
      assert.match(r.output, /^Long finding: .*\[Batch result truncated/s)
      assert.ok(r.output.isWellFormed())
      assert.equal(read(r.agent_id).lastOutput, long)
    }
  }
  for (const id of [active.agent_id, closed.agent_id]) {
    const focused = await execute('subagent_wait', { agent_ids: [id] })
    assert.equal(focused.results[0].output, active.output)
    assert.equal(focused.results[0].output_truncated, undefined)
    assert.ok(active.output.length > waiting.results[0].output.length)
  }
})

test('chain bounds the parent reply, passes the original callback to successors, and includes the final output once', async () => {
  const first = 'First finding: ' + '甲乙'.repeat(20000) + ' first ending'
  const last = 'Final finding: ' + '丙丁'.repeat(20000) + ' final ending'
  const prompts = []
  const execute = fixture(messages => {
    const task = findUserText(messages)
    prompts.push(task)
    if (task === 'Fail') throw new Error('Fixture failure')
    return task === 'First' ? first : last
  })
  const steps = [{ task: 'First' }, { task: 'Second: {previous}' }]
  const chain = await execute('subagent_run', { chain: steps })
  assert.equal(prompts.length, 2)
  assert.equal(prompts[0], 'First')
  assert.ok(prompts[1] === `Second: ${first}`, 'successor received the entire first callback')
  assert.equal(chain.ok, true)
  assert.equal(chain.steps[1].output, undefined)
  assert.equal(chain.steps[1].output_in, 'final_output')
  assert.match(chain.final_output, /^Final finding: /)
  assert.ok(outputSize([chain.steps[0].output, chain.final_output]) <= cap)
  assert.deepEqual(chain.steps.map(r => read(r.agent_id).lastOutput), [first, last])
  assert.equal((await execute('subagent_run', { chain: [steps[0]] })).final_output, first)

  const failed = await execute('subagent_run', { chain: [...steps, { task: 'Fail' }] })
  assert.equal(failed.failed_step, 3)
  assert.equal(failed.steps[2].error, 'Fixture failure')
  assert.ok(outputSize(failed.steps.map(r => r.output)) <= cap)
  assert.deepEqual(failed.steps.slice(0, 2).map(r => read(r.agent_id).lastOutput), [first, last])
})
