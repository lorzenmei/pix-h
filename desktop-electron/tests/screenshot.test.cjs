const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { spawn } = require('node:child_process')
const { test } = require('node:test')
const { boundedPng, cropRectangle, MAX_PNG_BYTES } = require('../screenshot.cjs')

test('normalized crop maps edges to pixel bounds and rejects invalid selections', () => {
  const size = { width: 120, height: 80 }
  assert.deepEqual(cropRectangle([0, 0, 1, 1], size), { x: 0, y: 0, width: 120, height: 80 })
  assert.deepEqual(cropRectangle([0.251, 0.24, 0.752, 0.751], size), { x: 30, y: 19, width: 61, height: 42 })
  for (const rect of [null, [0, 0, Infinity, 1], [0, 0, 1.01, 1], [0.5, 0, 0.1, 1], [0, 0, 0, 1]]) {
    assert.equal(cropRectangle(rect, size), null)
  }
})

test('native 4K PNGs stay lossless while oversized PNGs rescale proportionally', () => {
  const fixture = (width, height, bpp = 0.5) => ({ isEmpty: () => false, getSize: () => ({ width, height }),
    toPNG: () => Buffer.alloc(Math.ceil(width * height * bpp)), resize: s => fixture(s.width, s.height, bpp) })
  const crisp = boundedPng(fixture(3840, 2160, 0.5))
  assert.equal(crisp.width, 3840)
  assert.equal(crisp.height, 2160)
  const scaled = boundedPng(fixture(10240, 5120, 2))
  assert.ok(scaled.png.length > 0 && scaled.png.length <= MAX_PNG_BYTES)
  assert.ok(scaled.width < 8192 && Math.abs(scaled.width / scaled.height - 2) < 0.02)
})

test('Windows Electron picker uses explicit gestures and returns only the committed PNG crop', {
  skip: process.platform !== 'win32',
}, async () => {
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'pix-screenshot-fixture-'))
  try {
    let details = ''
    const env = { ...process.env, PIX_SCREENSHOT_TEST_PROFILE: temp }
    delete env.ELECTRON_RUN_AS_NODE
    const child = spawn(require('electron'), [path.join(__dirname, 'screenshot-fixture.cjs')], {
      env, stdio: ['ignore', 'pipe', 'pipe'],
    })
    child.stdout.on('data', chunk => { details += chunk })
    child.stderr.on('data', chunk => { details += chunk })
    const code = await new Promise((resolve, reject) => {
      child.once('error', reject)
      child.once('close', resolve)
    })
    assert.equal(code, 0, details)
    assert.match(details, /Screenshot fixture passed/)
  } finally {
    fs.rmSync(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 200 })
  }
})
