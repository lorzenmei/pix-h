const assert = require('node:assert/strict')
const { spawn } = require('node:child_process')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const {
  cleanupRunningOld,
  fallbackPathFor,
  prepareOutputDir,
  publishPortableArtifact,
} = require('../build.cjs')

const portableName = 'Pix-H_V0.9.48h.exe'

function makeTempRoot(prefix) {
  return fs.mkdtempSync(path.join(os.tmpdir(), prefix))
}

function waitAlive(child) {
  return new Promise((resolve, reject) => {
    let settled = false
    const onErr = err => { if (!settled) { settled = true; reject(err) } }
    const onExit = code => { if (!settled) { settled = true; reject(new Error(`child exited early: ${code}`)) } }
    child.once('error', onErr)
    child.once('exit', onExit)
    setTimeout(() => {
      if (!settled) {
        settled = true
        child.removeListener('error', onErr)
        child.removeListener('exit', onExit)
        resolve()
      }
    }, 300)
  })
}

function stopChild(child) {
  return new Promise(resolve => {
    if (!child || child.exitCode !== null || child.killed) return resolve()
    child.once('exit', () => resolve())
    try { child.kill() } catch { resolve() }
  })
}

test('normal publish replaces existing idle artifact without leaving stale copies', async () => {
  const root = makeTempRoot('pix-build-idle-')
  try {
    const staleDir = path.join(root, '.tmp', 'running_old')
    const output = path.join(root, portableName)
    const built = path.join(root, 'dist_electron', portableName)
    fs.mkdirSync(path.dirname(built), { recursive: true })
    fs.writeFileSync(output, 'old-binary')
    fs.writeFileSync(built, 'new-binary')

    const result = await publishPortableArtifact(built, output, {
      staleDir,
      maxTries: 2,
      retryDelayMs: 20,
      log: () => {},
    })

    assert.equal(result.mode, 'published')
    assert.equal(result.path, output)
    assert.equal(result.parked, null)
    assert.equal(fs.readFileSync(output, 'utf8'), 'new-binary')
    assert.equal(fs.existsSync(built), false)
    assert.equal(fs.existsSync(staleDir), false)
  } finally {
    fs.rmSync(root, { recursive: true, force: true })
  }
})

test('Windows hot-swaps a running portable EXE in place and cleans it up after exit', {
  skip: process.platform !== 'win32',
}, async () => {
  const root = makeTempRoot('pix-build-hotswap-')
  let child = null
  try {
    const staleDir = path.join(root, '.tmp', 'running_old')
    const output = path.join(root, portableName)
    const built = path.join(root, 'dist_electron', portableName)
    fs.mkdirSync(path.dirname(built), { recursive: true })
    fs.copyFileSync(process.execPath, output)
    fs.writeFileSync(built, 'freshly-built-portable')

    child = spawn(output, ['-e', 'setTimeout(() => {}, 15000)'], { stdio: 'ignore' })
    await waitAlive(child)

    const result = await publishPortableArtifact(built, output, {
      staleDir,
      maxTries: 3,
      retryDelayMs: 50,
      log: () => {},
    })

    assert.equal(result.mode, 'hot-swapped')
    assert.equal(result.path, output)
    assert.ok(result.parked && fs.existsSync(result.parked))
    assert.equal(fs.readFileSync(output, 'utf8'), 'freshly-built-portable')
    assert.equal(child.exitCode, null)

    await stopChild(child)
    child = null
    cleanupRunningOld(staleDir)
    assert.equal(fs.existsSync(staleDir), false)
  } finally {
    await stopChild(child)
    fs.rmSync(root, { recursive: true, force: true, maxRetries: 4, retryDelay: 100 })
  }
})

