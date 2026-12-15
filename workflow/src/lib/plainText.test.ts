import { describe, expect, it } from 'vitest'
import { plainText } from './plainText'

describe('plainText', () => {
  it('keeps strings and unwraps stored literal values', () => {
    expect(plainText('Hello')).toBe('Hello')
    expect(plainText({ kind: 'literal', value: 'Hello' })).toBe('Hello')
    expect(plainText({ kind: 'literal', value: { kind: 'literal', value: 'Nested' } })).toBe('Nested')
  })

  it('never returns [object Object]', () => {
    expect(plainText({ kind: 'record_field', field: 'name' })).toBe('')
    expect(plainText(undefined)).toBe('')
    expect(plainText(7)).toBe('7')
  })
})
