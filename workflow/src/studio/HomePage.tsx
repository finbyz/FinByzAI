import { CheckCircle2, Circle } from 'lucide-react'
import { useState } from 'react'
import { hub } from '../lib/api'
import { Empty, Page, Pill, State, StudioLink, money, primaryButton, secondaryButton, useLoad } from './common'
import { MENU } from './Shell'

type Setup = {
  users: number
  providers: number
  models: number
  agents: number
  knowledge: number
  budgets: number
  settings_saved: boolean
}

type Home = {
  setup?: Setup
  agents?: { chat: number; task: number; old: number; total: number }
  spend_today: number | null
  spend_month: number | null
  runs: { today: number; failed_today: number; waiting_approval: number } | null
  top_agents: { agent: string; cost: number; calls: number }[]
  engines: { app: string; title: string; status: string; enabled: number }[]
}

export function HomePage() {
  const loaded = useLoad(() => hub<Home>('studio_home'), 'home')
  const home = loaded.data
  return (
    <Page
      title="FinByzAI Studio"
      subtitle="Build, connect and watch your agents in one place."
      actions={<><StudioLink to="/agents/new" className={primaryButton}>New agent</StudioLink><StudioLink to="/workflows" className={secondaryButton}>Workflows</StudioLink></>}
    >
      <State loaded={loaded}>
        {home && (
          <>
            {home.setup && <FirstSteps setup={home.setup} />}
            <section aria-label="Numbers" className="mb-8 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {home.agents && <StudioLink to="/agents"><Metric label="Agents" value={String(home.agents.total)} note={`${home.agents.chat} chat, ${home.agents.task} task${home.agents.old ? `, ${home.agents.old} on the old engine` : ''}`} /></StudioLink>}
              <Metric label="Spend today" value={money(home.spend_today)} />
              <Metric label="Spend this month" value={money(home.spend_month)} />
              <Metric label="Runs today" value={home.runs ? String(home.runs.today) : '–'} note={home.runs ? `${home.runs.failed_today} failed` : undefined} />
              <Metric label="Waiting for approval" value={home.runs ? String(home.runs.waiting_approval) : '–'} />
            </section>
            <div className="grid gap-6 lg:grid-cols-2">
              <section>
                <h2 className="text-heading mb-2 text-sm font-bold">Top agents this month</h2>
                {home.top_agents.length ? (
                  <ul className="surface-flat divide-y divide-[var(--border-color)] rounded-xl">
                    {home.top_agents.map((row) => (
                      <li key={row.agent} className="flex items-center justify-between px-4 py-2 text-sm">
                        <StudioLink to={`/agents/${encodeURIComponent(row.agent)}`}>{row.agent}</StudioLink>
                        <span className="text-muted">{row.calls} calls, {money(row.cost)}</span>
                      </li>
                    ))}
                  </ul>
                ) : <Empty>No model calls yet this month.</Empty>}
              </section>
              <section>
                <h2 className="text-heading mb-2 text-sm font-bold">Engines</h2>
                {home.engines.length ? (
                  <ul className="surface-flat divide-y divide-[var(--border-color)] rounded-xl">
                    {home.engines.map((engine) => (
                      <li key={engine.app} className="flex items-center justify-between px-4 py-2 text-sm">
                        <span>{engine.title || engine.app}</span>
                        <Pill tone={engine.enabled ? 'good' : 'plain'}>{engine.enabled ? engine.status || 'On' : 'Off'}</Pill>
                      </li>
                    ))}
                  </ul>
                ) : <Empty>No engines registered.</Empty>}
              </section>
            </div>
            <AreaGuide />
          </>
        )}
      </State>
    </Page>
  )
}

function Metric({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="metric-card">
      <p className="text-muted text-xs">{label}</p>
      <p className="text-heading mt-1 text-2xl font-bold">{value}</p>
      {note && <p className="text-light text-xs">{note}</p>}
    </div>
  )
}

const HIDE_STEPS_KEY = 'finbyzai.home.hideFirstSteps'

type Step = { done: boolean; title: string; detail: string; href?: string; to?: string; action: string }

