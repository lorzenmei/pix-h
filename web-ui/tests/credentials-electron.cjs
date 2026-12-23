// Run with node --test web-ui/tests/credentials.test.mjs
const assert = require('node:assert/strict')
const {app, BrowserWindow} = require('electron')
const {buildSync} = require('esbuild')
const fs = require('node:fs')
const path = require('node:path')
const profile = process.env.PIX_CREDENTIAL_PROFILE
if (!profile) throw Error('Run via credentials.test.mjs')
for (const key of ['userData', 'sessionData']) app.setPath(key, profile)
app.commandLine.appendSwitch('disable-background-networking')
const wait = ms => new Promise(resolve => setTimeout(resolve, ms))

async function run() {
  const root = path.join(__dirname, '..')
  buildSync({absWorkingDir: root, entryPoints: ['tests/credentials-fixture.tsx'], jsx: 'automatic', bundle: true, outdir: profile,
    external: ['*.woff2', '*.png', '*.svg']})
  const html = path.join(profile, 'index.html')
  fs.writeFileSync(html, '<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="credentials-fixture.css"><div id="root"></div><script src="credentials-fixture.js"></script>')
  await app.whenReady()
  const win = new BrowserWindow({width: 1170, height: 940, useContentSize: true, show: false, webPreferences: {sandbox: true}})
  const js = code => win.webContents.executeJavaScript(code)
  const until = async code => {
    for (let i = 0; i < 80; i++) {
      if (await js(code)) return
      await wait(40)
    }
    throw Error(`Timeout: ${code}\n${await js('document.body.innerText.slice(0, 500)')}`)
  }
  const click = css => js(`document.querySelector('${css}').click()`)
  const fill = (css, value) => js(`(()=>{const input=document.querySelector('${css}');
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input, ${JSON.stringify(value)});
    input.dispatchEvent(new Event('input',{bubbles:true}))})()`)
  await win.loadFile(html)
  await until(`document.querySelectorAll('.cred-model').length === 122`)
  for (const [width, height] of [[1170, 940], [820, 690], [390, 780]]) {
    win.setContentSize(width, height)
    await wait(180)
    const overflow = await js(`['dialog','.credentials','aside','main','footer','form'].filter(s=>{
      const e=document.querySelector(s); return e.scrollWidth>e.clientWidth+1})`)
    assert.deepEqual(overflow, [], `Overflow at ${width}: ${overflow}`)
    if (width > 720) assert.ok(await js('document.querySelector("footer").getBoundingClientRect().bottom <= innerHeight'))
    if (process.env.PIX_CREDENTIAL_PREVIEW) fs.writeFileSync(path.join(process.env.PIX_CREDENTIAL_PREVIEW, `credentials-${width}.png`), (await win.webContents.capturePage()).toPNG())
  }
  win.setContentSize(1080, 840)
  await fill('.cred-models input[type=search]', 'vision')
  await until(`document.querySelectorAll('.cred-model').length === 2`)
  await click('.cred-models .cred-link:nth-of-type(2)')
  await click('form button[type=submit]')
  await until(`writes.length===1 && !document.querySelector('.credentials').disabled`)
  assert.deepEqual(await js('writes[0].body.changes.map(m => m.id)'), ['flagship', 'vision-mini'])
  await click('.cred-add')
  assert.equal(await js(`document.querySelector('form input').value`), 'custom-2')
  await fill('form > label input', 'https://new.example.test/v1')
  await fill('#cred-key', 'demo-input')
  await click('aside nav button:last-child')
  assert.equal(await js(`document.querySelector('#cred-key').value`), 'demo-input')
  await click('main > .cred-row button')
  await until(`document.querySelector('.cred-status').textContent.includes('目录可访问')`)
  assert.equal(await js(`document.querySelectorAll('.cred-model').length`), 0)
  await click('.cred-models .dsw-btn-secondary')
  await until(`document.querySelectorAll('.cred-model').length===2`)
  await fill('.cred-models .cred-input-row input', 'example-c,example-b')
  await click('.cred-models .cred-input-row button')
  await click('form button[type=submit]')
  await until(`document.querySelector('main h2').textContent==='custom-2' && !document.querySelector('.credentials').disabled`)
  assert.equal(await js(`document.querySelector('#cred-key').value`), '')
  assert.equal(await js(`writes.at(-1).body.models`), 'example-c,example-a,example-b')
  await click('.cred-model button')
  await until(`document.querySelector('footer select').selectedOptions[0].textContent==='example-c (custom-2)'`)
  win.destroy()
  console.log('Credentials UI passed')
}
run().then(() => app.exit(0), err => {console.error(err); app.exit(1)})

