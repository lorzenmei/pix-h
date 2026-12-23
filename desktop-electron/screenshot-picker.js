const picker = window.pixScreenshotPicker
const el = id => document.getElementById(id)
const stage = el('stage')
const surface = el('surface')
const snapshot = el('snapshot')
const selection = el('selection')
const monitor = el('monitor')
const full = el('full')
const attach = el('attach')
let frame, rect, drag
let selected = -1
let generation = 0

function fitSnapshot() {
  if (!frame) return
  const ratio = Math.min(stage.clientWidth / frame.width, stage.clientHeight / frame.height)
  surface.style.width = `${frame.width * ratio}px`
  surface.style.height = `${frame.height * ratio}px`
}
new ResizeObserver(fitSnapshot).observe(stage)

function drawRect(next) {
  rect = next
  const visible = Boolean(next && next[2] > next[0] && next[3] > next[1])
  attach.disabled = !visible || Boolean(drag)
  selection.hidden = !visible
  surface.classList.toggle('selecting', visible)
  if (!visible) return
  const [left, top, right, bottom] = rect
  selection.style.left = `${left * 100}%`
  selection.style.top = `${top * 100}%`
  selection.style.width = `${(right - left) * 100}%`
  selection.style.height = `${(bottom - top) * 100}%`
  el('dimensions').textContent = `${Math.ceil(right * frame.width) - Math.floor(left * frame.width)} × ${Math.ceil(bottom * frame.height) - Math.floor(top * frame.height)}`
}

async function showFrame(index) {
  const request = ++generation
  selected = index
  frame = drag = null
  snapshot.removeAttribute('src')
  surface.hidden = full.disabled = true
  drawRect(null)
  try {
    const next = await picker.frame(index)
    if (generation !== request) return
    if (!next) return picker.cancel()
    snapshot.src = next.url
    await snapshot.decode()
    if (generation !== request) return
    frame = next
    fitSnapshot()
    surface.hidden = full.disabled = false
  } catch {
    if (generation === request) picker.cancel()
  }
}

function point(event) {
  const { left, top, width, height } = surface.getBoundingClientRect()
  const clamp = n => Math.min(1, Math.max(0, n))
  return [clamp((event.clientX - left) / width), clamp((event.clientY - top) / height)]
}
function dragRect(event) {
  const [x, y] = point(event)
  const [sx, sy] = drag.start
  return [Math.min(sx, x), Math.min(sy, y), Math.max(sx, x), Math.max(sy, y)]
}
surface.addEventListener('pointerdown', event => {
  if (!frame || event.button !== 0 || drag) return
  drag = { id: event.pointerId, start: point(event) }
  surface.setPointerCapture(event.pointerId)
  drawRect(null)
})
surface.addEventListener('pointermove', event => {
  if (drag?.id === event.pointerId) drawRect(dragRect(event))
})
surface.addEventListener('pointerup', event => {
  if (drag?.id !== event.pointerId) return
  const next = dragRect(event)
  drag = null
  const bounds = surface.getBoundingClientRect()
  drawRect((next[2] - next[0]) * bounds.width >= 6 && (next[3] - next[1]) * bounds.height >= 6 ? next : null)
})
surface.addEventListener('lostpointercapture', event => {
  if (drag?.id !== event.pointerId) return
  drag = null
  drawRect(null)
})
function selectFull() { if (frame && !drag) drawRect([0, 0, 1, 1]) }
surface.addEventListener('dblclick', selectFull)
full.addEventListener('click', selectFull)
el('cancel').addEventListener('click', () => picker.cancel())
attach.addEventListener('click', () => { if (frame && rect && !drag) picker.commit(selected, rect) })
monitor.addEventListener('change', () => { void showFrame(Number(monitor.value)) })

async function init() {
  const info = await picker.info()
  if (!info) return picker.cancel()
  document.documentElement.dataset.theme = info.theme === 'light' ? 'light' : 'dark'
  const english = info.language === 'en'
  if (english) {
    document.documentElement.lang = 'en'
    document.title = 'Pix Screenshot'
    const labels = { title: 'Capture Screenshot & Insert', hint: 'Drag to select a region. Double-click for the whole screen; Esc to cancel.',
      'monitor-title': 'Display', full: 'Select whole screen', cancel: 'Cancel', attach: 'Insert image' }
    for (const [id, label] of Object.entries(labels)) el(id).textContent = label
  }
  for (let index = 0; index < info.count; index++) {
    monitor.add(new Option(english ? `Display ${index + 1}` : `显示器 ${index + 1}`, String(index)))
  }
  monitor.value = String(info.selected)
  el('monitor-label').hidden = info.count < 2
  await showFrame(info.selected)
}
void init().catch(() => picker.cancel())
