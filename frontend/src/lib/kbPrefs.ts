export const KB_REFERENCE_AUTO_EXPAND_KEY = 'ia_kb_reference_auto_expand'
export const KB_REFERENCE_PREFS_EVENT = 'kb-reference-prefs-updated'

export function readKbReferenceAutoExpand(): boolean {
  return window.localStorage?.getItem(KB_REFERENCE_AUTO_EXPAND_KEY) !== '0'
}

export function writeKbReferenceAutoExpand(enabled: boolean): void {
  window.localStorage?.setItem(KB_REFERENCE_AUTO_EXPAND_KEY, enabled ? '1' : '0')
  window.dispatchEvent(new Event(KB_REFERENCE_PREFS_EVENT))
}
