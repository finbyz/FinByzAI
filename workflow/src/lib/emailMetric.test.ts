import { describe, expect, it } from 'vitest'
import { emailMetricText } from '../components/WorkflowCanvas'

describe('emailMetricText', () => {
  it('shows open and click rates of the e-mails sent', () => {
    expect(emailMetricText({ sent: 12, opened: 5, clicked: 1, bounced: 0 })).toBe('12 sent · 5 opened (42%) · 1 clicked (8%)')
  })
  it('shows no rate when nothing was sent', () => {
    expect(emailMetricText({ sent: 0, opened: 0, clicked: 0, bounced: 0, failed: 2 })).toBe('0 sent · 0 opened · 0 clicked')
  })
})
