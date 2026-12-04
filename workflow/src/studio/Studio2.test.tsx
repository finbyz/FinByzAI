import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { AutomationBuilderPage, AutomationsPage } from './AutomationPages'
import { ApiKeysPage } from './IntegrationPages'
import { ApprovalsPage, RunsPage, UsagePage } from './MonitorPages'

const hub = vi.fn()
vi.mock('../lib/api', () => ({
  hub: (...args: unknown[]) => hub(...args),
  fetchFieldCatalog: async () => ({ fields: [] }),
  searchDoctypes: async () => [],
}))
vi.mock('../components/InspectorHelpers', () => ({ PolicyConditionEditor: () => null }))

const automation = {
  name: 'AA-1', title: 'Qualify leads', primary_doctype: 'Lead', run_as: 'bot@example.com', agent: 'Qualifier', ai_function: '', prompt_template: 'Lead {{ doc.name }}',
  function_input: 'text', when_json: [{ type: 'trigger.document_insert', config: {} }], then_json: [], field_mapping: {}, debounce_seconds: 0, max_runs_per_hour: 0,
  max_concurrent_runs: 0, show_buttons: 0, chain_after: '', chain_max_cost: 0, enabled: 0, status: 'Draft', last_error: null, webhook_url: null, can_write: true,
}

function at(path: string, pattern: string, page: ReactNode) {
  return render(<MemoryRouter initialEntries={[path]}><Routes><Route path={pattern} element={page} /></Routes></MemoryRouter>)
}

beforeEach(() => {
  hub.mockReset()
})

describe('Studio part 2', () => {
  it('lists automations with what starts them and their target', async () => {
    hub.mockResolvedValue([{ name: 'AA-1', title: 'Qualify leads', enabled: 1, status: 'Active', target: 'Qualifier', when: 'A record is created', primary_doctype: 'Lead', runs: 4, last_fired: null, cost_recent: 0.02, last_error: null }])
    at('/automations', '/automations', <AutomationsPage />)
    expect(await screen.findByText('Qualify leads')).toBeTruthy()
    expect(screen.getByText('A record is created')).toBeTruthy()
    expect(screen.getByText('On')).toBeTruthy()
  })

  it('keeps Enable locked until a dry run passes, then saves and enables', async () => {
    hub.mockImplementation(async (method: string) => {
      if (method === 'get_automation') return automation
      if (method === 'automation_options') return { agents: [{ name: 'Qualifier', title: 'Qualifier' }], functions: [], automations: [], users: [{ name: 'bot@example.com', full_name: 'Bot' }] }
      if (method === 'sample_records') return [{ name: 'LEAD-1' }]
      if (method === 'test_automation') return { valid: true, issues: [], prompt: 'Lead LEAD-1', path: [{ node: 'start' }], note: 'Dry run.' }
      if (method === 'save_automation') return automation
      if (method === 'set_automation_enabled') return { ...automation, enabled: 1, status: 'Active' }
      return null
    })
    at('/automations/AA-1', '/automations/:automationId', <AutomationBuilderPage />)
    fireEvent.click(await screen.findByRole('button', { name: /Test and enable/ }))
    const enable = screen.getByRole('button', { name: 'Enable' }) as HTMLButtonElement
    expect(enable.disabled).toBe(true)
    await screen.findByRole('option', { name: 'LEAD-1' })
    fireEvent.change(screen.getByLabelText('Record to test on'), { target: { value: 'LEAD-1' } })
    fireEvent.click(screen.getByRole('button', { name: 'Test on a record' }))
    expect(await screen.findByText(/The test passed/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Enable' }))
    await screen.findByText('Enabled.')
    const calls = hub.mock.calls.map((call) => call[0])
    expect(calls.indexOf('save_automation')).toBeLessThan(calls.indexOf('set_automation_enabled'))
  })

  it('shows a new API key once', async () => {
    hub.mockImplementation(async (method: string) => {
      if (method === 'list_api_keys') return []
      if (method === 'create_api_key') return { name: 'K-1', key: 'fbk_abc.secretpart', key_id: 'fbk_abc' }
      return null
    })
    at('/api-keys', '/api-keys', <ApiKeysPage />)
    fireEvent.click(await screen.findByRole('button', { name: 'New key' }))
    fireEvent.click(screen.getByRole('button', { name: 'Make key' }))
    expect(await screen.findByText('fbk_abc.secretpart')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Done' }))
    await waitFor(() => expect(screen.queryByText('fbk_abc.secretpart')).toBeNull())
  })

  it('asks before the kill switch stops every AI call', async () => {
    hub.mockImplementation(async (method: string) => {
      if (method === 'usage_summary') return { days: 30, group_by: 'engine', groups: [], per_day: [], budgets: [], kill_switch: false, kill_reason: '' }
      return { kill_switch: true, kill_reason: 'x' }
    })
    at('/usage', '/usage', <UsagePage />)
    fireEvent.click(await screen.findByRole('button', { name: 'Stop all AI calls' }))
    expect(hub.mock.calls.some((call) => call[0] === 'set_kill_switch')).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: 'Yes, stop every AI call' }))
    await waitFor(() => expect(hub).toHaveBeenCalledWith('set_kill_switch', { on: 1, reason: '', confirm: 1 }, true))
  })

  it('approves an edited draft as edit and approve', async () => {
    hub.mockImplementation(async (method: string) => {
      if (method === 'approvals_inbox') return { rows: [{ kind: 'workflow', id: 'AP-1', title: 'Send reply', created: '2026-12-04 10:00', draft_text: 'Hello', allow_edit: 1 }] }
      return {}
    })
    at('/approvals', '/approvals', <ApprovalsPage />)
    fireEvent.change(await screen.findByLabelText('Draft'), { target: { value: 'Hello there' } })
    fireEvent.click(screen.getByRole('button', { name: 'Approve with edits' }))
    await waitFor(() => expect(hub).toHaveBeenCalledWith('decide_approval', { approval: 'AP-1', decision: 'edit_and_approve', final_text: 'Hello there', comment: undefined }, true))
  })

  it('filters the runs timeline by kind', async () => {
    hub.mockResolvedValue({ rows: [], has_more: false })
    at('/runs', '/runs', <RunsPage />)
    await screen.findByText('No runs match these filters.')
    fireEvent.change(screen.getByLabelText('Kind'), { target: { value: 'function' } })
    await waitFor(() => expect(hub).toHaveBeenLastCalledWith('monitor_runs', { kind: 'function', start: 0 }))
  })
})
