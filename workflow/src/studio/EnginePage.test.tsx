import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { EngineRoute, loader } from './EnginePage'

const hub = vi.fn(async () => [{ route: 'whatsapp/inbox', label: 'Inbox', module: '/assets/wa/js/inbox.js', engine: 'wa' }])
vi.mock('../lib/api', () => ({ hub: () => hub(), method: async () => null }))

function at(path: string) {
  return render(<MemoryRouter initialEntries={[path]}><Routes><Route path="*" element={<EngineRoute />} /></Routes></MemoryRouter>)
}

describe('engine pages', () => {
  it("mounts the engine's module and unmounts it on leaving", async () => {
    const unmount = vi.fn()
    const load = vi.spyOn(loader, 'load').mockResolvedValue({ mount: (element, { route }) => { element.textContent = `page ${route}` }, unmount })
    const view = at('/whatsapp/inbox')
    expect(await screen.findByText('page whatsapp/inbox')).toBeTruthy()
    expect(load).toHaveBeenCalledWith('/assets/wa/js/inbox.js')
    view.unmount()
    expect(unmount).toHaveBeenCalled()
  })

  it('says not found for any other address', async () => {
    at('/nothing')
    expect(await screen.findByText('This page does not exist.')).toBeTruthy()
  })
})
