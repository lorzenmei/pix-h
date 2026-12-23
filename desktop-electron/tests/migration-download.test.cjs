const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const { installMigrationDownload } = require('../migration_download.cjs')

const origin = 'http://127.0.0.1:32123'
const name = 'pix-migration-20261214-153456-123456.zip'
const headers = {
  'Content-Type': 'application/zip',
  'Content-Disposition': `attachment; filename="${name}"`,
  'Content-Length': '6',
}

async function setup(t, fetch) {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'pix-migration-test-'))
  t.after(() => fs.rm(directory, { recursive: true, force: true }))
  const window = new EventEmitter()
  const handlers = new Map()
  const updates = [], revealed = []
  const mainFrame = { url: `${origin}/` }
  const contents = window.webContents = {
    mainFrame, session: { fetch }, isDestroyed: () => false,
    send: (channel, data) => { assert.equal(channel, 'pix:migration:progress'); updates.push(data) },
  }
  const isPixUrl = url => url?.startsWith(`${origin}/`)
  installMigrationDownload({
    window, ipcMain: { handle: handlers.set.bind(handlers), removeHandler: handlers.delete.bind(handlers) },
    fromPix: event => event.sender === contents && event.senderFrame === mainFrame && isPixUrl(mainFrame.url),
    isPixUrl, origin, downloadsPath: () => directory, reveal: file => revealed.push(file),
  })
  const event = { sender: contents, senderFrame: mainFrame }
  const invoke = (method, sender = event, arg) => handlers.get(`pix:migration:${method}`)(sender, arg)
  return { directory, invoke, updates, revealed, contents, window, handlers }
}

test('streams only the Pix export, avoids duplicate requests and reveals the actual saved file', async t => {
  let respond
  const app = await setup(t, (url, options) => {
    assert.equal(url, `${origin}/api/migration/export`)
    assert.equal(options.redirect, 'error')
    return new Promise(resolve => { respond = resolve })
  })
  await fs.writeFile(path.join(app.directory, name), 'old')
  assert.equal(await app.invoke('start', { sender: app.contents, senderFrame: {} }), null)
  assert.equal(await app.invoke('reveal'), false)
  const downloading = app.invoke('start')
  assert.equal(await app.invoke('start'), null)
  assert.equal(app.updates.length, 0, 'packing is indeterminate until headers arrive')
  respond(new Response('abcdef', { headers }))
  const saved = await downloading
  assert.equal(saved, path.join(app.directory, name.replace('.zip', ' (1).zip')))
  assert.equal(await fs.readFile(saved, 'utf8'), 'abcdef')
  assert.equal(await fs.readFile(path.join(app.directory, name), 'utf8'), 'old')
  assert.deepEqual(app.updates[0], { received: 0, total: 6 })
  assert.equal(await app.invoke('reveal', {}), false)
  assert.equal(await app.invoke('reveal'), true)
  assert.deepEqual(app.revealed, [saved])
  await fs.unlink(saved)
  assert.equal(await app.invoke('reveal'), false)
  app.window.emit('closed')
  assert.equal(app.handlers.size, 0)
})

test('failed exports do not leave a partial ZIP and can be retried', async t => {
  const responses = [
    new Response('server error', { status: 500 }),
    Response.json({ error: '迁移数据超过导入上限' }, { status: 413 }),
    new Response('abcdef', { headers: { ...headers, 'Content-Disposition': 'attachment; filename="../test.zip"' } }),
    new Response('abc', { headers }),
    new Response('abcdef', { headers }),
  ]
  const app = await setup(t, () => responses.shift())
  for (const message of [/HTTP 500/, /迁移数据超过导入上限/, /Invalid migration/, /Incomplete migration/]) {
    await assert.rejects(app.invoke('start'), message)
    assert.deepEqual(await fs.readdir(app.directory), [])
    assert.equal(await app.invoke('reveal'), false)
  }
  assert.equal(await app.invoke('start'), path.join(app.directory, name))
})

test('the obsolete checkpoint opt-in argument cannot change the local export URL', async t => {
  const urls = []
  const app = await setup(t, url => { urls.push(url); return new Response('abcdef', { headers }) })
  await app.invoke('start', undefined, true)
  await app.invoke('start', undefined, 'true')
  assert.deepEqual(urls, [`${origin}/api/migration/export`, `${origin}/api/migration/export`])
})
