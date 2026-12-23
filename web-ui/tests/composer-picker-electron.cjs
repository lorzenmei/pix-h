const assert = require('node:assert/strict')
const path = require('node:path')
const { app, BrowserWindow } = require('electron')

const profile = process.env.PIX_PICKER_FIXTURE
if (!profile) throw new Error('Run using composer-picker.test.mjs')
for (const key of ['userData', 'sessionData', 'crashDumps']) app.setPath(key, profile)
app.commandLine.appendSwitch('disable-background-networking')

const delay = (ms = 30) => new Promise(resolve => setTimeout(resolve, ms))
const trigger = '.pix-model-trigger'
const search = '.pix-model-search input'
const popup = '[role="dialog"]'
const draft = 'Existing\ndraft'
const selector = value => `document.querySelector(${JSON.stringify(value)})`

async function verify() {
  await app.whenReady()
  const window = new BrowserWindow({ useContentSize: true, width: 500, height: 480, show: false, webPreferences: { sandbox: true } })
  await window.loadFile(path.join(profile, 'index.html'))
  window.show()
  window.focus()
  const js = async expression => {
    const result = await window.webContents.executeJavaScript(`(() => {
      try { return { value: (0, eval)(${JSON.stringify(expression)}) }; }
      catch (error) { return { error: String(error) }; }
    })()`)
    if (result.error) throw new Error(`${result.error}\n${expression}`)
    return result.value
  }
  const click = async query => { await js(`${selector(query)}.click()`); await delay() }
  const key = async (query, value) => {
    await js(`${selector(query)}.dispatchEvent(new KeyboardEvent('keydown', { key: ${JSON.stringify(value)}, bubbles: true, cancelable: true }))`)
    await delay()
  }
  const change = async (query, value, element = 'Input') => {
    await js(`Object.getOwnPropertyDescriptor(HTML${element}Element.prototype, 'value').set.call(${selector(query)}, ${JSON.stringify(value)});
      ${selector(query)}.dispatchEvent(new Event('${element === 'Select' ? 'change' : 'input'}', { bubbles: true }))`)
    await delay()
  }
  for (let i = 0; i < 50 && !await js(`!!${selector(trigger)}`); i++) await delay()
  assert.match(await js(`${selector(trigger)}.textContent`), /gpt-main · openai/)
  assert.equal(await js(`!!${selector(popup)}`), false)
  await key(trigger, 'ArrowDown')
  assert.equal(await js(`document.activeElement === ${selector(search)}`), true)
  assert.equal(await js(`${selector(trigger)}.getAttribute('aria-expanded')`), 'true')
  assert.equal(await js(`(() => {
    const rect = ${selector(popup)}.getBoundingClientRect();
    return rect.left >= 8 && rect.right <= document.documentElement.clientWidth - 8 && rect.bottom < ${selector(trigger)}.getBoundingClientRect().top;
  })()`), true)
  const searchTop = await js(`${selector(search)}.getBoundingClientRect().top`)
  assert.equal(await js(`(() => { const scroller = document.querySelector('.pix-model-scroll'); scroller.scrollTop = scroller.scrollHeight; return scroller.scrollTop > 0; })()`), true)
  assert.equal(await js(`${selector(search)}.getBoundingClientRect().top`), searchTop)
  await js(`document.querySelector('.pix-model-scroll').scrollTop = 0`)

  assert.equal(await js(`(${selector('[data-model-column="star"]')} != null)`), true)
  const mainStar = '.pix-model-group[aria-label="openai"] .pix-model-star'
  const fallbackStar = '.pix-model-group[aria-label="anthropic"] .pix-model-star'
  assert.equal(await js(`${selector(`${mainStar} [data-star]`)}.dataset.star`), 'full')
  assert.equal(await js(`${selector(`${fallbackStar} [data-star]`)}.dataset.star`), 'half')
  assert.equal(await js(`${selector('button[title="vision (openai)"]')}.previousElementSibling.querySelector('svg').dataset.star`), 'outline')
  await click(fallbackStar)
  assert.equal(await js(`document.querySelectorAll('.pix-model-star-actions button').length`), 2)
  await click('.pix-model-star-actions button:last-child')
  assert.equal(await js(`${selector(`${fallbackStar} [data-star]`)}.dataset.star`), 'outline')
  assert.equal(await js(`${selector(`${mainStar} [data-star]`)}.dataset.star`), 'full')
  await click('.pix-model-star-actions button:last-child')
  assert.equal(await js(`${selector(`${fallbackStar} [data-star]`)}.dataset.star`), 'half')
  await click(fallbackStar)

  await click('[role="switch"]')
  assert.equal(await js(`${selector('[role="switch"]')}.getAttribute('aria-checked')`), 'true')
  await click('.pix-model-tools details summary')
  assert.equal(await js(`Array.from(document.querySelectorAll('[role="radiogroup"] input'), input => input.value).join(',')`), 'off,medium,high')
  await click('input[value="high"][type="radio"]')
  assert.match(await js(`${selector(trigger)}.getAttribute('aria-label')`), /high · Boost/)
  await click('.pix-model-tools details summary')
  await click('.pix-model-tools details:last-child summary')
  const media = '.pix-model-modalities select:first-of-type'
  assert.equal(await js(`${selector(media)}.options.length`), 2)
  await change(media, '', 'Select')
  assert.equal(await js(`${selector(media)}.value`), '')
  const audio = '.pix-model-modalities fieldset:nth-child(2) > select'
  assert.equal(await js(`${selector(audio)}.options.length`), 1)
  await change('.pix-model-asr select', 'voice', 'Select')
  await click('.pix-model-asr button')
  assert.equal(await js(`${selector(audio)}.options.length`), 2)
  assert.equal(await js(`${selector(audio)}.value`), '', 'metadata verification never selects an audio provider')
  await change(audio, JSON.stringify(['voice', 'transcribe']), 'Select')
  assert.match(await js(`${selector(audio)}.selectedOptions[0].textContent`), /ASR/)

  await change(search, 'not in the catalog')
  assert.equal(await js(`document.querySelectorAll('.pix-model-option').length`), 0)
  assert.equal(await js(`!!document.querySelector('[role="status"]')`), true)
  await key(search, 'Enter')
  assert.equal(await js(`!!${selector(popup)}`), true)
  await change(search, 'ANTHROPIC fallback')
  assert.equal(await js(`document.querySelectorAll('.pix-model-option').length`), 1)
  await key(search, 'ArrowDown')
  assert.equal(await js(`document.activeElement.textContent`), 'Claude Fallback')
  await key('.pix-model-option', 'ArrowUp')
  assert.equal(await js(`document.activeElement === ${selector(search)}`), true)
  await key(search, 'Enter')
  assert.equal(await js(`!!${selector(popup)}`), false)
  assert.equal(await js(`document.activeElement === ${selector(trigger)}`), true)
  assert.match(await js(`${selector(trigger)}.textContent`), /claude-fallback · anthropic/)
  assert.equal(await js(`!!document.querySelector('form[data-submitted]')`), false)
  assert.equal(await js(`${selector('textarea')}.value`), draft)

  await click('#shortcut')
  assert.equal(await js(`document.activeElement === ${selector(search)}`), true)
  assert.equal(await js(`!!${selector('[role="switch"]')}`), false)
  await key(search, 'Escape')
  assert.equal(await js(`document.activeElement === ${selector(trigger)}`), true)
  await click(trigger)
  assert.equal(await js(`document.activeElement === ${selector(search)}`), true)
  await js(`${selector('textarea')}.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true })); ${selector('textarea')}.focus()`)
  await delay()
  assert.equal(await js(`!!${selector(popup)}`), false)
  assert.equal(await js(`document.activeElement === ${selector('textarea')}`), true)
  assert.equal(await js(`${selector('textarea')}.value`), draft)
}

const timeout = setTimeout(() => { console.error('Picker fixture timed out'); app.exit(1) }, 15_000)
verify().then(() => { clearTimeout(timeout); console.log('Picker fixture passed'); app.exit(0) },
  error => { clearTimeout(timeout); console.error(error); app.exit(1) })
