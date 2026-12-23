const fs = require('node:fs')
const { fileURLToPath } = require('node:url')
const { boundedPng, MAX_PNG_BYTES } = require('./screenshot.cjs')

const MAX_CLIPBOARD_FILES = 8

/** Parse Win32 DROPFILES (CF_HDROP) buffer into file path strings. */
function parseDropFilesBuffer(buf) {
  if (!Buffer.isBuffer(buf) || buf.length < 20) return []
  const offset = buf.readUInt32LE(0)
  const fWide = buf.readUInt32LE(16) !== 0
  if (offset < 20 || offset >= buf.length) return []
  const payload = buf.subarray(offset)
  const raw = fWide ? payload.toString('utf16le') : payload.toString('latin1')
  const out = []
  for (const part of raw.split('\0')) {
    if (!part) break
    const trimmed = part.trim()
    if (trimmed) out.push(trimmed)
  }
  return out
}

/** Parse Win32 FileNameW (single null-terminated UTF-16LE path) buffer. */
function parseFileNameWBuffer(buf) {
  if (!Buffer.isBuffer(buf) || buf.length < 2) return []
  const text = buf.toString('utf16le')
  const zero = text.indexOf('\0')
  const path = (zero >= 0 ? text.slice(0, zero) : text).trim()
  return path ? [path] : []
}

function parseUriList(text) {
  if (typeof text !== 'string' || !text.trim()) return []
  const out = []
  for (const line of text.split(/\r?\n/)) {
    const s = line.trim()
    if (!s || s.startsWith('#') || !s.toLowerCase().startsWith('file://')) continue
    try { out.push(fileURLToPath(s)) } catch { /* skip malformed URI */ }
  }
  return out
}

function existingFiles(candidates) {
  const seen = new Set()
  const out = []
  for (const item of candidates) {
    if (!item || typeof item !== 'string') continue
    const key = process.platform === 'win32' ? item.toLowerCase() : item
    if (seen.has(key)) continue
    try {
      if (fs.statSync(item).isFile()) {
        seen.add(key)
        out.push(item)
        if (out.length >= MAX_CLIPBOARD_FILES) break
      }
    } catch { /* ignore nonexistent or unreadable entries */ }
  }
  return out
}

function readClipboardAttachment(electron = require('electron')) {
  const { clipboard } = electron
  const paths = []
  if (process.platform === 'win32') {
    for (const fmt of ['CF_HDROP', 'Preferred DropEffect']) {
      if (fmt === 'CF_HDROP') {
        try { paths.push(...parseDropFilesBuffer(clipboard.readBuffer('CF_HDROP'))) } catch {}
      }
    }
    if (!paths.length) {
      try { paths.push(...parseFileNameWBuffer(clipboard.readBuffer('FileNameW'))) } catch {}
    }
  }
  if (!paths.length) {
    try { paths.push(...parseUriList(clipboard.read('text/uri-list'))) } catch {}
  }
  const files = existingFiles(paths)
  if (files.length) return { kind: 'files', paths: files }

  try {
    const image = clipboard.readImage()
    if (image && !image.isEmpty()) {
      const { png, width, height } = boundedPng(image, MAX_PNG_BYTES)
      return { kind: 'image', mimeType: 'image/png', data: png.toString('base64'), width, height }
    }
  } catch { /* fall through to null */ }
  return null
}

module.exports = {
  parseDropFilesBuffer,
  parseFileNameWBuffer,
  parseUriList,
  readClipboardAttachment,
}
