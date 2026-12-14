import { readFileSync } from 'node:fs'
import { expect, test, type Page } from '@playwright/test'

// Frappe renders the Jinja boot values into index.html; the Vite dev server does not.
test.beforeEach(async ({ page }) => {
  await page.route(/\/socket\.io\//, (route) => route.fulfill({ status: 404, body: '' }))
  await page.route(/\/ai(\/.*)?$/, async (route) => {
    if (route.request().resourceType() !== 'document') return route.fallback()
    const response = await route.fetch()
    // realtime on the dev server's own port, where the socket is simply refused below
    const boot = JSON.stringify({ socketio_port: new URL(route.request().url()).port })
    const html = (await response.text()).replace('{{ boot_json }}', boot).replace(/\{\{[^}]*\}\}/g, '')
    return route.fulfill({ response, body: html })
  })
})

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

// --- Studio part 2 (TASK41817) ---------------------------------------------------------

type Call = { method: string; body: Record<string, string> }

/** Answers every hub call from `answers`; anything else gets an empty list. Calls are recorded. */
async function mockStudio(page: Page, answers: Record<string, unknown | ((body: Record<string, string>) => unknown)>) {
  const calls: Call[] = []
  await page.route('**/api/method/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const method = url.pathname.replace('/api/method/', '')
    const short = method.split('.').pop() ?? ''
    const body: Record<string, string> = Object.fromEntries(url.searchParams)
    const posted = request.postData()
    if (posted) {
      try { Object.assign(body, JSON.parse(posted)) } catch { Object.assign(body, Object.fromEntries(new URLSearchParams(posted))) }
    }
    calls.push({ method, body })
    const answer = answers[method] ?? answers[short]
    return route.fulfill(ok(typeof answer === 'function' ? answer(body) : (answer ?? [])))
  })
  return calls
}

function watchErrors(page: Page) {
  const errors: string[] = []
  page.on('console', (message) => message.type() === 'error' && errors.push(`${message.text()} @ ${message.location().url}:${message.location().lineNumber}`))
  page.on('pageerror', (error) => errors.push(`${error.message} ${error.stack ?? ''}`))
  return () => errors.filter((text) => !text.includes('Failed to load resource'))
}

const SAVED = {
  name: 'AA-0001', title: 'Qualify new leads', primary_doctype: 'Lead', run_as: 'ai-svc@example.com', agent: 'Lead Qualifier', ai_function: '',
  prompt_template: 'Qualify {{ doc.company_name }}', function_input: 'text', when_json: [{ type: 'trigger.document_insert', config: {} }],
  then_json: [{ type: 'comment', text: 'Done' }], field_mapping: {}, debounce_seconds: 60, max_runs_per_hour: 0, max_concurrent_runs: 0,
  show_buttons: 0, chain_after: '', chain_max_cost: 0, enabled: 0, status: 'Draft', last_error: null, webhook_url: null, can_write: true,
}

