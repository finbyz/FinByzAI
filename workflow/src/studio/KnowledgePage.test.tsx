import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, expect, it, vi } from 'vitest'

const hub = vi.fn()
vi.mock('../lib/api', () => ({ hub: (...args: unknown[]) => hub(...args) }))
import { AgentsPage } from './AgentsPage'
import { KnowledgePage } from './ConnectPages'

const BOT = { kind: 'Website chatbot', name: 'Bot', title: 'Bot', enabled: 1 }
const AGENT = { kind: 'Agent', name: 'ai_crm/chat_agent', title: 'Chat Agent', enabled: 1 }
let bases: Record<string, unknown>[]

beforeEach(() => {
  bases = [
    { name: 'Site', title: 'Site', enabled: 1, description: 'Pages', sources: 30, chunks: 60, failed: 0, pending: 0, used_by: [AGENT, BOT] },
    { name: 'Spare', title: 'Spare', enabled: 1, description: null, sources: 0, chunks: 0, failed: 0, pending: 0, used_by: [] },
  ]
  hub.mockReset()
  hub.mockImplementation(async (method: string, args: { name?: string }) => {
    if (method === 'list_knowledge_bases') return [...bases]
    if (method === 'delete_knowledge_base') { bases = bases.filter((base) => base.name !== args.name); return {} }
    if (method === 'get_knowledge_base') {
      const site = args.name === 'Site'
      return {
        name: args.name, title: args.name, description: null, used_by: site ? [AGENT, BOT] : [], can_delete: !site, sitemaps: [], last_test: site ? { passed: 24, total: 30, creation: '' } : null,
        sources: site ? Array.from({ length: 30 }, (_, i) => ({ name: `S${i}`, title: `Page ${i}`, source_type: 'Text', status: 'Completed', chunk_count: 2, url: null, error_log: null })) : [],
      }
    }
    if (method === 'list_agents') return [{ name: 'app/helper', title: 'Helper', app: null, model: null, enabled: 0, locked: false, runs: 0, cost_month: 0, last_run: null, badges: ['Chat'], grounding: 'Off' }]
    if (method === 'list_functions') return { functions: [{ name: 'meeting_mom', kind: 'Text', model: 'claude', enabled: 1, description: null, runs: 7, cost_month: 1, old_names: ['Meeting MOM Agent'], used_by: ['Meeting Logs Settings'] }], old_agents: [{ name: 'Old Bot', model: 'haiku', knowledge_base: null, used_by: ['Website chatbot'] }, { name: 'Lone Bot', model: null, knowledge_base: null, used_by: [] }] }
    return []
  })
})

it('shows who uses a knowledge base and searches past the first sources', async () => {
  render(<MemoryRouter><KnowledgePage /></MemoryRouter>)
  expect((await screen.findByText('Chat Agent')).getAttribute('href')).toBe('/agents/ai_crm%2Fchat_agent')
  expect(screen.getByText('Website chatbot')).toBeTruthy()
  expect(screen.getByText(/24 of 30 passed/)).toBeTruthy()
  expect(screen.queryByText('Page 29')).toBeNull()
  fireEvent.change(screen.getByLabelText('Search sources'), { target: { value: 'page 29' } })
  expect(screen.getByText('Page 29')).toBeTruthy()
  expect(screen.queryByText('Remove this empty knowledge base')).toBeNull()
})

it('removes an empty knowledge base only after a second click', async () => {
  render(<MemoryRouter><KnowledgePage /></MemoryRouter>)
  fireEvent.click(await screen.findByText('Spare'))
  fireEvent.click(await screen.findByText('Remove this empty knowledge base'))
  expect(hub).not.toHaveBeenCalledWith('delete_knowledge_base', expect.anything(), true)
  fireEvent.click(screen.getByText('Remove it'))
  await waitFor(() => expect(screen.queryByText('Spare')).toBeNull())
  expect(await screen.findByText('Chat Agent')).toBeTruthy()
})

it('lists every agent once, whatever engine runs it', async () => {
  render(<MemoryRouter><AgentsPage /></MemoryRouter>)
  expect(await screen.findByText('All 4')).toBeTruthy()
  for (const name of ['Helper', 'Meeting MOM Agent', 'Old Bot', 'Lone Bot']) expect(screen.getByText(name)).toBeTruthy()
  expect(screen.getByText('Meeting MOM Agent').getAttribute('href')).toBe('/desk/ai-function/meeting_mom')
  expect(screen.getByText('Meeting Logs Settings')).toBeTruthy()
  expect(screen.getByText(/App code may still call it/)).toBeTruthy()
  fireEvent.click(screen.getByText('Old engine 2'))
  expect(screen.queryByText('Helper')).toBeNull()
  fireEvent.click(screen.getByText('All 4'))
  fireEvent.change(screen.getByLabelText('Search agents'), { target: { value: 'meeting logs' } })
  expect(screen.queryByText('Old Bot')).toBeNull()
  expect(screen.getByText('Meeting MOM Agent')).toBeTruthy()
})

it('still shows the chat agents to a user who may not read the rest', async () => {
  const answer = hub.getMockImplementation()!
  hub.mockImplementation(async (method: string, args: unknown) => { if (method === 'list_functions') throw new Error('Not permitted'); return answer(method, args) })
  render(<MemoryRouter><AgentsPage /></MemoryRouter>)
  expect(await screen.findByText('Helper')).toBeTruthy()
  expect(screen.getByText(/Only chat agents are shown/)).toBeTruthy()
})
