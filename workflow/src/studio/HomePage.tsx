import { hub } from '../lib/api'
import { Empty, Page, Pill, State, StudioLink, money, primaryButton, secondaryButton, useLoad } from './common'

type Home = {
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
            <section aria-label="Numbers" className="mb-8 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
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
