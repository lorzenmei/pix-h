const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { spawn } = require('node:child_process')

if (process.versions.electron) {
  const { app, BrowserWindow, ipcMain } = require('electron')
  const { installSummaryExport, summaryExportDirectory } = require('../summary_export.cjs')
  const profile = process.env.PIX_TURN_RAIL_PROFILE
  app.setName('Pix Turn Rail Fixture')
  app.commandLine.appendSwitch('disable-background-networking')
  // Windows Server can disable Chromium's scroll animator independently of matchMedia.
  app.commandLine.appendSwitch('enable-smooth-scrolling')
  app.setPath('userData', profile)
  app.setPath('sessionData', profile)
  const timer = setTimeout(() => app.exit(1), 30_000)
  const delay = ms => new Promise(resolve => setTimeout(resolve, ms))

  async function run() {
    const web = path.resolve(__dirname, '../../web-ui')
    require(path.join(web, 'node_modules/esbuild')).buildSync({ absWorkingDir: web,
      entryPoints: ['tests/turn-rail-fixture.tsx'], bundle: true, jsx: 'automatic', outdir: profile })
    const page = path.join(profile, 'fixture.html')
    fs.writeFileSync(page, '<!doctype html><meta charset="UTF-8"><link rel="stylesheet" href="turn-rail-fixture.css">' +
      '<div id="root"></div><script src="turn-rail-fixture.js" defer></script>')
    await app.whenReady()
    // Keep compositor frames flowing on runners without a visible Windows desktop.
    const window = new BrowserWindow({ width: 760, height: 600, show: false,
      webPreferences: { offscreen: true, backgroundThrottling: false, preload: path.resolve(__dirname, '../preload.cjs') } })
    const wc = window.webContents
    const saves = []
    installSummaryExport({
      // The fixture stays hidden; its save dialog records the native options and supplies test paths.
      window: { isFocused: () => true, isDestroyed: () => window.isDestroyed(), once: window.once.bind(window) },
      ipcMain, fromPix: e => e.sender === wc && e.senderFrame === wc.mainFrame, language: () => 'zh',
      directory: summaryExportDirectory({ isPackaged: true, portableDir: profile, exePath: process.execPath }),
      dialog: { async showSaveDialog(_window, options) {
        const ext = options.filters[0].extensions[0]
        saves.push(options)
        return saves.length === 1 ? { canceled: true } : { canceled: false, filePath: path.join(profile, `saved.${ext}`) }
      } },
    })
    wc.debugger.attach('1.3')
    await window.loadFile(page)
    // Exercise both motion modes regardless of the Windows runner's animation settings.
    await wc.debugger.sendCommand('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'no-preference' }] })
    const js = script => wc.executeJavaScript(script)
    const until = async expression => {
      for (let i = 0; i < 100; i++) {
        if (await js(expression)) return
        await delay(25)
      }
      throw new Error(`Timed out: ${expression}`)
    }
    await until('typeof railFixture !== "undefined"')
    await js(`Object.assign(globalThis, {
      rail: document.querySelector('.turn-rail-track'), scroll: document.querySelector('.chat-scroll'),
      tick: id => document.querySelector('[data-turn-id="' + id + '"]'),
      active: () => document.querySelector('.turn-rail-tick[aria-current]')?.dataset.turnId,
      preview: () => document.querySelector('.turn-rail-preview'),
      bottom: () => scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop < 1,
      key: name => document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: name, bubbles: true })),
    }) && true`)
    await until('bottom() && active() === "hist-u159" && rail.scrollTop > 0')
    assert.equal(await js('rail.childElementCount'), 160)
    assert.equal(await js('rail.querySelectorAll(\'[tabindex="0"]\').length'), 1)
    assert.equal(await js('getComputedStyle(tick("hist-u159"), "::before").backgroundColor'), 'rgb(255, 255, 255)')
    await wc.debugger.sendCommand('Emulation.setFocusEmulationEnabled', { enabled: true })
    await wc.debugger.sendCommand('Input.dispatchKeyEvent', { type: 'rawKeyDown', key: 'Tab', windowsVirtualKeyCode: 9 })
    await wc.debugger.sendCommand('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Tab', windowsVirtualKeyCode: 9 })
    await js('tick("hist-u159").focus()')
    await until('preview()?.textContent.includes("Final answer 159")')
    assert.equal(await js('preview().querySelector("strong").textContent'), 'Question 159')
    assert.equal(await js('preview().textContent.includes("Intermediate")'), false)
    assert.equal(await js('tick("hist-u159").getAttribute("aria-describedby") === preview().id'), true)
    await js('key("Escape")')
    await until('!preview()')
    await js('key("Home")')
    await until('document.activeElement === tick("hist-u0") && preview()?.textContent.includes("Final answer 0")')
    assert.equal(await js('rail.scrollTop'), 0)
    await js('key("ArrowDown")')
    await until('document.activeElement === tick("hist-u1") && preview()?.textContent.includes("Final answer 1")')
    await js('key("Home")')
    assert.equal(await js('matchMedia("(prefers-reduced-motion: reduce)").matches'), false)
    const [before, immediate] = await js('(() => { const before = scroll.scrollTop; tick("hist-u0").click(); return [before, scroll.scrollTop] })()')
    assert.ok(before > 1000 && immediate === before, `expected a smooth jump: ${before}, ${immediate}`)
    await until('active() === "hist-u0" && scroll.scrollTop <= 1')
    await js('scroll.focus(); railFixture.start(); railFixture.progress(60)')
    await until('tick("live") && !!document.getElementById("task-live")?.querySelector(".msg-prose")')
    assert.equal(await js('scroll.scrollTop'), 0)
    assert.equal(await js('rail.childElementCount'), 161)
    await js('rail.scrollTop = rail.scrollHeight')
    const point = await js(`(() => { const {x, y, width, height} = tick('live').getBoundingClientRect();
      return { x: x + width / 2, y: y + height / 2 } })()`)
    await wc.debugger.sendCommand('Input.dispatchMouseEvent', { type: 'mouseMoved', ...point })
    await until('preview() && getComputedStyle(preview()).visibility === "visible"')
    assert.equal(await js('preview().querySelector("strong").textContent'), 'Live prompt')
    assert.ok(!(await js('preview().textContent')).includes('Streaming answer.'))
    assert.equal(await js('getComputedStyle(preview()).backgroundColor'), 'rgb(27, 31, 39)')
    await wc.debugger.sendCommand('Input.dispatchMouseEvent', { type: 'mouseMoved', x: 40, y: 30 })
    await until('!preview()')
    await js('scroll.scrollTop = document.getElementById("task-hist-u80").offsetTop - 22')
    await until('active() === "hist-u80" && !!document.querySelector(".scroll-bottom-btn.visible")')
    assert.equal(await js('document.querySelector(".scroll-bottom-btn").getAttribute("aria-hidden")'), 'false')
    await js('document.querySelector(".scroll-bottom-btn").click()')
    await until('!document.querySelector(".scroll-bottom-btn.visible") && active() === "live" && bottom()')
    await js('railFixture.progress(800)')
    await until('active() === "live" && bottom() && document.getElementById("task-live").textContent.length > 10000')
    await js('railFixture.finish()')
    await until('bottom() && document.getElementById("task-live").textContent.includes("Settled answer")')
    await wc.debugger.sendCommand('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] })
    assert.equal(await js('tick("hist-u0").click(); scroll.scrollTop'), 0)
    await until('!!document.querySelector(".scroll-bottom-btn.visible")')
    await js('railFixture.reset()')
    await until('!document.querySelector(".turn-rail") && !document.querySelector(".scroll-bottom-btn.visible") && scroll.scrollTop === 0')

    await js(`Object.assign(globalThis, {
      summary: () => document.querySelector('.composer-bar [aria-label="导出总结"]'),
      summaryForm: () => document.querySelector('dialog[open] .pix-summary-export'),
      summarySelect: i => summaryForm().querySelectorAll('select')[i],
      chooseSummaryOption: (i, value) => { const el = summarySelect(i); el.value = value; el.dispatchEvent(new Event('change', { bubbles: true })); },
      exportSummary: () => summaryForm().querySelector('[type="submit"]'),
    }) && true`)
    assert.ok(await js('summary().previousElementSibling.hasAttribute("data-pix-screenshot-trigger") && !summary().textContent && !!summary().querySelector("svg")'))
    await js('summary().click()')
    await until('exportSummary()?.disabled && summaryForm().textContent.includes("当前没有可导出的最终回复")')
    await js('railFixture.seedSummary()')
    await until('summarySelect(0)?.value === "hist-recent" && summarySelect(0).options.length === 1')
    await js('exportSummary().click()')
    await until('!exportSummary()?.disabled')
    assert.equal(saves.length, 1)
    assert.equal(saves[0].defaultPath, path.join(profile, 'Pix-H-summary.md'))
    assert.equal(fs.existsSync(path.join(profile, 'saved.md')), false)
    await js('exportSummary().click()')
    await until('!summaryForm()')
    assert.equal(fs.readFileSync(path.join(profile, 'saved.md'), 'utf8'), '## 最新总结\n\nMarkdown **keeps** the source.\n')

    await js('summary().click()')
    await until('!!summaryForm()')
    await js('summaryForm().querySelector(".dsw-ghost-sm").click()')
    await until('summarySelect(0)?.options.length === 2 && summarySelect(0).value === "hist-recent"')
    await js('chooseSummaryOption(0, "hist-earlier"); chooseSummaryOption(1, "html")')
    await until('summaryForm().querySelector(".pix-summary-preview").textContent.includes("Earlier summary")')
    await js('exportSummary().click()')
    await until('!summaryForm()')
    assert.equal(saves[2].defaultPath, path.join(profile, 'Pix-H-summary.html'))
    const html = fs.readFileSync(path.join(profile, 'saved.html'), 'utf8')
    assert.match(html, /<!doctype html>[\s\S]*<h2>Earlier summary<\/h2>[\s\S]*<strong>Formatted<\/strong>/)
    assert.doesNotMatch(html, /onclick|最新总结|Streaming answer|Hidden work/)
    await js('summary().click()')
    await until('!!summaryForm()')
    await js('railFixture.reset()')
    await until('!summaryForm()')

    await js(`(() => {
      const original = fetch;
      window.changeReads = [];
      window.fetch = async (input, options) => {
        if (!String(input).includes('/turn-changes/inspect')) return original(input, options);
        const [id] = JSON.parse(options.body).ids;
        changeReads.push(id);
        return Response.json({ files: [{name: id, path: id, status: 'added', additions: 1, deletions: 0}],
          additions: 1, deletions: 0, reverted: false, errors: [] });
      };
      railFixture.seedChanges();
    })()`)
    await until('changeReads.includes("c71")').catch(async error => {
      throw new Error(`${error.message}: ${await js(`JSON.stringify({reads: changeReads, bottom: bottom(),
        placeholders: document.querySelectorAll('.tcc-placeholder').length, cards: document.querySelectorAll('.tcc-card').length,
        last: document.querySelector('.chat-turn:last-child')?.getBoundingClientRect()})`)}`)
    })
    assert.ok(await js('changeReads.length < 10 && !changeReads.includes("c32")'), 'offscreen cards defer work')
    await js('document.querySelector("#task-hist-u10 .tcc-placeholder").scrollIntoView({ block: "center" })')
    await until('changeReads.includes("c32")')
    await js('railFixture.seedPages()')
    await until('bottom() && !!document.getElementById("task-hist-u20")')
    for (const index of [20, 10]) {
      const pos = 'document.getElementById("task-hist-u' + index + '").getBoundingClientRect().top'
      await js('scroll.scrollTop = 180')
      await until('document.querySelector(".chat-load-earlier")?.disabled')
      // While the page is loading, keep scrolling upwards. Preserve this NEW reading position.
      await js('scroll.scrollTop = 90')
      const y = await js(pos)
      await js('railFixture.prepend()')
      await until('!!document.getElementById("task-hist-u' + (index - 10) + '") && scroll.scrollTop > 500')
      assert.ok(Math.abs(await js(pos) - y) <= 1, 'prepending history must keep the visible turn stable')
      await js('document.querySelector(".chat-turn").style.paddingTop = "103px"')
      await until(`Math.abs(${pos} - ${y}) <= 1`)
      const afterLayout = await js(pos)
      assert.ok(Math.abs(afterLayout - y) <= 1, `late layout moved turn ${index}: ${y} to ${afterLayout}; anchor=${await js('scroll.style.overflowAnchor')}`)
    }
    assert.equal(await js('!!document.querySelector(".chat-load-earlier")'), false)
    await js("railFixture.plan('in_progress', false)")
    await until('document.querySelector(".pix-task-plan-sticky .pix-task-plan-current")?.textContent === "验证行为"')
    assert.equal(await js('document.querySelectorAll(".pix-task-plan-sticky li").length'), 2)
    const planAligned = `(() => {
      const plan = document.querySelector('.pix-task-plan-sticky').getBoundingClientRect();
      const composer = document.querySelector('.composer-card').getBoundingClientRect();
      return plan.left === composer.left && plan.right === composer.right;
    })()`
    assert.ok(await js(planAligned), 'plan and composer align in a narrow window')
    window.setContentSize(1200, 600)
    await until('document.querySelector(".composer-wrap").clientWidth > 900')
    assert.ok(await js(planAligned), 'plan follows the composer width cap in a wide window')
    await js("railFixture.plan('blocked', true)")
    await until('document.querySelector(".pix-task-plan-sticky button")?.getAttribute("aria-expanded") === "false"')
    await js("railFixture.plan('skipped', true)")
    await until('!document.querySelector(".pix-task-plan-sticky") && !!document.querySelector(".turn-work .pix-task-plan")')
    await js('document.querySelector(".turn-work .pix-task-plan button").click()')
    await until('document.querySelector(".turn-work .pix-task-plan [data-status=skipped]")?.textContent.includes("验证行为")')
    await js('railFixture.reset()')
    await until('!document.querySelector(".pix-task-plan")')

    await js(`(() => {
      const original = fetch;
      const base = { role: 'worker', turns: 1, maxTurns: 60, toolCallsCount: 1, transcript: [] };
      const active = { ...base, id: 'sub_active', name: 'Active', status: 'running', retry: { attempt: 1, maxRetries: 2, nextAt: Date.now() + 4000 } };
      const older = { ...base, id: 'sub_old', name: 'From history', status: 'completed', hidden: true };
      window.fetch = async (target, options) => {
        if (!String(target).includes('/advanced/subagents')) return original(target, options);
        const query = new URLSearchParams(String(target).split('?')[1]);
        if (options?.method === 'POST') { older.hidden = JSON.parse(options.body).hidden; return Response.json({ ok: true }); }
        if (query.has('agentId')) return Response.json({ agent: query.get('agentId') === active.id ? active : older });
        return Response.json({ agents: older.hidden ? [active] : [active, older], archivedCount: older.hidden ? 1 : 0,
          archived: older.hidden && query.get('archived') === '1' ? [older] : [] });
      };
      railFixture.inspect();
    })()`)
    const inspector = 'document.querySelector(".pix-subagent-panel")'
    const action = label => `Array.from(${inspector}.querySelectorAll('button')).find(button => button.textContent.trim().startsWith(${JSON.stringify(label)}))`
    await until(`${inspector}?.textContent.includes('From history') && !!(${action('恢复显示')})`)
    await js(`(${action('恢复显示')}).click()`)
    await until(`${inspector}.querySelector('optgroup option[value="sub_old"]') !== null`)
    await js(`(${action('隐藏')}).click()`)
    await until(`${inspector}.textContent.includes('重试 1/2')`)
    assert.equal(await js(`!!${inspector}.querySelector('optgroup option[value="sub_old"]')`), false)
    await js(`(${action('显示归档')}).click()`)
    await until(`!!${inspector}.querySelector('optgroup option[value="sub_old"]')`)
    window.destroy()
  }
  run().then(() => {
    clearTimeout(timer)
    console.log('Turn rail fixture passed')
    app.exit(0)
  }, error => {
    console.error(error)
    app.exit(1)
  })
} else {
  const { test } = require('node:test')
  test('Electron conversation navigates, exports summaries, displays checklists, and manages subagent archives', {
    skip: process.platform !== 'win32',
  }, async () => {
    const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'pix-turn-rail-'))
    try {
      const env = { ...process.env, PIX_TURN_RAIL_PROFILE: profile }
      delete env.ELECTRON_RUN_AS_NODE
      const child = spawn(require('electron'), [__filename], { env })
      let output = ''
      child.stdout.on('data', bytes => { output += bytes })
      child.stderr.on('data', bytes => { output += bytes })
      const code = await new Promise((resolve, reject) => {
        child.once('error', reject)
        child.once('close', resolve)
      })
      assert.equal(code, 0, output)
      assert.match(output, /Turn rail fixture passed/)
    } finally {
      fs.rmSync(profile, { recursive: true, force: true, maxRetries: 4, retryDelay: 200 })
    }
  })
}
