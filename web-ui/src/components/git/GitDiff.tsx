import { memo } from 'react'
import { tr } from '../../i18n'

// Only interpret markers *inside* a unified diff hunk. A source line may itself
// begin with ++ or --, while +++/--- file headers are not source changes.
export function diffRows(text: string) {
  let oldLine = 0, newLine = 0, before = 0, after = 0
  const lines = text.split(/\r?\n/)
  if (lines.at(-1) === '') lines.pop()
  return lines.map(line => {
    const hunk = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/.exec(line)
    if (hunk) {
      oldLine = Number(hunk[1]); newLine = Number(hunk[3])
      before = Number(hunk[2] ?? 1); after = Number(hunk[4] ?? 1)
      return { line, kind: 'hunk' }
    }
    if (line.startsWith('-') && before > 0) {
      before--
      return { line, kind: 'del', number: oldLine++ }
    }
    if (line.startsWith('+') && after > 0) {
      after--
      return { line, kind: 'add', number: newLine++ }
    }
    if (line.startsWith(' ') && before > 0 && after > 0) {
      before--; after--; oldLine++
      return { line, kind: 'context', number: newLine++ }
    }
    return { line, kind: 'meta' }
  })
}

export const GitDiff = memo(function GitDiff({ text }: { text: string }) {
  const rows = diffRows(text)
  // Avoid creating hundreds of thousands of DOM nodes for files of empty lines.
  const limit = 12000
  return <pre className="gitw-difftext"><code>
    {rows.slice(0, limit).map(({ kind, line, number }, i) => <span className={`gitw-line gitw-${kind}`} key={i}>
      {number === undefined ? line : <><span className="gitw-lineno" data-number={number}>{line[0]}</span>{line.slice(1)}</>}
    </span>)}
    {rows.length > limit && <span className="gitw-line gitw-meta">{tr('差异较长，仅显示前 12000 行。', 'Diff preview limited to 12,000 lines.')}</span>}
  </code></pre>
})
