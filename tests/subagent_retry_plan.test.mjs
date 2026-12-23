import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { isRetryableRequestError } from '../assets/extensions/request_coordinator.mjs'
import taskPlan from '../assets/extensions/task_plan.mjs'

const root = mkdtempSync(join(tmpdir(), 'pix-subagent-retry-'))
process.env.PIX_CONFIG_FILE = join(root, 'config.json')
process.env.PIX_SUBAGENT_UI_DIR = join(root, 'subagent')
process.env.PI_AUTH_FILE = join(root, 'auth.json')
process.env.PI_MODELS_FILE = join(root, 'models.json')
process.env.CODEX_AUTH_FILE = join(root, 'codex.json')
delete process.env.PIX_REQUEST_COORDINATOR_URL
delete process.env.PIX_REQUEST_COORDINATOR_TOKEN
delete process.env.PIX_EXECUTION_RESOURCE_SETTINGS_FILE
process.env.PIX_EXECUTION_RESOURCE_SETTINGS = JSON.stringify({ retry_max_attempts: 3, retry_base_seconds: 0.04 })
const { default: subagents, closeAllSubagents } = await import('../assets/extensions/subagents.mjs')

const tls = 'Client network socket disconnected before secure TLS connection was established'
test('only transient transport failures retry', () => {
  for (const error of [tls, 'EPIPE', 'socket hang up', 'UND_ERR_SOCKET']) assert.ok(isRetryableRequestError(new Error(error)))
  for (const error of ['certificate has expired', 'unable to verify the first certificate', '401 ' + tls, 'billing ' + tls]) {
    assert.equal(isRetryableRequestError(new Error(error)), false)
  }
})

test('subagent publishes the backoff before waiting and never replays an accepted tool', async () => {
  const tools = new Map()
  subagents({ registerTool: def => tools.set(def.name, def), on() {} })
  let attempts = 0, executed = 0, observedRetry
  const model = { provider: 'mock', id: 'fixture', api: 'openai-completions' }
  const ctx = { model, cwd: root, tools: [{ name: 'read' }, { name: 'pix_update_plan' }],
    sessionManager: { getSessionFile: () => join(root, 'chat.jsonl') },
    async executeTool(name) {
      assert.equal(name, 'read'); executed++
      return { isError: false, result: { content: [{ type: 'text', text: 'already done' }] } }
    },
    modelRegistry: { async *streamSimple(_model, context, options) {
      assert.equal(options.maxRetries, 0)
      if (++attempts === 2) throw new Error(tls)
      if (attempts === 3) assert.equal(context.messages.filter(m => m.role === 'toolResult').length, 1)
      const content = attempts === 1 ? [{ type: 'toolCall', id: 't1', name: 'read', arguments: { path: 'fixture' } }]
        : [{ type: 'text', text: 'Completed the requested check. The existing result was verified and no tool was executed again.' }]
      yield { type: 'done', message: { role: 'assistant', stopReason: attempts === 1 ? 'toolUse' : 'stop', content } }
    } },
  }
  try {
    const result = await tools.get('subagent_spawn').execute('fixture', { task: 'Check', run_in_background: false }, undefined, update => {
      const output = update.content[0].text
      if (!output.includes('Retrying (1/2)')) return
      const files = JSON.parse(readFileSync(join(root, 'subagent', 'index.json'), 'utf8')).agents
      observedRetry = JSON.parse(readFileSync(join(root, 'subagent', 'agents', `${files[0].id}.json`), 'utf8'))
    }, ctx)
    assert.match(result.content[0].text, /verified/)
    assert.ok(observedRetry)
    assert.equal(observedRetry.turns, 1)
    assert.equal(observedRetry.retry.attempt, 1)
    assert.equal(observedRetry.retry.maxRetries, 2)
    assert.ok(observedRetry.retry.nextAt >= observedRetry.updatedAt)
    const final = JSON.parse(readFileSync(join(root, 'subagent', 'agents', `${observedRetry.id}.json`), 'utf8'))
    assert.equal(final.turns, 2)
    assert.equal(final.retry, undefined)
    assert.equal(attempts, 3)
    assert.equal(executed, 1)
  } finally { closeAllSubagents(); rmSync(root, { recursive: true, force: true }) }
})

test('plan tool returns versioned structured results and rejects invalid steps', async () => {
  let tool
  taskPlan({ registerTool: definition => { tool = definition } })
  const steps = [{ title: 'Inspect', status: 'completed' }, { title: 'Test', status: 'in_progress' }]
  assert.equal(tool.exposure, 'model-only')
  assert.match(tool.promptGuidelines.join(' '), /milestone changes.*Batch all changed statuses/)
  assert.deepEqual((await tool.execute('id', { steps })).details, { pixTaskPlan: { version: 1, steps } })
  for (const suggestBlueprint of [true, false]) {
    assert.deepEqual((await tool.execute('id', { steps, suggestBlueprint })).details,
      { pixTaskPlan: { version: 1, steps, suggestBlueprint } })
  }
  await assert.rejects(tool.execute('id', { steps: [{ title: 'Test', status: 'almost done' }] }))
  await assert.rejects(tool.execute('id', { steps: [{ title: '\t ', status: 'pending' }] }))
  await assert.rejects(tool.execute('id', { steps: Array(17).fill(steps[0]) }))
})
