import type { SimulationResult, TestOutcome } from '../types'

/** WF-08: how one step of a test run is shown on the canvas. */
export interface TestPathStep {
  steps: number[]
  label: string
  tone: 'sent' | 'simulated' | 'skipped' | 'failed' | 'waiting'
}

export interface TestPathOverlay {
  nodes: Map<string, TestPathStep>
  /** Keys "source->target" of the connections the test went along. */
  edges: Set<string>
}

const OUTCOME: Record<TestOutcome, Pick<TestPathStep, 'label' | 'tone'>> = {
  REALLY_SENT: { label: 'Really sent', tone: 'sent' },
  SIMULATED: { label: 'Simulated', tone: 'simulated' },
  SKIPPED: { label: 'Skipped', tone: 'skipped' },
  FAILED: { label: 'Failed', tone: 'failed' },
}

function statusStep(status: string): Pick<TestPathStep, 'label' | 'tone'> {
  const value = String(status || '').toUpperCase()
  if (value === 'FAILED') return { label: 'Failed', tone: 'failed' }
  if (value.startsWith('SKIPPED')) return { label: 'Skipped', tone: 'skipped' }
  if (value.startsWith('REQUIRES') || value.startsWith('WAIT')) return { label: 'Stops here', tone: 'waiting' }
  return { label: 'Reached', tone: 'simulated' }
}

export function testPathOverlay(result?: SimulationResult): TestPathOverlay | null {
  const path = result?.path || []
  if (!path.length) return null
  const nodes = new Map<string, TestPathStep>()
  const edges = new Set<string>()
  path.forEach((entry, index) => {
    const look = entry.test_outcome ? OUTCOME[entry.test_outcome] : statusStep(entry.status)
    const known = nodes.get(entry.node_id)
    if (known) {
      known.steps.push(index + 1)
      if (look.tone === 'failed') Object.assign(known, look)
    } else {
      nodes.set(entry.node_id, { steps: [index + 1], ...look })
    }
    const previous = path[index - 1]
    if (previous) edges.add(`${previous.node_id}->${entry.node_id}`)
  })
  return { nodes, edges }
}

export function testStepLabel(step: TestPathStep): string {
  const numbers = step.steps.length > 3 ? `${step.steps.slice(0, 3).join(', ')}…` : step.steps.join(', ')
  return `${step.steps.length > 1 ? 'Steps' : 'Step'} ${numbers} · ${step.label}`
}
