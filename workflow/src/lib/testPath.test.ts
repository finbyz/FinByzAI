import { describe, expect, it } from 'vitest'
import { testPathOverlay, testStepLabel } from './testPath'
import type { SimulationResult } from '../types'

const result = (path: SimulationResult['path']): SimulationResult => ({ valid: true, issues: [], path, mutated: false })

describe('testPathOverlay', () => {
  it('numbers the steps and keeps the connections the test went along', () => {
    const overlay = testPathOverlay(result([
      { node_id: 't', type: 'trigger.manual', status: 'OBSERVED', output: {} },
      { node_id: 'mail', type: 'action.send_email', status: 'SKIPPED_EXTERNAL', output: {}, test_outcome: 'REALLY_SENT' },
      { node_id: 'wait', type: 'delay.fixed', status: 'PREDICTED', output: {}, test_outcome: 'SKIPPED' },
    ]))!
    expect(testStepLabel(overlay.nodes.get('mail')!)).toBe('Step 2 · Really sent')
    expect(overlay.nodes.get('wait')!.tone).toBe('skipped')
    expect([...overlay.edges]).toEqual(['t->mail', 'mail->wait'])
  })

  it('shows a failure even when the step was reached before', () => {
    const overlay = testPathOverlay(result([
      { node_id: 'a', type: 'action.add_comment', status: 'PREDICTED', output: {} },
      { node_id: 'a', type: 'action.add_comment', status: 'FAILED', output: {} },
    ]))!
    expect(testStepLabel(overlay.nodes.get('a')!)).toBe('Steps 1, 2 · Failed')
  })

  it('has nothing to show without a path', () => {
    expect(testPathOverlay(undefined)).toBeNull()
    expect(testPathOverlay(result([]))).toBeNull()
  })
})
