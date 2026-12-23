const assert = require('node:assert/strict')
const { app, BrowserWindow, session } = require('electron')
const { PIX_MARKET_ORIGIN: origin, PIX_MARKET_PROFILE: profile } = process.env
if (!profile || !/^http:\/\/127\.0\.0\.1:\d+\/$/.test(origin)) throw Error('Run via tests.test_dsh_market_adapter')
for (const k of ['userData', 'sessionData', 'crashDumps']) app.setPath(k, profile)
app.commandLine.appendSwitch('disable-background-networking')
const timer = setTimeout(() => app.exit(2), 25000)
async function run() {
  await app.whenReady()
  session.defaultSession.webRequest.onBeforeRequest((details, done) => done({ cancel: !details.url.startsWith(origin) }))
  const win = new BrowserWindow({ width: 1280, height: 850, show: false, webPreferences: { sandbox: true, contextIsolation: true } })
  const js = code => win.webContents.executeJavaScript(code)
  const until = async predicate => {
    for (let i = 0; i < 110; ++i) {
      if (await js(predicate)) return
      await new Promise(resolve => setTimeout(resolve, 45))
    }
    throw Error(`Timeout: ${predicate} / ${await js('document.body.innerText.slice(0,1200)')}`)
  }
  const click = async label => {
    const btn = `[...document.querySelectorAll('main button')].find(x=>x.textContent.trim()===${JSON.stringify(label)})`
    await until(`!!${btn}`)
    await js(`${btn}.click()`)
  }
  try {
    await win.loadURL(origin)
    const panel = `document.querySelector('[data-dsh-panel="dsh-market"]')`
    await until(`!!${panel}`)
    await js(`${panel}.click()`)
    await until(`document.querySelector('main')?.innerText.includes('Pix 精选')`)
    await click('已装')
    await until(`document.querySelector('main').innerText.includes('Pix Port')`)
    await click('管理')
    await until(`document.querySelector('#request').textContent.includes('web:pix-port')`)
    await click('搜索')
    await until(`!!document.querySelector('main input')`)
    await js(`document.querySelector('main input').focus();document.execCommand('insertText',false,'@dsh-market/plugin')`)
    await until(`document.querySelector('main').innerText.includes('DSH Market · Community')`)
    await until(`[...document.querySelectorAll('main button')].filter(x=>x.textContent.trim()==='收藏').length === 2`)
    await js(`[...document.querySelectorAll('main button')].filter(x=>x.textContent.trim()==='收藏')[1].click()`)
    await click('在 Pix 中预检')
    await until(`!!document.querySelector('[data-install-plan="@dsh-market/plugin"]')`)
    assert.equal(await js('document.body.dataset.installed'), undefined)
    await click('收藏')
    await until(`document.querySelector('main').innerText.includes('DSH Market · Community')`)
    await js(`document.querySelector('main button[aria-label="关闭"]').click()`)
    await until(`!document.querySelector('main')`)
    console.log('DSH Market passed')
  } finally { win.destroy() }
}
run().then(() => { clearTimeout(timer); app.exit(0) }, err => { console.error(err); app.exit(1) })
