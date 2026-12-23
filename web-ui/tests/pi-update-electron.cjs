const assert = require('node:assert/strict')
const { app, BrowserWindow } = require('electron')
const { join } = require('node:path')
const profile = process.env.PIX_PI_PROFILE
if (!profile) throw Error('Run via pi-update.test.mjs')
for (const key of ['userData', 'sessionData']) app.setPath(key, profile)
app.commandLine.appendSwitch('disable-background-networking')
app.whenReady().then(async () => {
  const win = new BrowserWindow({ show: false, useContentSize: true, webPreferences: { sandbox: true, backgroundThrottling: false } })
  const js = code => win.webContents.executeJavaScript(code)
  const click = label => js(`Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim() === '${label}').click()`)
  const until = async code => {
    for (let i = 0; i < 80; i++) {
      if (await js(code)) return
      await new Promise(resolve => setTimeout(resolve, 30))
    }
    throw Error(`Timeout: ${code} ${await js('document.body.innerText')}`)
  }
  async function preview(mode) {
    for (const width of [1170, 820, 390]) {
      win.setContentSize(width, 720)
      await js(`document.documentElement.dataset.theme = '${width === 820 ? 'light' : 'dark'}'`)
      await new Promise(resolve => setTimeout(resolve, 120))
      const overflow = await js(`['dialog','.pix-dialog-body','.pi-update','.pi-actions'].filter(sel => {
        const node = document.querySelector(sel); return node.scrollWidth > node.clientWidth + 1
      })`)
      assert.deepEqual(overflow, [], `overflow at ${width} ${mode}`)
      const path = process.env.PIX_PI_PREVIEW
      if (path) {
        const rect = await js(`(() => { const {x,y,width,height} = document.querySelector('dialog').getBoundingClientRect(); return { x:Math.floor(x)-3,y:Math.floor(y)-3,width:Math.ceil(width)+6,height:Math.ceil(height)+6 } })()`)
        require('node:fs').writeFileSync(join(path, `${mode}-${width}.png`), (await win.webContents.capturePage(rect)).toPNG())
      }
    }
  }
  await win.loadFile(join(profile, 'index.html'))
  await until(`document.body.innerText.includes('回退旧版')`)
  await click('回退旧版')
  await until(`document.querySelector('.pi-update .dsw-surface-card select')?.options.length === 3`)
  assert.deepEqual(await js(`Array.from(document.querySelectorAll('.dsw-surface-card option'), o => o.value)`), ['', '1.10.0', '1.9.0'])
  assert.equal(await js(`document.querySelector('input').value`), '1.10.0')
  await preview('rollback')
  await click('取消')
  assert.deepEqual(await js('installs'), [])
  await click('回退旧版')
  await click('确认回退')
  await until(`window.updated === '1.10.0' && document.body.innerText.includes('已回退')`)
  assert.deepEqual(await js('installs'), [{ registry: 'https://registry.npmjs.org/', rollback_to: '1.10.0', from_version: '1.11.0', confirm: true }])
  await js(`window.snapshot = {local:'1.10.0', latest:'1.11.0', needs_update:true}; true`)
  await click('重新检查')
  await until(`document.body.innerText.includes('立即更新')`)
  await preview('update')
  await js(`window.snapshot.missing_chunks = ['openai-responses-B2B72AXS.js']; true`)
  await click('重新检查')
  await until(`document.querySelector('[role=alert]')?.textContent.includes('openai-responses-B2B72AXS.js')`)
  console.log('Rollback UI passed')
  app.exit(0)
}).catch(error => { console.error(error); app.exit(1) })
