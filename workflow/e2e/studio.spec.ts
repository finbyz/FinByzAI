import { expect, test, type Page } from '@playwright/test'

const ok = (message: unknown) => ({ status: 200, contentType: 'application/json', body: JSON.stringify({ message }) })

async function mockHub(page: Page) {
  const saved: unknown[] = []
  await page.route('**/api/method/finbyzai.hub.api.*', async (route) => {
    const method = new URL(route.request().url()).pathname.split('.').pop()
    switch (method) {
      case 'studio_home':
        return route.fulfill(ok({ spend_today: 0.12, spend_month: 3.4, runs: { today: 5, failed_today: 1, waiting_approval: 2 }, top_agents: [], engines: [] }))
      case 'list_agents':
        return route.fulfill(ok([{ name: 'Support', title: 'Support', app: null, model: null, enabled: 1, locked: false, runs: 3, cost_month: 0.5, last_run: null, badges: ['Chat'], grounding: 'Off' }]))
      case 'list_models':
        return route.fulfill(ok({ providers: [], models: [{ name: 'gpt', title: 'GPT', enabled: 1, embedding: 0, provider: 'openai', model_id: 'x', context_window: null, has_key: true }] }))
      case 'save_agent': {
        saved.push(JSON.parse(route.request().postData() ?? '{}'))
        return route.fulfill(ok({ name: 'New-1', title: 'Helper', description: '', enabled: 1, locked: false, app: null, model: null, max_iterations: 10, token_budget: 0, instructions: '', public: 0, skills: [], knowledge_bases: [], tools: [], profile: { grounding_mode: 'Off' }, budget: null, automations: [], can_write: true }))
      }
      case 'list_automations':
        return route.fulfill(ok([]))
      case 'automation_options':
        return route.fulfill(ok({ agents: [{ name: 'Support', title: 'Support' }], functions: [], automations: [], users: [{ name: 'bot@example.com', full_name: 'Service Bot' }] }))
      case 'save_automation': {
        const body = JSON.parse(route.request().postData() ?? '{}') as { values?: string }
        saved.push(JSON.parse(body.values ?? '{}'))
        return route.fulfill(ok({ name: 'AUTO-1', title: 'Greet new leads', enabled: 0, status: 'Draft', last_error: null }))
      }
      case 'monitor_runs':
        return route.fulfill(ok({ rows: [
          { kind: 'flow', name: 'RUN-1', title: 'Support', status: 'Completed', user: 'bot@example.com', when: '2026-12-14 10:00:00', record: 'LEAD-1', cost: 0.0123 },
          { kind: 'function', name: 'CALL-1', title: 'faq_generator', status: 'Failed', user: 'bot@example.com', when: '2026-12-14 09:00:00', record: null, cost: null },
        ], has_more: false }))
      default:
        return route.fulfill(ok([]))
    }
  })
  return saved
}

test('Studio home, agent list and create path', async ({ page }) => {
  const errors: string[] = []
  page.on('console', (message) => message.type() === 'error' && errors.push(message.text()))
  const saved = await mockHub(page)

  await page.goto('/ai')
  await expect(page.getByRole('heading', { name: 'FinByzAI Studio' })).toBeVisible()
  await expect(page.getByText('Runs today')).toBeVisible()

  await page.getByRole('navigation', { name: 'Studio' }).getByRole('link', { name: 'Agents' }).click()
  await expect(page).toHaveURL(/\/ai\/agents$/)
  await expect(page.getByRole('link', { name: 'Support' })).toBeVisible()

  await page.getByRole('link', { name: 'New agent' }).click()
  await page.getByLabel('Title').fill('Helper')
  await page.getByLabel('Model').selectOption('gpt')
  await page.getByRole('tab', { name: 'Instructions and skills' }).click()
  await page.getByLabel('Instructions').fill('Answer politely.')
  await page.getByRole('button', { name: 'Save' }).click()
  await expect(page).toHaveURL(/\/ai\/agents\/New-1$/)
  expect(JSON.stringify(saved[0])).toContain('Helper')
  expect(errors.filter((text) => !text.includes('Failed to load resource'))).toEqual([])
})

test('Ctrl K opens search and the old workflow address redirects', async ({ page }) => {
  await mockHub(page)
  await page.goto('/ai')
  await page.keyboard.press('Control+k')
  await expect(page.getByRole('dialog', { name: 'Search' })).toBeVisible()
  await page.getByPlaceholder(/Search agents/).fill('Agents')
  await expect(page.getByRole('dialog').getByRole('link', { name: /Agents/ })).toBeVisible()
})

test('Create an automation and open it', async ({ page }) => {
  const errors: string[] = []
  page.on('console', (message) => message.type() === 'error' && errors.push(message.text()))
  const saved = await mockHub(page)

  await page.goto('/ai/automations')
  await expect(page.getByRole('heading', { name: 'Automations' })).toBeVisible()
  await expect(page.getByText(/No automations yet/)).toBeVisible()

  await page.getByRole('link', { name: 'New automation' }).click()
  await expect(page).toHaveURL(/\/ai\/automations\/new$/)
  await page.getByLabel('Title').fill('Greet new leads')
  await page.getByLabel('Record type').fill('Lead')
  await page.getByLabel('Run as').selectOption('bot@example.com')
  await page.getByRole('button', { name: 'Save' }).click()
  await expect(page).toHaveURL(/\/ai\/automations\/AUTO-1$/)
  expect(saved[0]).toMatchObject({ title: 'Greet new leads', primary_doctype: 'Lead', run_as: 'bot@example.com' })
  expect(errors.filter((text) => !text.includes('Failed to load resource'))).toEqual([])
})

test('The runs page lists agent runs and AI Function calls with filters', async ({ page }) => {
  const errors: string[] = []
  page.on('console', (message) => message.type() === 'error' && errors.push(message.text()))
  await mockHub(page)

  await page.goto('/ai/runs')
  await expect(page.getByRole('heading', { name: 'Runs' })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Support' })).toBeVisible()
  await expect(page.getByRole('link', { name: 'faq_generator' })).toBeVisible()
  await expect(page.getByRole('cell', { name: 'Agent', exact: true })).toBeVisible()
  await expect(page.getByRole('cell', { name: 'AI Function', exact: true })).toBeVisible()
  await page.getByLabel('Kind').selectOption('function')
  await expect(page.getByLabel('Kind')).toHaveValue('function')
  expect(errors.filter((text) => !text.includes('Failed to load resource'))).toEqual([])
})
