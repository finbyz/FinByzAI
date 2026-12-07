import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'
import type { ConditionExpression } from '../types'

const mocks = vi.hoisted(() => ({ searchLink: vi.fn().mockResolvedValue([{ value: 'Solar contacts', label: 'Solar contacts' }]) }))
vi.mock('../lib/api', async (importOriginal) => ({ ...await importOriginal<typeof import('../lib/api')>(), searchLink: mocks.searchLink }))

import { RecordFilterGroupsEditor } from './Inspector'

describe('record criteria with the shared segment engine', () => {
  it('lets the author select a segment of the same object type and open its full filter editor', async () => {
    const changed = vi.fn()
    function Editor() {
      const [value, setValue] = useState<ConditionExpression | null>(null)
      return <RecordFilterGroupsEditor value={value} fields={[]} primaryDoctype="Contact" onChange={(next) => { setValue(next); changed(next) }} />
    }
    render(<Editor />)
    fireEvent.click(screen.getByRole('button', { name: 'Use segment filters' }))
    fireEvent.focus(screen.getByRole('combobox', { name: 'Segment criteria' }))
    fireEvent.change(screen.getByRole('combobox', { name: 'Segment criteria' }), { target: { value: 'Solar' } })
    fireEvent.click(await screen.findByRole('option', { name: /Solar contacts/ }))
    await waitFor(() => expect(changed).toHaveBeenLastCalledWith({ kind: 'predicate', field: 'name', operator: 'in_segment', value: 'Solar contacts' }))
    expect(mocks.searchLink).toHaveBeenCalledWith('Reach Segment', expect.any(String), expect.objectContaining({ filters: { audience_doctype: 'Contact', archived: 0, segment_type: 'Active' } }))
    expect(screen.getByRole('link', { name: 'Open segment filters' })).toHaveAttribute('href', '/app/reach-segment/Solar%20contacts')
    fireEvent.click(screen.getByRole('button', { name: 'Clear' }))
    expect(changed).toHaveBeenLastCalledWith(null)
  })
})