/** First steps for a new site. Each step ticks itself off from the site's own data. */
export function FirstSteps({ setup }: { setup: Setup }) {
  const [hidden, setHidden] = useState(() => localStorage.getItem(HIDE_STEPS_KEY) === '1')
  const steps: Step[] = [
    { done: setup.users > 0, title: 'Give people access', detail: 'Give the FinByzAI User role to people who use AI, and FinByzAI Manager to whoever looks after models and costs.', href: '/desk/user', action: 'Open Users' },
    { done: setup.providers > 0 && setup.models > 0, title: 'Connect an AI provider', detail: `Add the key of the AI company you pay and turn on its models. ${setup.providers} provider(s), ${setup.models} model(s) on.`, to: '/models', action: 'Open Models' },
    { done: setup.agents > 0, title: 'Make your first agent', detail: 'An agent is an assistant with a job, a model and the tools it may use.', to: '/agents/new', action: 'New agent' },
    { done: setup.knowledge > 0, title: 'Give it knowledge', detail: 'Add documents or a website so agents answer from your own facts.', to: '/knowledge', action: 'Open Knowledge' },
    { done: setup.budgets > 0, title: 'Set a monthly budget', detail: 'A limit for the company, one agent or one user, so there are no surprise bills.', href: '/desk/ai-budget/new', action: 'Add a budget' },
    { done: setup.settings_saved, title: 'Review Hub Settings', detail: 'Holds the switch that stops all AI calls at once. Look it over and save it once.', to: '/settings', action: 'Open Settings' },
  ]
  const left = steps.filter((step) => !step.done).length
  if (hidden || !left) return null
  return (
    <section aria-label="First steps" className="surface-flat mb-8 rounded-xl p-5">
      <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
        <div>
          <h2 className="text-heading text-base font-bold" style={{ fontFamily: 'Georgia, serif' }}>First steps</h2>
          <p className="text-muted text-sm">{left} of {steps.length} left. Each step ticks itself off when it is done.</p>
        </div>
        <button type="button" className={secondaryButton} onClick={() => { localStorage.setItem(HIDE_STEPS_KEY, '1'); setHidden(true) }}>Hide</button>
      </div>
      <ol className="divide-y divide-[var(--border-color)]">
        {steps.map((step) => (
          <li key={step.title} className="flex items-start gap-3 py-2.5">
            {step.done ? <CheckCircle2 size={18} className="mt-0.5 shrink-0 text-emerald-600" aria-label="Done" /> : <Circle size={18} className="text-light mt-0.5 shrink-0" aria-label="To do" />}
            <div className="flex-1">
              <p className={`text-sm font-semibold ${step.done ? 'text-muted line-through' : 'text-heading'}`}>{step.title}</p>
              <p className="text-muted text-xs">{step.detail}</p>
            </div>
            {!step.done && (step.to
              ? <StudioLink to={step.to} className="text-xs font-semibold text-[var(--primary)] hover:underline">{step.action}</StudioLink>
              : <a href={step.href} className="text-xs font-semibold text-[var(--primary)] hover:underline">{step.action}</a>)}
          </li>
        ))}
      </ol>
    </section>
  )
}

/** One line on what each menu area is for, so a new user knows where things live. */
export const AREA_HELP: Record<string, string> = {
  '/agents': 'Assistants with a job, a model, tools and knowledge.',
  '/automations': 'Run an agent by itself when a document is saved or on a schedule.',
  '/workflows': 'Step-by-step flows with conditions, waits, emails and approvals.',
  '/knowledge': 'Documents and websites agents read before they answer.',
  '/tools': 'Actions an agent may take, such as reading or creating ERP records.',
  '/skills': 'Written know-how an agent loads when a task needs it.',
  '/prompts': 'The instructions behind each AI Function, with versions.',
  '/models': 'AI providers, their keys and the models you have turned on.',
  '/mcp-servers': 'Let outside AI apps, such as Claude, use this ERP safely.',
  '/channels': 'WhatsApp, email and website chat that agents answer.',
  '/api-keys': 'Keys for websites and apps that call your agents.',
  '/runs': 'Every agent run, step by step, with errors.',
  '/usage': 'Calls, tokens and spend by agent, model and user.',
  '/approvals': 'Agent actions waiting for a person to say yes.',
  '/engines': 'Apps that add AI Functions, such as DocVision or FinByzReach.',
  '/settings': 'The stop-all switch and audit settings.',
}

export function AreaGuide() {
  const groups = MENU.filter((group) => group.title)
  return (
    <section aria-label="What each area does" className="mt-10">
      <h2 className="text-heading mb-1 text-base font-bold" style={{ fontFamily: 'Georgia, serif' }}>What each area does</h2>
      <p className="text-muted mb-4 text-sm">Build what the AI does, connect it to models and channels, then monitor runs and costs. Prefer the desk? The FinByz AI workspace has the same records: <a className="text-[var(--primary)] hover:underline" href="/desk/finbyz-ai">open it</a>.</p>
      <div className="grid gap-4 md:grid-cols-3">
        {groups.map((group) => (
          <div key={group.title} className="surface-flat rounded-xl p-4">
            <h3 className="nav-group-heading text-heading mb-2 text-xs font-bold uppercase tracking-wide">{group.title}</h3>
            <ul className="space-y-2">
              {group.items.map((item) => (
                <li key={item.to} className="flex gap-2 text-sm">
                  <item.icon size={16} className="text-muted mt-0.5 shrink-0" />
                  <span><StudioLink to={item.to} className="text-heading font-semibold hover:underline">{item.label}</StudioLink>{AREA_HELP[item.to] && <span className="text-muted">: {AREA_HELP[item.to]}</span>}</span>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    </section>
  )
}
