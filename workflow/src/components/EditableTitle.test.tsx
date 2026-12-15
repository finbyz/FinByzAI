import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { EditableTitle } from './EditableTitle'

const call = vi.fn()
vi.mock('../lib/api', () => ({
  call: (...args: unknown[]) => call(...args),
  mutationEnvelope: (workflowId: string, payload: Record<string, unknown>) => ({ envelope: { workflow_id: workflowId, payload } }),
}))

describe('EditableTitle', () => {
  beforeEach(() => { call.mockReset() })

  it('renames the workflow on Enter and tells the Desk page', async () => {
    call.mockResolvedValue({ title: 'Qualified leads' })
    const post = vi.spyOn(window.parent, 'postMessage')
    render(<EditableTitle workflowId="AWF-1" title="Old name" />)
    fireEvent.click(screen.getByTitle('Click to rename this workflow'))
    const input = screen.getByLabelText('Workflow name')
    fireEvent.change(input, { target: { value: 'Qualified leads' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Qualified leads' })).toBeTruthy())
    expect(call).toHaveBeenCalledWith('rename_workflow', { envelope: { workflow_id: 'AWF-1', payload: { title: 'Qualified leads' } } }, true)
    expect(post).toHaveBeenCalledWith({ type: 'workflow-renamed', workflow: 'AWF-1', title: 'Qualified leads' }, window.location.origin)
  })

  it('shows the server message and keeps the old name when renaming fails', async () => {
    call.mockRejectedValue(new Error('Your account cannot do this.'))
    render(<EditableTitle workflowId="AWF-1" title="Old name" />)
    fireEvent.click(screen.getByTitle('Click to rename this workflow'))
    const input = screen.getByLabelText('Workflow name')
    fireEvent.change(input, { target: { value: 'New' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(screen.getByRole('alert').textContent).toBe('Your account cannot do this.'))
  })
})
