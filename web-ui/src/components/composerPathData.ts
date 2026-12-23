export interface ComposerPath {
  from: number
  to: number
  name: string
  path: string
  raw: string
}

// Fold standalone paths only, not URLs, slash commands or paths inside prose.
export function pastedComposerPaths(text: string): ComposerPath[] {
  const paths: ComposerPath[] = []
  let offset = 0
  for (const line of text.split('\n')) {
    const raw = line.trim()
    const from = offset + line.length - line.trimStart().length
    offset += line.length + 1
    if (!raw) continue
    const quote = raw[0]
    const path = (quote === '"' || quote === "'" || quote === '`') && raw.endsWith(quote)
      ? raw.slice(1, -1) : raw
    const windows = /^(?:[a-z]:[/\\]|\\\\[^\\/]+[/\\][^\\/])/i.test(path)
    const posix = /^\/(?!\/)(?:[^/\s]+\/.+|(?:home|Users|tmp|var|etc|opt|mnt|usr|root|bin|srv|Volumes)\/?$)/.test(path)
    if (!(windows || posix) || /["`<>|\t\r]|:\/\//.test(path)) return []
    const name = path.replace(/[/\\]+$/, '').split(/[/\\]/).at(-1) || path
    paths.push({ from, to: from + raw.length, name, path, raw })
  }
  return paths
}
