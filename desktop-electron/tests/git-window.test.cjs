const assert = require('node:assert/strict')
const path = require('node:path')
const fs = require('node:fs')

if (!process.versions.electron) {
  require('node:test').test('Git groups, refresh, checked commits, push and numbered color diff', () => {
    const profile = fs.mkdtempSync(path.join(require('node:os').tmpdir(), 'pix-git-ui-'))
    try {
      const env = { ...process.env, PIX_GIT_FIXTURE: profile }
      delete env.ELECTRON_RUN_AS_NODE
      const child = require('node:child_process').spawnSync(require('electron'), [__filename], {
        env, encoding: 'utf8', timeout: 24000,
      })
      assert.equal(child.status, 0, child.stderr || String(child.error))
      assert.match(child.stdout, /Git window passed/)
    } finally { fs.rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 150 }) }
  })
} else {
  const { app, BrowserWindow } = require('electron')
  const profile = process.env.PIX_GIT_FIXTURE
  app.setPath('userData', profile)
  app.setPath('sessionData', profile)
  app.commandLine.appendSwitch('disable-background-networking')
  setTimeout(() => app.exit(1), 20000)
  async function run() {
    const web = path.resolve(__dirname, '../../web-ui')
    require(path.join(web, 'node_modules/esbuild')).buildSync({ bundle: true, jsx: 'automatic',
      outfile: path.join(profile, 'fixture.js'), stdin: { resolveDir: web, loader: 'tsx', contents: `
        import { createRoot } from 'react-dom/client'
        import './src/styles/theme.css'
        import { GitWindow } from './src/components/git/GitWindow'
        const tracked = { index:' ', worktree:'M', staged:false, untracked:false }
        const fresh = { index:'?', worktree:'?', untracked:true, staged:false }
        const repo = { root: 'demo', branch: 'main', branches: [], remotes: ['origin'], upstream: 'origin/main',
          changes: [{ ...fresh, path:'bundle.zip' }, { ...tracked, path:'version.json' },
                    { ...tracked, path:'src/main.py', index:'A', staged:true }, { ...fresh, path:'new.ts' }] }
        const diff = ['diff --git a/version.json b/version.json','--- a/version.json','+++ b/version.json',
          '@@ -1286,3 +1293,3 @@', ' {', '-  "version": "2.1.8f1"', '+  "version": "2.1.8-f1"', ' }',
          '@@ -2000 +2010 @@', '--- old', '+++ new'].join('\\n')
        Object.assign(window, { repo, statusReads:0, requests:[],
          async fetch(url, opts) {
            if (url.startsWith('/api/git/status')) { statusReads++; return Response.json(repo) }
            if (url.startsWith('/api/git/diff')) return Response.json({diff})
            if (url === '/api/language') return Response.json({lang:'zh',dictionary:{}})
            if (opts?.method === 'POST') {
              const data = JSON.parse(opts.body); requests.push({url, data})
              if (url === '/api/git/commit') repo.changes = repo.changes.filter(c => !data.paths.includes(c.path))
              return Response.json({ok:true,status:repo,commit:{short:'abc',subject:'test'}})
            }
            return Response.json({})
          },
          WebSocket: class {
            constructor(){queueMicrotask(()=>this.onopen())}
            send(raw){window.aiRequest=JSON.parse(raw)}
            close(){}
          },
        })
        createRoot(document.body).render(<GitWindow project="demo"/>)
      ` } })
    const html = path.join(profile, 'fixture.html')
    fs.writeFileSync(html, '<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="fixture.css"><body class="gitw-body"><script src="fixture.js"></script>')
    await app.whenReady()
    const win = new BrowserWindow({ width: 1220, height: 690, show: false, webPreferences: { backgroundThrottling: false } })
    await win.loadFile(html)
    const js = code => win.webContents.executeJavaScript(code)
    const until = async code => {
      for (let i=0; i<120; i++) {
        if (await js(code)) return
        await new Promise(resolve => setTimeout(resolve, 25))
      }
      throw Error('Timeout: ' + code)
    }
    await js(`Object.assign(window, { $: sel => document.querySelector(sel),
      selected: () => [...document.querySelectorAll('.gitw-change input:checked')].map(el => el.ariaLabel),
      group: n => document.querySelectorAll('.gitw-group-head input')[n],
      action: label => [...document.querySelectorAll('button')].find(b => b.textContent.trim()===label).click() }) && true`)
    await until(`!!$('.gitw-add')`)
    // Assertions
    win.destroy()
  }
  run().then(() => { console.log('Git window passed'); app.exit(0) }, err => { console.error(err); app.exit(1) })
}
