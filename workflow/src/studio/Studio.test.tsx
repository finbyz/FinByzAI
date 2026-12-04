import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { AgentEditorPage, AgentsPage } from './AgentsPage'
import { Shell } from './Shell'

const hub = vi.fn()
vi.mock('../lib/api', () => ({ hub: (...args: unknown[]) => hub(...args) }))

const detail = (over: Record<string, unknown> = {}) => ({
  name: 'Support', title: 'Support', description: '', enabled: 1, locked: false, app: null, model: 'gpt', max_iterations: 10, token_budget: 0,
  instructions: '', public: 0, skills: [], knowledge_bases: [], tools: [], profile: { grounding_mode: 'Off' }, budget: null, automations: [], can_write: true, ...over,
})

function app(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Shell zone="studio" current={path}>
        <Routes>
          <Route path="/agents" element={<AgentsPage />} />
          <Route path="/agents/:agentId" element={<AgentEditorPage />} />
        </Routes>
      </Shell>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  window.matchMedia = ((query: string) => ({ matches: false, media: query, addEventListener: () => {}, removeEventListener: () => {} })) as unknown as typeof window.matchMedia
  hub.mockReset()
  hub.mockImplementation(async (method: string) => {
    if (method === 'list_models') return { providers: [], models: [{ name: 'gpt', title: 'GPT', embedding: 0 }] }
    if (method === 'list_agents') return [{ name: 'Support', title: 'Support', app: null, model: null, enabled: 1, locked: false, runs: 3, cost_month: 0.5, last_run: null, badges: ['Chat'], grounding: 'Off' }]
    if (method === 'save_agent') return detail({ name: 'New-1', title: 'Helper' })
    return detail()
  })
})

describe('Studio', () => {
  it('shows the menu groups and the agent cards', async () => {
    app('/agents')
    expect(screen.getByText('Build')).toBeTruthy()
    expect(screen.getByText('Monitor')).toBeTruthy()
    expect(await screen.findByText('3 runs · $0.5000 this month')).toBeTruthy()
  })

  it('creates an agent with the title and instructions typed in', async () => {
    app('/agents/new')
    fireEvent.change(await screen.findByLabelText('Title'), { target: { value: 'Helper' } })
    await screen.findByRole('option', { name: 'GPT' })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('Choose a model.')).toBeTruthy()
    expect(hub.mock.calls.some((c) => c[0] === 'save_agent')).toBe(false)
    fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'gpt' } })
    fireEvent.click(screen.getByRole('tab', { name: 'Instructions and skills' }))
    fireEvent.change(screen.getByLabelText(/^Instructions/), { target: { value: 'Answer politely.' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(hub).toHaveBeenCalledWith('save_agent', expect.anything(), true))
    const call = hub.mock.calls.find((c) => c[0] === 'save_agent')!
    const values = JSON.parse(call[1].values)
    expect(values.title).toBe('Helper')
    expect(values.instructions).toBe('Answer politely.')
    expect(call[1].name).toBeUndefined()
  })

  it('sends only enabled and model for a locked agent', async () => {
    hub.mockImplementation(async (method: string) => (method === 'list_models' ? { providers: [], models: [] } : detail({ locked: true, app: 'finbyzai' })))
    app('/agents/Support')
    fireEvent.click(await screen.findByRole('button', { name: 'Save' }))
    await waitFor(() => expect(hub).toHaveBeenCalledWith('save_agent', expect.anything(), true))
    const values = JSON.parse(hub.mock.calls.find((c) => c[0] === 'save_agent')![1].values)
    expect(Object.keys(values).sort()).toEqual(['enabled', 'model'])
    expect((screen.getByLabelText('Title') as HTMLInputElement).disabled).toBe(true)
  })

  it('opens search with Ctrl K', async () => {
    app('/agents')
    fireEvent.keyDown(window, { key: 'k', ctrlKey: true })
    expect(await screen.findByRole('dialog', { name: 'Search' })).toBeTruthy()
  })
})
