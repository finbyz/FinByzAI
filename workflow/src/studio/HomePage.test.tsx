import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { HomePage } from './HomePage'

const hub = vi.fn()
vi.mock('../lib/api', () => ({ hub: (...args: unknown[]) => hub(...args) }))

const setup = { users: 0, providers: 2, models: 5, agents: 0, knowledge: 0, budgets: 0, settings_saved: false }
const home = (over: Record<string, unknown> = {}) => ({ setup, spend_today: 0, spend_month: 1.5, runs: null, top_agents: [], engines: [], ...over })

function page() {
  return render(<MemoryRouter><HomePage /></MemoryRouter>)
}

beforeEach(() => {
  localStorage.clear()
  hub.mockReset()
})

describe('Studio Home', () => {
  it('lists first steps, ticks off done ones, and explains each area', async () => {
    hub.mockResolvedValue(home())
    page()
    expect(await screen.findByText('First steps')).toBeTruthy()
    expect(screen.getByText('5 of 6 left. Each step ticks itself off when it is done.')).toBeTruthy()
    expect(screen.getByText('Give people access')).toBeTruthy()
    expect(screen.getByText('What each area does')).toBeTruthy()
    expect(screen.getByText(/Assistants with a job/)).toBeTruthy()
  })

  it('hides first steps when all are done or when hidden', async () => {
    hub.mockResolvedValue(home())
    const view = page()
    fireEvent.click(await screen.findByRole('button', { name: 'Hide' }))
    expect(screen.queryByText('First steps')).toBeNull()
    view.unmount()
    localStorage.clear()
    hub.mockResolvedValue(home({ setup: { users: 3, providers: 1, models: 1, agents: 1, knowledge: 1, budgets: 1, settings_saved: true } }))
    page()
    expect(await screen.findByText('What each area does')).toBeTruthy()
    expect(screen.queryByText('First steps')).toBeNull()
  })
})
