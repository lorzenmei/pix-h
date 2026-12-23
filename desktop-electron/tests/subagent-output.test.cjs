// Isolated renderer: no real chat, network, desktop clipboard, or persistent profile.
const assert = require('node:assert/strict')
const path = require('node:path')
const fs = require('node:fs')

if (!process.versions.electron) {
  const { test } = require('node:test')
  const { spawnSync } = require('node:child_process')
  test('inspector loads full output on demand, copies filtered text, rejects stale requests', {
    skip: process.platform !== 'win32',
  }, () => {
    const profile = fs.mkdtempSync(path.join(require('node:os').tmpdir(), 'pix-subagent-ui-'))
    try {
      const env = { ...process.env, PIX_SUBAGENT_FIXTURE: profile }
      delete env.ELECTRON_RUN_AS_NODE
      const child = spawnSync(require('electron'), [__filename], { env, encoding: 'utf8', timeout: 18000 })
      assert.equal(child.status, 0, child.stderr || String(child.error))
      assert.match(child.stdout, /Inspector passed/)
    } finally {
      fs.rmSync(profile, { recursive: true, force: true, maxRetries: 4, retryDelay: 150 })
    }
  })
} else {
  const { app, BrowserWindow } = require('electron')
  const profile = process.env.PIX_SUBAGENT_FIXTURE
  app.setPath('userData', profile)
  app.setPath('sessionData', profile)
  app.commandLine.appendSwitch('disable-background-networking')
  setTimeout(() => app.exit(1), 15000)
  async function run() {
    const web = path.resolve(__dirname, '../../web-ui')
    require(path.join(web, 'node_modules/esbuild')).buildSync({ bundle: true, jsx: 'automatic',
      outfile: path.join(profile, 'fixture.js'), stdin: { resolveDir: web, loader: 'tsx', contents: `
        import { createRoot } from 'react-dom/client'
        import { SubagentInspectorPanel } from './src/components/SubagentInspectorPanel'
        const agents = ['sub_one','sa-123abc'].map((id,i) => ({id,name:id,updatedAt:i,status:'done',transcript:[],
          output:'preview '+id,outputTruncated:true,storageTruncated:i===1,callbackTruncated:true}))
        Object.assign(window, { requests: 0, copied: [], tail: 'first',
          pixDesktop: { async writeClipboardText(text){ copied.push(text); return true } },
          async fetch(url) {
            const query = new URLSearchParams(url.split('?')[1])
            if (query.get('sessionFile') !== 'test.jsonl') throw Error('Wrong session')
            const agent = agents.find(a => a.id === query.get('agentId'))
            if (!agent) return Response.json({ agents })
            if (query.get('full') !== '1') return Response.json({agent})
            requests++
            if (window.block) await new Promise(resolve => window.release = resolve)
            return Response.json({agent:{ ...agent, outputTruncated:false, output:'<b>safe</b>'.repeat(5000)+'[REDACTED_SECRET] '+tail }})
          },
        })
        createRoot(document.body).render(<SubagentInspectorPanel sessionFile="test.jsonl" candidateIds={['sa-123abc']} />)
      ` } })
    const html = path.join(profile, 'fixture.html')
    fs.writeFileSync(html, '<!doctype html><meta charset="utf-8"><body><script src="fixture.js"></script>')
    await app.whenReady()
    const window = new BrowserWindow({ show: false, webPreferences: { backgroundThrottling: false } })
    await window.loadFile(html)
    const js = code => window.webContents.executeJavaScript(code)
    const until = async code => {
      for (let i = 0; i < 90; i++) {
        if (await js(code)) return
        await new Promise(resolve => setTimeout(resolve, 25))
      }
      throw Error('Timeout: ' + code)
    }
    await js(`Object.assign(window, { choose: id => { const s = document.querySelector('select'); s.value=id; s.dispatchEvent(new Event('change',{bubbles:true})) },
      text: () => document.querySelector('.pix-sa-result')?.textContent || '',
      action: label => [...document.querySelectorAll('.pix-sa-result button')].find(b => b.textContent === label)?.click() }) && true`)
    await until(`text().includes('复制已保存部分') && text().includes('sa-123abc')`)
    await js(`choose('sub_one')`)
    await until(`text().includes('查看完整结果') && text().includes('已截断')`)
    assert.equal(await js('requests'), 0)
    await js(`action('查看完整结果')`)
    await until(`text().endsWith('[REDACTED_SECRET] first')`)
    assert.equal(await js(`!!document.querySelector('pre b')`), false)
    await js(`tail='latest'; action('复制完整结果')`)
    await until(`copied[0]?.endsWith('[REDACTED_SECRET] latest')`)
    assert.ok(await js('copied[0].length > 50000'))
    await js(`block=true; action('复制完整结果')`)
    await until(`typeof release==='function'`)
    await js(`choose('sa-123abc')`)
    await until(`text().includes('复制已保存部分')`)
    await js('release()')
    assert.equal(await js('copied.length'), 1)
    window.destroy()
  }
  run().then(() => { console.log('Inspector passed'); app.exit(0) }, err => { console.error(err); app.exit(1) })
}
