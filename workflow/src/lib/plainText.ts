/** Text of a step setting that may be stored as a plain string or as a wrapped value such as { kind: 'literal', value }. */
export function plainText(value: unknown): string {
  if (value === null || value === undefined) return ''
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (Array.isArray(value)) return value.map(plainText).filter(Boolean).join(' ')
  if (typeof value === 'object') {
    const wrapped = value as Record<string, unknown>
    if ('value' in wrapped) return plainText(wrapped.value)
    if ('text' in wrapped) return plainText(wrapped.text)
  }
  return ''
}
