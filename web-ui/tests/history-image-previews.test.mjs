import test from 'node:test'
import assert from 'node:assert/strict'
import { build } from 'esbuild'
import { fileURLToPath } from 'node:url'

// Historical user screenshots must survive a conversation switch: pi persists PNG screenshots and
// JPEG/WebP attachments, and the old loader only accepted `image/png` blocks (so a 3-shot message
// showed just the first PNG after reopening the chat).
const { outputFiles } = await build({
  stdin: {
    contents: `export { normalizeHistoryMessages } from './api/chat';`,
    resolveDir: fileURLToPath(new URL('../src/', import.meta.url)),
  },
  bundle: true,
  write: false,
  format: 'cjs',
  platform: 'node',
})
const mod = { exports: {} }
new Function('module', 'exports', 'require', outputFiles[0].text)(
  mod, mod.exports, (await import('node:module')).createRequire(import.meta.url))
const { normalizeHistoryMessages } = mod.exports

const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='
const jpeg = '/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q=='
const webp = 'UklGRiIAAABXRUJQVlA4IBYAAAAwAQCdASoBAAEAAUAmJQBOgCHwAP7/9k='

const userMessage = (blocks) => ({
  role: 'user', content: blocks, timestamp: 1700000000000, entry_id: 'e1',
})

test('keeps all three screenshots (png + jpeg + jpeg) after history normalization', () => {
  const messages = normalizeHistoryMessages([userMessage([
    { type: 'text', text: '这三张截图' },
    { type: 'image', mimeType: 'image/png', data: png },
    { type: 'image', mimeType: 'image/jpeg', data: jpeg },
    { type: 'image', mimeType: 'image/jpeg', data: jpeg },
  ])])
  assert.equal(messages.length, 1)
  assert.equal(messages[0].role, 'user')
  assert.deepEqual(messages[0].imagePreviews, [
    `data:image/png;base64,${png}`,
    `data:image/jpeg;base64,${jpeg}`,
    `data:image/jpeg;base64,${jpeg}`,
  ])
})

test('accepts webp/aliased mediaType and already-built data urls', () => {
  const messages = normalizeHistoryMessages([userMessage([
    { type: 'image', mediaType: 'image/webp', data: webp },
    { type: 'image', mimeType: 'image/png', data: `data:image/png;base64,${png}` },
  ])])
  assert.deepEqual(messages[0].imagePreviews, [
    `data:image/webp;base64,${webp}`,
    `data:image/png;base64,${png}`,
  ])
})

test('still rejects non-image and malformed payloads', () => {
  const messages = normalizeHistoryMessages([userMessage([
    { type: 'text', text: 'hi' },
    { type: 'image', mimeType: 'image/png', data: 'not base64 !!' },
    { type: 'image', mimeType: 'application/pdf', data: jpeg },
    { type: 'image', mimeType: 'image/jpeg', data: jpeg },
  ])])
  assert.deepEqual(messages[0].imagePreviews, [`data:image/jpeg;base64,${jpeg}`])
})