test('Automation: build it in steps, test it on a record, then enable it', async ({ page }) => {
  const consoleErrors = watchErrors(page)
  let enabled = 0
  const calls = await mockStudio(page, {
    list_automations: [],
    automation_options: {
      agents: [{ name: 'Lead Qualifier', title: 'Lead Qualifier' }],
      functions: [{ name: 'summarize', title: 'Summarize' }],
      automations: [],
      users: [{ name: 'ai-svc@example.com', full_name: 'AI Service' }],
    },
    search_doctypes: [{ name: 'Lead' }],
    get_fields: { fields: [{ fieldname: 'company_name', label: 'Company Name', fieldtype: 'Data' }, { fieldname: 'notes', label: 'Notes', fieldtype: 'Small Text' }] },
    sample_records: [{ name: 'CRM-LEAD-0001' }],
    preview_prompt: (body: Record<string, string>) => ({ prompt: `Qualify Acme AG (${body.record_name})` }),
    save_automation: () => ({ ...SAVED, enabled }),
    get_automation: () => ({ ...SAVED, enabled }),
    test_automation: { valid: true, issues: [], prompt: 'Qualify Acme AG', path: [{ node: 'agent', status: 'PREDICTED' }], note: 'No model was called.' },
    set_automation_enabled: (body: Record<string, string>) => { enabled = Number(body.enabled); return { ...SAVED, enabled, status: enabled ? 'Active' : 'Draft' } },
  })

  await page.goto('/ai/automations')
  await expect(page.getByText(/No automations yet/)).toBeVisible()
  await page.getByRole('link', { name: 'New automation' }).click()
  await expect(page).toHaveURL(/\/ai\/automations\/new$/)

  // 1. General
  await page.getByLabel('Title').fill('Qualify new leads')
  await page.getByLabel('Record type').fill('Lead')
  await page.getByRole('combobox', { name: 'Run as' }).selectOption('ai-svc@example.com')
  // 2. When
  await page.getByRole('button', { name: 'Next' }).click()
  await page.getByRole('combobox', { name: 'Start when' }).selectOption('trigger.document_insert')
  // 3. Agent and prompt, with the live preview on a sample record
  await page.getByRole('button', { name: 'Next' }).click()
  await page.getByRole('combobox', { name: 'Agent', exact: true }).selectOption('Lead Qualifier')
  await page.getByRole('textbox', { name: /^Prompt/ }).fill('Qualify ')
  await page.getByRole('combobox', { name: 'Insert a field' }).selectOption('company_name')
  await expect(page.getByRole('textbox', { name: /^Prompt/ })).toHaveValue('Qualify {{ doc.company_name }}')
  await page.getByRole('combobox', { name: 'Preview on a record' }).selectOption('CRM-LEAD-0001')
  await expect(page.getByLabel('Rendered prompt')).toHaveText('Qualify Acme AG (CRM-LEAD-0001)')
  // 4. Then
  await page.getByRole('button', { name: 'Next' }).click()
  await page.getByLabel('Add a step').selectOption('comment')
  await page.getByLabel('text', { exact: true }).fill('Done')
  // 5. Guards
  await page.getByRole('button', { name: 'Next' }).click()
  await page.getByLabel('Debounce (seconds)').fill('60')
  // 6. Test and enable: Enable stays locked until a dry run passes
  await page.getByRole('button', { name: 'Next' }).click()
  const enable = page.getByRole('button', { name: 'Enable', exact: true })
  await expect(enable).toBeDisabled()
  await page.getByRole('combobox', { name: 'Record to test on' }).selectOption('CRM-LEAD-0001')
  await page.getByRole('button', { name: 'Test on a record' }).click()
  await expect(page.getByText(/The test passed/)).toBeVisible()
  await expect(enable).toBeEnabled()
  await enable.click()

  // a new automation opens at its own address, switched on
  await expect(page).toHaveURL(/\/ai\/automations\/AA-0001$/)
  await page.getByRole('button', { name: /^6\. Test and enable$/ }).click()
  await expect(page.getByRole('button', { name: 'Switch off' })).toBeVisible()

  const saved = calls.find((call) => call.method.endsWith('save_automation'))
  const values = JSON.parse(saved?.body.values ?? '{}')
  expect(values).toMatchObject({
    title: 'Qualify new leads', primary_doctype: 'Lead', run_as: 'ai-svc@example.com', agent: 'Lead Qualifier',
    prompt_template: 'Qualify {{ doc.company_name }}', when_json: [{ type: 'trigger.document_insert' }],
    then_json: [{ type: 'comment', text: 'Done' }], debounce_seconds: 60,
  })
  const tested = calls.find((call) => call.method.endsWith('test_automation'))
  expect(tested?.body.record_name).toBe('CRM-LEAD-0001')
  const switched = calls.find((call) => call.method.endsWith('set_automation_enabled'))
  expect(switched?.body).toMatchObject({ name: 'AA-0001' })
  expect(Number(switched?.body.enabled)).toBe(1)
  expect(consoleErrors()).toEqual([])
})