test('Windows falls back to *_new.exe and isolated output dir when a target directory is cwd-locked', {
  skip: process.platform !== 'win32',
}, async () => {
  const root = makeTempRoot('pix-build-fallback-')
  let child1 = null
  let child2 = null
  try {
    const staleDir = path.join(root, '.tmp', 'running_old')

    // 1. Lock dist_electron/win-unpacked via process cwd so prepareOutputDir switches to isolated dir.
    const unpacked = path.join(root, 'dist_electron', 'win-unpacked')
    fs.mkdirSync(unpacked, { recursive: true })
    const unpackedExe = path.join(unpacked, 'Pix-H.exe')
    fs.copyFileSync(process.execPath, unpackedExe)
    child1 = spawn(unpackedExe, ['-e', 'setTimeout(() => {}, 15000)'], { cwd: unpacked, stdio: 'ignore' })
    await waitAlive(child1)

    const prepared = prepareOutputDir(root, false, staleDir)
    assert.equal(prepared.ephemeral, true)
    assert.ok(prepared.outDir.startsWith(path.join(root, '.tmp')))
    assert.ok(fs.existsSync(prepared.outDir))

    // 2. Lock an existing output path via cwd so parking fails with EBUSY and triggers *_new fallback.
    const lockedTarget = path.join(root, portableName)
    fs.mkdirSync(lockedTarget, { recursive: true })
    const innerExe = path.join(lockedTarget, 'holder.exe')
    fs.copyFileSync(process.execPath, innerExe)
    child2 = spawn(innerExe, ['-e', 'setTimeout(() => {}, 15000)'], { cwd: lockedTarget, stdio: 'ignore' })
    await waitAlive(child2)

    const built = path.join(prepared.outDir, portableName)
    fs.writeFileSync(built, 'fallback-portable')

    const result = await publishPortableArtifact(built, lockedTarget, {
      staleDir,
      maxTries: 3,
      retryDelayMs: 30,
      fallbackAfter: 2,
      log: () => {},
    })

    assert.equal(result.mode, 'fallback-new')
    assert.equal(result.path, fallbackPathFor(lockedTarget))
    assert.equal(fs.readFileSync(result.path, 'utf8'), 'fallback-portable')
  } finally {
    await stopChild(child1)
    await stopChild(child2)
    fs.rmSync(root, { recursive: true, force: true, maxRetries: 4, retryDelay: 100 })
  }
})

test('Windows executable branding is enabled and the window image ships separately from the backend', () => {
  const project = path.resolve(__dirname, '..')
  const { build } = require('../package.json')
  assert.notEqual(build.win.signAndEditExecutable, false, 'electron-builder must write the inner exe icon')
  assert.equal(build.win.signExecutable, false, 'branding does not require code signing')
  assert.equal(build.win.icon, '../assets/pix.ico')
  const brand = build.extraResources.find(item => item.to === 'branding/pix.png')
  assert.equal(brand?.from, '../assets/pix.png')
  for (const source of [build.win.icon, brand.from]) assert.ok(fs.existsSync(path.resolve(project, source)))
})

test('every module main.cjs requires relatively is shipped in the electron-builder file list', () => {
  const fs = require('node:fs')
  const path = require('node:path')
  const root = path.resolve(__dirname, '..')
  const main = fs.readFileSync(path.join(root, 'main.cjs'), 'utf8')
  const required = [...main.matchAll(/require\('\.\/([^']+)'\)/g)].map(m => m[1])
  const pkg = JSON.parse(fs.readFileSync(path.join(root, 'package.json'), 'utf8'))
  const files = pkg.build.files
  const missing = required.filter(rel => !files.some(pattern => {
    if (pattern.endsWith('*')) return rel.startsWith(pattern.slice(0, -1))
    return pattern === rel
  }))
  // A missing file is a silent startup crash in the portable exe ("Cannot find module").
  assert.deepEqual(missing, [], `main.cjs requires ${required.join(', ')}`)
  for (const rel of required) assert.ok(fs.existsSync(path.join(root, rel)), `${rel} must exist on disk`)
})
