import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeAll, describe, expect, it } from 'vitest'
import { Shell } from './Shell'

function renderShell(embedded?: boolean) {
  return render(<MemoryRouter><Shell zone="workflows" current="/workflows" embedded={embedded}><p>Builder</p></Shell></MemoryRouter>)
}

describe('Shell inside a marketing workspace', () => {
  beforeAll(() => {
    window.matchMedia = ((query: string) => ({ matches: false, media: query, addEventListener: () => {}, removeEventListener: () => {} })) as unknown as typeof window.matchMedia
  })

  it('keeps the Studio menu on its own page', () => {
    renderShell(false)
    expect(screen.getByLabelText('Studio')).toBeTruthy()
  })

  it('drops the Studio menu when the builder is framed by the Desk page', () => {
    renderShell(true)
    expect(screen.queryByLabelText('Studio')).toBeNull()
    expect(screen.getByText('Builder')).toBeTruthy()
  })
})