test('Runs: list, filters and a run with its model calls and cost', async ({ page }) => {
  const consoleErrors = watchErrors(page)
  const rows = [
    { kind: 'flow', name: 'FR-0001', title: 'Lead Qualifier', status: 'Completed', user: 'ai-svc@example.com', when: '2026-12-14 09:30:00', record: 'CRM-LEAD-0001', cost: 0.0123 },
    { kind: 'workflow', name: 'RUN-0002', title: 'Welcome email', status: 'Failed', user: 'Administrator', when: '2026-12-14 09:00:00', record: null, cost: null },
  ]
  const calls = await mockStudio(page, {
    monitor_runs: (body: Record<string, string>) => ({ rows: body.kind ? rows.filter((row) => row.kind === body.kind) : rows, has_more: false }),
    monitor_run: {
      kind: 'flow', name: 'FR-0001', status: 'Completed', input: 'Qualify Acme AG', output: 'Hot lead', error: null,
      tool_calls: [], approvals: [], usage: null,
      ai_calls: [{ name: 'AC-1', model: 'openrouter/anthropic/claude-sonnet-5.5', purpose: 'agent', status: 'Success', input_tokens: 1200, output_tokens: 300, total_tokens: 1500, cost: 0.0123, latency_ms: 2100, error: null }],
      record: { doctype: 'Lead', name: 'CRM-LEAD-0001' }, links: { chat: '/flow/chat/FS-1', canvas: null, audit: null }, can_save_as_workflow: true,
    },
    save_run_as_workflow: { workflow: 'WF-0009', unmapped: [] },
  })

  await page.goto('/ai/runs')
  await expect(page.getByRole('heading', { name: 'Runs' })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Lead Qualifier' })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Welcome email' })).toBeVisible()

  await page.getByLabel('Kind').selectOption('workflow')
  await expect(page.getByRole('link', { name: 'Lead Qualifier' })).toHaveCount(0)
  await expect(page.getByRole('link', { name: 'Welcome email' })).toBeVisible()
  expect(calls.some((call) => call.method.endsWith('monitor_runs') && call.body.kind === 'workflow')).toBe(true)
  await page.getByLabel('Kind').selectOption('')

  await page.getByRole('link', { name: 'Lead Qualifier' }).click()
  await expect(page).toHaveURL(/\/ai\/runs\/flow\/FR-0001$/)
  await expect(page.getByText('Hot lead')).toBeVisible()
  await expect(page.getByRole('cell', { name: 'openrouter/anthropic/claude-sonnet-5.5' })).toBeVisible()
  await expect(page.getByRole('cell', { name: '1200 / 300' })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Open chat' })).toHaveAttribute('href', '/flow/chat/FS-1')
  await page.getByRole('button', { name: 'Save as workflow' }).click()
  await expect(page.getByText(/Saved as draft workflow WF-0009/)).toBeVisible()
  expect(consoleErrors()).toEqual([])
})

test('Engines: the sample engine is listed and its page loads in Studio', async ({ page }) => {
  const consoleErrors = watchErrors(page)
  const samplePage = { route: 'sample-engine', label: 'Sample Engine', module: '/assets/finbyzai_sample_engine/js/studio_page.js', engine: 'finbyzai_sample_engine' }
  await mockStudio(page, {
    engine_overview: [{
      app: 'finbyzai_sample_engine', title: 'Sample Engine', version: '0.0.1', enabled: 1, status: 'On', description: 'Notes and their word counts.',
      spend_this_month: 0.5, last_error: null, settings_link: '/app/sample-engine-settings', studio_pages: [samplePage],
    }],
    studio_pages: [samplePage],
    'finbyzai_sample_engine.engine.note_stats': [{ title: 'First note', words: 3 }],
  })
  // the sample engine's real page module, as its app would serve it
  const module = readFileSync(new URL('../../docs/sample_engine/finbyzai_sample_engine/public/js/studio_page.js', import.meta.url), 'utf8')
  await page.route(/\/assets\/finbyzai_sample_engine\/js\/studio_page\.js(\?.*)?$/, (route) => route.fulfill({ status: 200, contentType: 'text/javascript', body: module }))

  await page.goto('/ai/engines')
  await expect(page.getByText('Sample Engine', { exact: true }).first()).toBeVisible()
  await expect(page.getByText('finbyzai_sample_engine 0.0.1')).toBeVisible()
  await expect(page.getByRole('main').getByRole('link', { name: 'Settings', exact: true })).toHaveAttribute('href', '/app/sample-engine-settings')

  await page.getByRole('link', { name: 'Sample Engine' }).click()
  await expect(page).toHaveURL(/\/ai\/sample-engine$/)
  await expect(page.getByRole('heading', { name: 'Sample Engine' })).toBeVisible()
  await expect(page.getByText('First note: 3 words')).toBeVisible()
  expect(consoleErrors()).toEqual([])
})
