export interface ComposerCapabilities {
  text: boolean
  image: boolean
  pdf_native: boolean
  audio_native: boolean
  video_native: boolean
}

export interface ComposerSkillItem {
  name: string
  title: string
  description: string
  icon: string
}

export interface ComposerAddContext {
  caps: ComposerCapabilities
  supports_image: boolean
  has_vision_analyzer: boolean
  badges: string[]
  cap_summary: string
  featured_skills: ComposerSkillItem[]
  local_skills: ComposerSkillItem[]
}

export const FEATURED_SKILLS: readonly ComposerSkillItem[] = [
  { name: 'computer-use', title: 'Computer Use', description: 'Control Windows desktop apps and UI', icon: 'monitor' },
  { name: 'documents', title: 'Documents', description: 'Create and edit documents', icon: 'file-text' },
  { name: 'pdf', title: 'PDF', description: 'Read, create, and verify PDFs', icon: 'file-text' },
  { name: 'spreadsheets', title: 'Spreadsheets', description: 'Create and edit spreadsheets', icon: 'file-spreadsheet' },
  { name: 'presentations', title: 'Presentations', description: 'Create and edit presentations', icon: 'presentation' },
  { name: 'visualize', title: 'Visualize', description: 'Create visualizations and interactive tools', icon: 'bar-chart' },
  { name: 'imagegen', title: 'ImageGen', description: 'Generate or edit raster images', icon: 'palette' },
]

export function defaultComposerAddContext(): ComposerAddContext {
  return {
    caps: { text: true, image: true, pdf_native: true, audio_native: true, video_native: true },
    supports_image: true,
    has_vision_analyzer: false,
    badges: ['Vision ✓', 'PDF ✓', 'Audio ✓', 'Video ✓'],
    cap_summary: 'Vision ✓ · PDF ✓ · Audio ✓ · Video ✓',
    featured_skills: FEATURED_SKILLS.map(item => ({ ...item })),
    local_skills: [],
  }
}

export function insertModePrefix(draft: string, mode: 'goal' | 'plan'): string {
  const rest = draft.replace(/^\s*\$(?:goal|plan)(?:\s+|$)/, '')
  return `$${mode} ${rest}`
}

export function insertSkillPrefix(draft: string, skillName: string): string {
  const clean = skillName.trim()
  if (!clean) return draft
  const prefix = `/${clean} `
  if (draft.startsWith(prefix)) return draft
  return prefix + draft.trimStart()
}

export function appendFolderPath(draft: string, folderPath: string): string {
  const cleaned = folderPath.trim()
  if (!cleaned) return draft
  const sep = draft && !draft.endsWith('\n') ? '\n' : ''
  return `${draft}${sep}\`${cleaned}\`\n`
}
