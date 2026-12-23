import { useState } from 'react'
import { useParams } from 'react-router-dom'
import { hub } from '../lib/api'
import { Empty, Field, Page, Pill, State, StudioLink, money, plainName, primaryButton, secondaryButton, useLoad } from './common'

// --- runs ------------------------------------------------------------------------------

type RunRow = { kind: 'flow' | 'workflow' | 'function'; name: string; title: string; agent: string | null; status: string; user: string; when: string; record: string | null; cost: number | null }
type Filters = { kind: string; status: string; user: string; record: string; from_date: string; to_date: string }

const KIND_LABEL: Record<RunRow['kind'], string> = { flow: 'Agent', workflow: 'Workflow', function: 'AI Function' }
const NO_FILTERS: Filters = { kind: '', status: '', user: '', record: '', from_date: '', to_date: '' }

function tone(status: string): 'good' | 'warn' | 'bad' | 'plain' {
  const value = status.toLowerCase()
  if (['completed', 'success', 'complete'].includes(value)) return 'good'
  if (['failed', 'denied', 'error', 'cancelled'].includes(value)) return 'bad'
  if (['paused', 'waiting', 'running', 'queued'].includes(value)) return 'warn'
  return 'plain'
}

export function RunsPage() {
  const [filters, setFilters] = useState<Filters>(NO_FILTERS)
  const [start, setStart] = useState(0)
  const args = Object.fromEntries(Object.entries({ ...filters, start }).filter(([, value]) => value !== ''))
  const loaded = useLoad(() => hub<{ rows: RunRow[]; has_more: boolean }>('monitor_runs', args), JSON.stringify(args))
  const set = (key: keyof Filters, value: string) => {
    setStart(0)
    setFilters((current) => ({ ...current, [key]: value }))
  }
  return (
    <Page title="Runs" subtitle="Agent runs, workflow runs and AI Function calls in one list, newest first.">
      <div className="mb-4 grid grid-cols-2 gap-2 md:grid-cols-6">
        <select aria-label="Kind" className="studio-field" value={filters.kind} onChange={(event) => set('kind', event.target.value)}>
          <option value="">All kinds</option><option value="flow">Agents</option><option value="workflow">Workflows</option><option value="function">AI Functions</option>
        </select>
        <input aria-label="Status" className="studio-field" placeholder="Status" value={filters.status} onChange={(event) => set('status', event.target.value)} />
        <input aria-label="User" className="studio-field" placeholder="User" value={filters.user} onChange={(event) => set('user', event.target.value)} />
        <input aria-label="Record" className="studio-field" placeholder="Record name" value={filters.record} onChange={(event) => set('record', event.target.value)} />
        <input aria-label="From" type="date" className="studio-field" value={filters.from_date} onChange={(event) => set('from_date', event.target.value)} />
        <input aria-label="To" type="date" className="studio-field" value={filters.to_date} onChange={(event) => set('to_date', event.target.value)} />
      </div>
      <State loaded={loaded}>
        {loaded.data && (loaded.data.rows.length ? (
          <>
            <div className="surface-flat overflow-x-auto rounded-xl">
              <table className="w-full text-left text-sm">
                <thead className="text-muted text-xs"><tr><th className="p-3">Agent or workflow</th><th>Kind</th><th>Status</th><th>User</th><th>Record</th><th>When</th><th>Cost</th></tr></thead>
                <tbody>
                  {loaded.data.rows.map((row) => (
                    <tr key={`${row.kind}:${row.name}`} className="border-t border-[var(--border-color)]">
                      <td className="p-3"><StudioLink to={`/runs/${row.kind}/${encodeURIComponent(row.name)}`} className="text-heading font-bold">{plainName(row.agent ?? row.title)}</StudioLink><span className="text-light block text-xs">{row.agent ? `${row.agent} · ${row.name}` : row.name}</span></td>
                      <td>{KIND_LABEL[row.kind]}</td>
                      <td><Pill tone={tone(row.status)}>{row.status}</Pill></td>
                      <td>{row.user}</td>
                      <td>{row.record ?? '–'}</td>
                      <td>{String(row.when).slice(0, 16)}</td>
                      <td>{money(row.cost)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="mt-3 flex gap-2">
              <button type="button" className={secondaryButton} disabled={start === 0} onClick={() => setStart(Math.max(start - 50, 0))}>Newer</button>
              <button type="button" className={secondaryButton} disabled={!loaded.data.has_more} onClick={() => setStart(start + 50)}>Older</button>
            </div>
          </>
        ) : <Empty>No runs match these filters.</Empty>)}
      </State>
    </Page>
  )
}

type Call = { name: string; model: string; purpose: string | null; status: string; input_tokens: number; output_tokens: number; total_tokens: number; cost: number; latency_ms: number; error: string | null }
type RunDetail = {
  kind: RunRow['kind']; name: string; agent: string | null; status: string; input?: string; output?: string; error?: string | null
  tool_calls: unknown[]; approvals: unknown[]; usage: unknown; ai_calls: Call[]
  record: { doctype: string; name: string } | null; links: Record<string, string | null>; can_save_as_workflow: boolean
}

export function RunDetailPage() {
  const { kind = '', runId = '' } = useParams()
  const loaded = useLoad(() => hub<RunDetail>('monitor_run', { kind, name: runId }), `${kind}:${runId}`)
  const [message, setMessage] = useState('')

  async function saveAsWorkflow() {
    setMessage('')
    try {
      const out = await hub<{ workflow: string; unmapped: string[] }>('save_run_as_workflow', { flow_run: runId }, true)
      const left = out.unmapped.length ? ` Replace these steps by hand: ${out.unmapped.join(', ')}.` : ''
      setMessage(`Saved as draft workflow ${out.workflow}. Review it in the canvas before you publish it.${left}`)
    } catch (failure) {
      setMessage(failure instanceof Error ? failure.message : 'Could not save the run as a workflow')
    }
  }

  const run = loaded.data
  return (
    <Page title={run?.agent ? plainName(run.agent) : `Run ${runId}`} subtitle={run ? [KIND_LABEL[run.kind], run.agent, `run ${runId}`].filter(Boolean).join(' · ') : undefined} actions={<StudioLink to="/runs" className={secondaryButton}>All runs</StudioLink>}>
      <State loaded={loaded}>
        {run && (
          <div className="grid gap-5">
            <div className="flex flex-wrap items-center gap-3 text-sm">
              <Pill tone={tone(run.status)}>{run.status}</Pill>
              {run.record && <span>Record: <a className="underline" href={`/app/${run.record.doctype.toLowerCase().replace(/ /g, '-')}/${encodeURIComponent(run.record.name)}`}>{run.record.doctype} {run.record.name}</a></span>}
              {run.links.chat && <a className={secondaryButton} href={run.links.chat}>Open chat</a>}
              {run.links.canvas && <a className={secondaryButton} href={run.links.canvas}>Open in canvas</a>}
              {run.links.audit && <a className={secondaryButton} href={run.links.audit}>Record history</a>}
              {run.can_save_as_workflow && <button type="button" className={primaryButton} onClick={saveAsWorkflow}>Save as workflow</button>}
            </div>
            {message && <p role="status" className="text-sm">{message}</p>}
            {run.error && <p role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">{run.error}</p>}
            {run.input && <Block title="Input">{run.input}</Block>}
            {run.output && <Block title="Output">{run.output}</Block>}
            {run.tool_calls.length > 0 && <Block title="Tool calls and steps">{JSON.stringify(run.tool_calls, null, 2)}</Block>}
            {run.approvals.length > 0 && <Block title="Approvals">{JSON.stringify(run.approvals, null, 2)}</Block>}
            <section>
              <h2 className="text-heading mb-2 text-sm font-bold">Model calls</h2>
              {run.ai_calls.length ? (
                <div className="surface-flat overflow-x-auto rounded-xl">
                  <table className="w-full text-left text-sm">
                    <thead className="text-muted text-xs"><tr><th className="p-3">Model</th><th>Purpose</th><th>Status</th><th>Tokens in / out</th><th>Time</th><th>Cost</th></tr></thead>
                    <tbody>
                      {run.ai_calls.map((call) => (
                        <tr key={call.name} className="border-t border-[var(--border-color)]">
                          <td className="p-3">{call.model}</td><td>{call.purpose ?? '–'}</td>
                          <td><Pill tone={tone(call.status)}>{call.status}</Pill>{call.error && <span className="block text-xs text-red-700">{call.error}</span>}</td>
                          <td>{call.input_tokens} / {call.output_tokens}</td><td>{call.latency_ms} ms</td><td>{money(call.cost)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : <Empty>No model calls are recorded for this run.</Empty>}
            </section>
          </div>
        )}
      </State>
    </Page>
  )
}

function Block({ title, children }: { title: string; children: string }) {
  return (
    <section>
      <h2 className="text-heading mb-2 text-sm font-bold">{title}</h2>
      <pre className="surface-flat max-h-96 overflow-auto rounded-xl p-3 text-xs whitespace-pre-wrap">{children}</pre>
    </section>
  )
}

// --- usage -----------------------------------------------------------------------------

type Budget = { name: string; enabled: number; scope: string; target: string; period: string; limit_cost: number; limit_tokens: number; action: string; cost: number; tokens: number; used: number; over: boolean; warn: boolean }
type Usage = {
  days: number; group_by: string; groups: { label: string; cost: number; tokens: number; calls: number }[]; per_day: { day: string; cost: number; tokens: number }[]
  budgets: Budget[]; kill_switch: boolean; kill_reason: string
}
const GROUPS = { engine: 'Engine', agent: 'Agent', user: 'User', model: 'Model', day: 'Day' }

export function UsagePage() {
  const [days, setDays] = useState(30)
  const [group, setGroup] = useState<keyof typeof GROUPS>('agent')
  const loaded = useLoad(() => hub<Usage>('usage_summary', { days, group_by: group }), `${days}:${group}`)
  const data = loaded.data
  const top = Math.max(...(data?.per_day.map((row) => row.cost) ?? [0]), 0.000001)
  return (
    <Page
      title="Usage"
      subtitle="Cost and tokens of every model call, from the daily totals."
      actions={
        <>
          <select aria-label="Period" className="studio-field" value={days} onChange={(event) => setDays(Number(event.target.value))}>
            <option value={7}>Last 7 days</option><option value={30}>Last 30 days</option><option value={90}>Last 90 days</option>
          </select>
          <select aria-label="Group by" className="studio-field" value={group} onChange={(event) => setGroup(event.target.value as keyof typeof GROUPS)}>
            {Object.entries(GROUPS).map(([value, label]) => <option key={value} value={value}>By {label.toLowerCase()}</option>)}
          </select>
        </>
      }
    >
      <State loaded={loaded}>
        {data && (
          <div className="grid gap-8">
            <KillSwitch on={data.kill_switch} reason={data.kill_reason} changed={loaded.reload} />
            <section>
              <h2 className="text-heading mb-2 text-sm font-bold">Cost per day</h2>
              {data.per_day.length ? (
                <div className="surface-flat flex h-40 items-end gap-1 rounded-xl p-3" role="img" aria-label="Cost per day">
                  {data.per_day.map((row) => (
                    <div key={row.day} title={`${row.day}: ${money(row.cost)}, ${row.tokens} tokens`} className="flex-1 rounded-t bg-[var(--brand-color,#2a7de1)]" style={{ height: `${Math.max((row.cost / top) * 100, 2)}%` }} />
                  ))}
                </div>
              ) : <Empty>No model calls in this period.</Empty>}
            </section>
            <section>
              <h2 className="text-heading mb-2 text-sm font-bold">By {GROUPS[group].toLowerCase()}</h2>
              {data.groups.length === 0 ? <Empty>No model calls in this period.</Empty> : (
                <div className="surface-flat overflow-x-auto rounded-xl">
                  <table className="w-full text-left text-sm">
                    <thead className="text-muted text-xs"><tr><th className="p-3">{GROUPS[group]}</th><th>Calls</th><th>Tokens</th><th>Cost</th></tr></thead>
                    <tbody>{data.groups.map((row) => <tr key={row.label} className="border-t border-[var(--border-color)]"><td className="p-3">{row.label}</td><td>{row.calls}</td><td>{row.tokens}</td><td>{money(row.cost)}</td></tr>)}</tbody>
                  </table>
                </div>
              )}
            </section>
            <section>
              <h2 className="text-heading mb-2 text-sm font-bold">Budgets</h2>
              {data.budgets.length ? (
                <ul className="grid gap-2">
                  {data.budgets.map((budget) => (
                    <li key={budget.name} className="surface-flat rounded-xl p-3 text-sm">
                      <div className="flex flex-wrap justify-between gap-2">
                        <span><b>{budget.scope}</b> {budget.target || 'whole site'} <span className="text-light text-xs">per {budget.period.toLowerCase()}, then {budget.action.toLowerCase()}</span></span>
                        <span>{money(budget.cost)}{budget.limit_cost ? ` of ${money(budget.limit_cost)}` : ''} <Pill tone={budget.over ? 'bad' : budget.warn ? 'warn' : 'good'}>{Math.round(budget.used * 100)}%</Pill></span>
                      </div>
                      <div className="mt-2 h-2 rounded bg-[var(--subtle-fg)]"><div className={`h-2 rounded ${budget.over ? 'bg-red-500' : budget.warn ? 'bg-amber-500' : 'bg-emerald-500'}`} style={{ width: `${Math.min(budget.used * 100, 100)}%` }} /></div>
                    </li>
                  ))}
                </ul>
              ) : <Empty>No budgets. Set one on an agent's Budget tab or in Desk (AI Budget).</Empty>}
            </section>
          </div>
        )}
      </State>
    </Page>
  )
}

function KillSwitch({ on, reason, changed }: { on: boolean; reason: string; changed: () => void }) {
  const [asking, setAsking] = useState(false)
  const [why, setWhy] = useState('')
  const [error, setError] = useState('')
  async function set(next: boolean) {
    setError('')
    try {
      await hub('set_kill_switch', next ? { on: 1, reason: why, confirm: 1 } : { on: 0 }, true)
      setAsking(false)
      changed()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not change the kill switch')
    }
  }
  return (
    <section className={`rounded-xl border p-4 text-sm ${on ? 'border-red-300 bg-red-50 text-red-900' : 'border-[var(--border-color)]'}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span><b>Kill switch</b>: {on ? `On. Every model call on this site is stopped. ${reason}` : 'Off. Model calls run as normal.'}</span>
        {on ? <button type="button" className={secondaryButton} onClick={() => set(false)}>Resume AI calls</button> : <button type="button" className={secondaryButton} onClick={() => setAsking(true)}>Stop all AI calls</button>}
      </div>
      {asking && !on && (
        <div className="mt-3 grid gap-2" role="group" aria-label="Confirm kill switch">
          <Field label="Reason"><input className="studio-field" value={why} onChange={(event) => setWhy(event.target.value)} /></Field>
          <div className="flex gap-2">
            <button type="button" className="btn-core bg-red-600 text-white" onClick={() => set(true)}>Yes, stop every AI call</button>
            <button type="button" className={secondaryButton} onClick={() => setAsking(false)}>Cancel</button>
          </div>
        </div>
      )}
      {error && <p role="alert" className="mt-2 text-red-700">{error}</p>}
    </section>
  )
}

// --- approvals -------------------------------------------------------------------------

type Approval = {
  kind: 'workflow' | 'flow'; id: string; title: string; created: string; record_doctype?: string | null; record_name?: string | null
  instructions?: string; draft_text?: string; allow_edit?: number; evidence?: unknown; expires_at?: string | null; questions?: unknown; chat?: string
}

export function ApprovalsPage() {
  const loaded = useLoad(() => hub<{ rows: Approval[] }>('approvals_inbox'), 'approvals')
  return (
    <Page title="Approvals" subtitle="Workflow steps and agent runs waiting for a person.">
      <State loaded={loaded}>
        {loaded.data && (loaded.data.rows.length ? (
          <ul className="grid gap-3">{loaded.data.rows.map((row) => <ApprovalCard key={`${row.kind}:${row.id}`} row={row} decided={loaded.reload} />)}</ul>
        ) : <Empty>Nothing is waiting for approval.</Empty>)}
      </State>
    </Page>
  )
}

function ApprovalCard({ row, decided }: { row: Approval; decided: () => void }) {
  const [text, setText] = useState(row.draft_text ?? '')
  const [comment, setComment] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function decide(decision: 'approve' | 'edit_and_approve' | 'reject') {
    setBusy(true)
    setError('')
    try {
      await hub('decide_approval', { approval: row.id, decision, final_text: decision === 'edit_and_approve' ? text : undefined, comment: comment || undefined }, true)
      decided()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not record the decision')
    } finally {
      setBusy(false)
    }
  }
  const edited = row.allow_edit && text !== (row.draft_text ?? '')
  return (
    <li className="surface-flat grid gap-2 rounded-xl p-4 text-sm">
      <div className="flex flex-wrap justify-between gap-2">
        <b>{row.title}</b>
        <span className="text-light text-xs">{String(row.created).slice(0, 16)}{row.expires_at ? `, expires ${String(row.expires_at).slice(0, 16)}` : ''}</span>
      </div>
      {row.record_name && <span className="text-muted text-xs">{row.record_doctype} {row.record_name}</span>}
      {row.kind === 'flow' ? (
        <>
          {row.questions != null && <pre className="text-xs whitespace-pre-wrap">{JSON.stringify(row.questions, null, 2)}</pre>}
          {row.chat && <div><a className={primaryButton} href={row.chat}>Answer in chat</a></div>}
        </>
      ) : (
        <>
          {row.instructions && <p>{row.instructions}</p>}
          {row.draft_text != null && (row.allow_edit ? <textarea aria-label="Draft" className="studio-field" rows={5} value={text} onChange={(event) => setText(event.target.value)} /> : <pre className="text-xs whitespace-pre-wrap">{row.draft_text}</pre>)}
          {row.evidence != null && <details><summary className="cursor-pointer text-xs">Evidence</summary><pre className="text-xs whitespace-pre-wrap">{JSON.stringify(row.evidence, null, 2)}</pre></details>}
          <input aria-label="Comment" className="studio-field" placeholder="Comment (optional)" value={comment} onChange={(event) => setComment(event.target.value)} />
          <div className="flex gap-2">
            <button type="button" className={primaryButton} disabled={busy} onClick={() => decide(edited ? 'edit_and_approve' : 'approve')}>{edited ? 'Approve with edits' : 'Approve'}</button>
            <button type="button" className={secondaryButton} disabled={busy} onClick={() => decide('reject')}>Reject</button>
          </div>
        </>
      )}
      {error && <p role="alert" className="text-red-700">{error}</p>}
    </li>
  )
}
