const { execFileSync } = require('node:child_process')
const fs = require('node:fs')
const path = require('node:path')
const { Arch, Platform, build } = require('electron-builder')

const root = path.resolve(__dirname, '..')
const LOCK_CODES = new Set(['EBUSY', 'EPERM', 'EACCES', 'ENOTEMPTY'])

function isLockError(error) {
  return Boolean(error && LOCK_CODES.has(error.code))
}

function sleep(ms) {
  return new Promise(resolve => setTimeout(resolve, ms))
}

function cleanupRunningOld(staleDir) {
  if (!fs.existsSync(staleDir)) return
  for (const entry of fs.readdirSync(staleDir)) {
    try {
      fs.rmSync(path.join(staleDir, entry), { recursive: true, force: true })
    } catch {
      // Still held by a running Pix process; leave it for a future build.
    }
  }
  try {
    if (fs.readdirSync(staleDir).length === 0) fs.rmdirSync(staleDir)
  } catch {
    // ignore
  }
}

function parkRunningPath(target, staleDir, tag) {
  if (!fs.existsSync(target)) return null
  fs.mkdirSync(staleDir, { recursive: true })
  const parked = path.join(staleDir, `${path.basename(target)}.${tag}.running.old`)
  fs.renameSync(target, parked)
  return parked
}

function fallbackPathFor(target) {
  const parsed = path.parse(target)
  return path.join(parsed.dir, `${parsed.name}_new${parsed.ext}`)
}

async function publishPortableArtifact(built, output, options = {}) {
  const staleDir = options.staleDir || path.join(path.dirname(output), '.tmp', 'running_old')
  const maxTries = options.maxTries ?? 6
  const retryDelayMs = options.retryDelayMs ?? 2000
  const fallbackAfter = options.fallbackAfter ?? 2
  const fallback = fallbackPathFor(output)
  const log = options.log || console.log

  cleanupRunningOld(staleDir)

  let lastError = null
  let parked = null
  for (let attempt = 1; attempt <= maxTries; attempt++) {
    const tag = `${Date.now()}-${process.pid}-${attempt}`
    try {
      if (fs.existsSync(output)) {
        parked = parkRunningPath(output, staleDir, tag)
      }
      fs.renameSync(built, output)
      let runningParked = null
      if (parked) {
        try {
          fs.rmSync(parked, { recursive: true, force: true })
          cleanupRunningOld(staleDir)
        } catch {
          runningParked = parked
          log(`[!] Old ${path.basename(output)} is RUNNING; parked to ${path.relative(path.dirname(output), parked)} and hot-swapped.`)
        }
      }
      return { path: output, mode: runningParked ? 'hot-swapped' : 'published', parked: runningParked }
    } catch (error) {
      lastError = error
      if (!isLockError(error)) throw error
    }

    if (attempt >= fallbackAfter) {
      try {
        if (fs.existsSync(fallback)) {
          parkRunningPath(fallback, staleDir, `${tag}-new`)
        }
        fs.renameSync(built, fallback)
        log(`[!] Old Pix is RUNNING/LOCKED: portable saved as ${path.basename(fallback)}`)
        return { path: fallback, mode: 'fallback-new', parked: null }
      } catch (fallbackError) {
        lastError = fallbackError
        if (!isLockError(fallbackError)) throw fallbackError
      }
    }

    if (attempt < maxTries) {
      log(`[!] Output locked by running Pix, retry ${attempt}/${maxTries} ...`)
      await sleep(retryDelayMs)
    }
  }

  throw new Error(
    `Could not publish ${output} after ${maxTries} tries. Built EXE remains at ${built}.`,
    { cause: lastError },
  )
}

