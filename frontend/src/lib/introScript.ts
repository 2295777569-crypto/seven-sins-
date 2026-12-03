export const INTRO_SCRIPT_PREFIX = 'intro-script'

export const INTRO_SUPPORTED_EXTS = ['.md', '.txt', '.docx', '.pdf'] as const
export const INTRO_HINT_ENABLED_KEY = 'ia_intro_hint_enabled'

export function readIntroHintEnabled(): boolean {
  return window.localStorage?.getItem(INTRO_HINT_ENABLED_KEY) !== '0'
}

export function writeIntroHintEnabled(enabled: boolean): void {
  window.localStorage?.setItem(INTRO_HINT_ENABLED_KEY, enabled ? '1' : '0')
  window.dispatchEvent(new Event('intro-hint-prefs-updated'))
}

export interface IntroHighlightSegment {
  text: string
  highlighted: boolean
}

export function introDocName(path: string): string {
  return path.split('/').pop() || path
}

export function introDocExt(path: string): string {
  const name = introDocName(path).toLowerCase()
  const dot = name.lastIndexOf('.')
  return dot >= 0 ? name.slice(dot) : ''
}

export function introFileSupported(file: File): boolean {
  const name = file.name.toLowerCase()
  return INTRO_SUPPORTED_EXTS.some((ext) => name.endsWith(ext))
}

export function formatIntroSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

export function introTermsFromSection(sectionPath: string): string[] {
  return sectionPath
    .split(/[>/·：:|，,。\s]+/)
    .map((term) => term.trim())
    .filter((term) => term.length >= 2)
    .slice(0, 6)
}

export function splitIntroHighlights(text: string, terms: string[]): IntroHighlightSegment[] {
  const uniqueTerms = Array.from(
    new Set(terms.map((term) => term.trim()).filter((term) => term.length >= 2)),
  ).slice(0, 8)
  if (!uniqueTerms.length) return [{ text, highlighted: false }]

  const escaped = uniqueTerms.map((term) => term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
  const matcher = new RegExp(`(${escaped.join('|')})`, 'gi')
  const lowered = new Set(uniqueTerms.map((term) => term.toLowerCase()))

  return text
    .split(matcher)
    .filter((part) => part.length > 0)
    .map((part) => ({
      text: part,
      highlighted: lowered.has(part.toLowerCase()),
    }))
}
