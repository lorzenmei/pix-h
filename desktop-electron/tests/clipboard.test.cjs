const assert = require('node:assert/strict')
const { test } = require('node:test')
const { parseDropFilesBuffer, parseFileNameWBuffer, parseUriList } = require('../clipboard_paste.cjs')

function makeDropFiles(paths, wide = true) {
  const header = Buffer.alloc(20)
  header.writeUInt32LE(20, 0)
  header.writeUInt32LE(wide ? 1 : 0, 16)
  const joined = paths.join('\0') + '\0\0'
  const body = Buffer.from(joined, wide ? 'utf16le' : 'latin1')
  return Buffer.concat([header, body])
}

test('parseDropFilesBuffer decodes multiple Windows Explorer UTF-16LE paths including Unicode and spaces', () => {
  const files = ['C:\\Users\\dev\\文档\\设计方案 v2.pdf', 'D:\\work\\demo.py']
  assert.deepEqual(parseDropFilesBuffer(makeDropFiles(files, true)), files)
  assert.deepEqual(parseDropFilesBuffer(makeDropFiles(['C:\\tmp\\a.txt'], false)), ['C:\\tmp\\a.txt'])
  assert.deepEqual(parseDropFilesBuffer(Buffer.alloc(10)), [])
})

test('parseFileNameWBuffer and parseUriList handle single paths cleanly', () => {
  const buf = Buffer.from('C:\\docs\\report.docx\0trailing', 'utf16le')
  assert.deepEqual(parseFileNameWBuffer(buf), ['C:\\docs\\report.docx'])
  const uris = parseUriList('# comment\nfile:///C:/Users/test/a%20b.txt\nhttps://example.com')
  assert.equal(uris.length, 1)
  assert.match(uris[0], /a b\.txt$/)
})