function prepareOutputDir(projectRoot, dirOnly, staleDir) {
  const defaultOut = path.join(projectRoot, 'dist_electron')
  if (dirOnly) return { outDir: defaultOut, ephemeral: false }

  const unpacked = path.join(defaultOut, 'win-unpacked')
  if (!fs.existsSync(unpacked)) return { outDir: defaultOut, ephemeral: false }

  try {
    fs.rmSync(unpacked, { recursive: true, force: true })
    return { outDir: defaultOut, ephemeral: false }
  } catch (error) {
    if (!isLockError(error)) throw error
  }

  try {
    parkRunningPath(unpacked, staleDir, `${Date.now()}-${process.pid}-unpacked`)
    return { outDir: defaultOut, ephemeral: false }
  } catch (error) {
    if (!isLockError(error)) throw error
    const ephemeralDir = path.join(projectRoot, '.tmp', `dist_electron_${Date.now()}_${process.pid}`)
    fs.mkdirSync(ephemeralDir, { recursive: true })
    console.log(`[!] dist_electron\\win-unpacked is locked; building in isolated dir ${path.relative(projectRoot, ephemeralDir)}`)
    return { outDir: ephemeralDir, ephemeral: true }
  }
}

function refreshWindowsIcons(python, targets, cwd) {
  if (process.platform !== 'win32' || !targets.length) return
  try {
    execFileSync(python, ['-c', [
      'import ctypes, json, sys',
      'from pathlib import Path',
      's = ctypes.windll.shell32',
      'for p in json.loads(sys.argv[1]): s.SHChangeNotify(0x2000, 0x1005, ctypes.c_wchar_p(str(Path(p))), None)',
      's.SHChangeNotify(0x1000, 0x1005, ctypes.c_wchar_p(str(Path.cwd())), None)',
    ].join('\n'), JSON.stringify(targets)], { cwd, windowsHide: true, stdio: 'ignore' })
  } catch {
    // Non-fatal: Shell icon refresh is best-effort.
  }
}

async function main() {
  const dirOnly = process.argv.includes('--dir')
  const venvPython = path.join(root, '.venv', 'Scripts', 'python.exe')
  const python = process.env.PIX_BUILD_PYTHON || (fs.existsSync(venvPython) ? venvPython : 'python')
  const [pixVersion, artifactName] = JSON.parse(execFileSync(python, ['-c', [
    'import json, sys',
    'sys.path.insert(0, "src/core")',
    'from version import __version__, ELECTRON_EXE_NAME',
    'print(json.dumps([__version__, ELECTRON_EXE_NAME]))',
  ].join('; ')], { cwd: root, encoding: 'utf8', windowsHide: true }))

  // Electron requires semver (0.9.46-h), but Pix displays its original version (0.9.46h).
  const parts = /^((?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*))(-?[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*)?$/i.exec(pixVersion)
  if (!parts) throw new Error(`Invalid Pix version in src/core/version.py: ${pixVersion}`)
  const [, release, suffix = ''] = parts
  const version = suffix && !suffix.startsWith('-') ? `${release}-${suffix}` : `${release}${suffix}`

  if (!fs.existsSync(path.join(root, 'dist_web_sidecar', `pix_web_V${pixVersion}.exe`))) {
    throw new Error('Pix backend missing or out of date. Run build_web.bat electron.')
  }

  const staleDir = path.join(root, '.tmp', 'running_old')
  cleanupRunningOld(staleDir)
  const { outDir, ephemeral } = prepareOutputDir(root, dirOnly, staleDir)

  const artifacts = await build({
    projectDir: __dirname,
    targets: Platform.WINDOWS.createTarget(dirOnly ? 'dir' : 'portable', Arch.x64),
    config: {
      directories: { output: outDir },
      extraMetadata: { version, pixVersion },
      portable: { artifactName },
    },
  })
  if (dirOnly) return

  const built = artifacts.find(file => path.basename(file) === artifactName)
  if (!built) throw new Error(`electron-builder did not produce ${artifactName}`)
  const output = path.join(root, artifactName)
  const result = await publishPortableArtifact(built, output, { staleDir })
  if (ephemeral) {
    try {
      fs.rmSync(outDir, { recursive: true, force: true })
    } catch {
      // ignore
    }
  }
  refreshWindowsIcons(python, [result.path], root)
  console.log(`[OK] Electron Portable: ${result.path}`)
}

module.exports = {
  cleanupRunningOld,
  fallbackPathFor,
  prepareOutputDir,
  publishPortableArtifact,
}

if (require.main === module) {
  main().catch(error => {
    console.error(error)
    process.exitCode = 1
  })
}
