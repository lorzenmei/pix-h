// Real Phone Monitor HTML in an isolated small Electron window with local fixture APIs.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

if (!process.versions.electron) {
  const { test } = require('node:test')
  test('phone sidebar toggles docked and hidden layouts without changing the desktop target', { skip: process.platform !== 'win32' }, () => {
    const profile = fs.mkdtempSync(path.join(require('node:os').tmpdir(), 'pix-phone-view-'))
    try {
      const env = { ...process.env, PIX_PHONE_FIXTURE: profile }
      delete env.ELECTRON_RUN_AS_NODE
      const child = require('node:child_process').spawnSync(require('electron'), [__filename], { env, encoding: 'utf8', timeout: 18000 })
      assert.equal(child.status, 0, child.stderr || String(child.error))
      assert.match(child.stdout, /Phone drawer passed/)
    } finally {
      fs.rmSync(profile, { recursive: true, force: true, maxRetries: 4, retryDelay: 150 })
    }
  })
} else {
  const { app, BrowserWindow } = require('electron')
  const profile = process.env.PIX_PHONE_FIXTURE
  app.setPath('userData', profile)
  app.setPath('sessionData', profile)
  app.commandLine.appendSwitch('disable-background-networking')
  setTimeout(() => app.exit(1), 15000).unref()

  async function run() {
    const html = fs.readFileSync(path.resolve(__dirname, '../../assets/phone/app.html'))
    let state, events, delayed, commands = 0
    const live = (epoch, seq, name) => ({ ok: true, state_epoch: epoch, state_seq: seq, target: 'target-' + name,
      online: true, active_project: 'demo', active_project_key: 'p', active_thread_key: name,
      active_session: name + '.jsonl', projects: [{ path: 'demo', name: '项目甲', threads: [{ title: name, running: false }] }] })
    state = live('old', 10, 'desktop')
    const projects = [{ id: 'p', name: '项目甲', threads: [{ id: 'desktop', title: '当前对话' }, { id: 'slow', title: '旧对话一' }] },
      { id: 'q', name: '项目乙', threads: [{ id: 'other', title: '旧对话二' }] }]
    const server = require('node:http').createServer((req, res) => {
      const url = new URL(req.url, 'http://127.0.0.1')
      const json = obj => { res.setHeader('Content-Type', 'application/json'); res.end(JSON.stringify({ ok: true, ...obj })) }
      if (url.pathname === '/') { res.setHeader('Content-Type', 'text/html'); res.end(html) }
      else if (url.pathname === '/api/state') json(state)
      else if (url.pathname === '/api/threads') json({ projects })
      else if (url.pathname === '/api/events') {
        res.writeHead(200, { 'Content-Type': 'text/event-stream' })
        events = res
        res.write(`event: state\ndata: ${JSON.stringify(state)}\n\n`)
      } else if (url.pathname === '/api/messages') {
        const thread = url.searchParams.get('thread')
        const file = url.searchParams.get('file')
        const answer = () => json({ thread, file, turns: [{ user_text: 'History: ' + (thread || file),
          asst_text: '$<q data-math>inline</q>$\n\n$$\n<q data-math>display</q>\n$$' }] })
        if (thread === 'slow') delayed = answer
        else answer()
      } else if (url.pathname === '/api/cmd') { commands++; json({ disposition: 'sent' }) }
      else { res.writeHead(404); res.end() }
    })
    await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
    try {
      await app.whenReady()
      const win = new BrowserWindow({ show: false, width: 400, height: 740, webPreferences: { backgroundThrottling: false } })
      await win.loadURL(`http://127.0.0.1:${server.address().port}/?token=fixture`)
      const js = source => win.webContents.executeJavaScript(source)
      const until = async fn => {
        for (let i = 0; i < 100; i++) {
          if (await fn()) return
          await new Promise(resolve => setTimeout(resolve, 20))
        }
        throw Error('Timed out: ' + fn)
      }
      const click = selector => js(`document.querySelector(${JSON.stringify(selector)}).click()`)
      const history = text => js(`document.querySelector('#historyStream').textContent.includes(${JSON.stringify(text)})`)
      await until(() => history('History: desktop.jsonl'))
      assert.equal(await js(`document.querySelectorAll('#historyStream .md-math, #historyStream .md-math-block').length`), 2)
      assert.equal(await js(`document.querySelector('[data-math]') === null`), true)
      await click('#btnMenu')
      await until(() => js(`document.querySelectorAll('.proj-header').length === 2`))
      assert.equal(await js(`document.querySelector('#drawerBackdrop').classList.contains('open')`), true)
      await click('#btnPinDrawer')
      const docked = () => js(`(() => {
        const sidebar = document.querySelector('#drawer'), app = document.querySelector('.app');
        const side = sidebar.getBoundingClientRect(), chat = app.getBoundingClientRect();
        return !sidebar.inert && Math.abs(side.left) < 1 && side.right <= chat.left + 1 && chat.right <= innerWidth + 1 &&
          !document.querySelector('#drawerBackdrop').classList.contains('open');
      })()`)
      await until(docked)
      await click('[data-thread="slow"]')
      await until(() => !!delayed)
      assert.equal(await docked(), true)
      await click('[data-proj="q"]')
      await click('[data-thread="other"]')
      await until(() => history('History: other'))
      assert.equal(await history('<q data-math>display</q>'), true)
      assert.equal(await js(`document.querySelector('[data-math]') === null`), true)
      delayed()
      state = live('old', 11, 'another')
      events.write(`event: state\ndata: ${JSON.stringify(state)}\n\n`)
      await js(`document.querySelector('#btnSend').click()`)
      assert.equal(commands, 0)
      assert.equal(await js(`document.querySelector('#phoneComposer').hidden`), true)
      assert.equal(await history('History: other'), true)
      await click('#followDesktop')
      await until(() => history('History: another.jsonl'))
      state = live('new', 1, 'restarted')
      events.write(`event: state\ndata: ${JSON.stringify(state)}\n\n`)
      await until(() => history('History: restarted.jsonl'))
      assert.equal(await js(`document.querySelector('#phoneComposer').hidden`), false)
      win.setContentSize(1100, 740)
      await until(() => js(`innerWidth >= 1000`))
      assert.equal(await docked(), true)
      await win.loadURL(win.webContents.getURL())
      await until(docked)
      await click('#btnCloseDrawer')
      assert.equal(await js(`document.querySelector('#drawer').inert && document.querySelector('#btnMenu').getAttribute('aria-expanded') === 'false'`), true)
      await win.loadURL(win.webContents.getURL())
      await until(() => history('History: restarted.jsonl'))
      assert.equal(await js(`document.querySelector('#drawer').inert`), true)
      await click('#btnMenu')
      assert.equal(await js(`document.querySelector('#drawerBackdrop').classList.contains('open')`), true)
      await click('#drawerBackdrop')
      assert.equal(await js(`document.querySelector('#drawer').inert`), true)
      console.log('Phone drawer passed')
    } finally {
      server.closeAllConnections()
      server.close()
    }
  }
  run().then(() => app.exit(0), err => { console.error(err); app.exit(1) })
}
