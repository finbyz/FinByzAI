import { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { hub } from '../lib/api'
import { Empty, Field, Page, Pill, State, StudioLink, money, plainName, primaryButton, secondaryButton, useLoad } from './common'

type Card = {
  name: string; title: string; app: string | null; model: string | null; enabled: number; locked: boolean
  runs: number; cost_month: number; last_run: string | null; badges: string[]; grounding: string
}

type FunctionRow = { name: string; model: string | null; enabled: number; description: string | null; runs: number; cost_month: number; old_names: string[]; used_by: string[] }
type OldAgent = { name: string; model: string | null; used_by: string[] }
type Kind = 'Chat' | 'Task' | 'Old engine'
type Row = { key: string; kind: Kind; title: string; id: string; to?: string; href?: string; enabled: boolean; model: string | null; detail?: string | null; use: string; usedBy: string[]; badges: string[]; words: string }

const KINDS: [Kind, string, string][] = [
  ['Chat', 'Chat', 'Holds a conversation and uses tools.'],
  ['Task', 'Task', 'Does one job each time the ERP calls it, such as writing meeting minutes.'],
  ['Old engine', 'Old engine', 'Works as before. It has not moved to the new engine yet.'],
]

/** Every agent once. If the task and old lists fail to load, the chat agents still show. */
async function loadAgents(): Promise<{ rows: Row[]; partial: boolean }> {
  const [chat, rest] = await Promise.all([
    hub<Card[]>('list_agents'),
    hub<{ functions: FunctionRow[]; old_agents: OldAgent[] }>('list_functions').catch(() => null),
  ])
  const use = (runs: number, cost: number) => `${runs} runs · ${money(cost)} this month`
  const rows: Omit<Row, 'words'>[] = [
    ...chat.map((agent) => ({
      key: `chat:${agent.name}`, kind: 'Chat' as const, title: plainName(agent.title || agent.name), id: agent.name, to: `/agents/${encodeURIComponent(agent.name)}`, enabled: !!agent.enabled,
      model: agent.model, use: use(agent.runs, agent.cost_month), usedBy: [], badges: [...agent.badges.filter((badge) => badge !== 'Chat'), ...(agent.locked ? ['Locked'] : [])],
    })),
    ...(rest?.functions || []).map((row) => ({
      key: `task:${row.name}`, kind: 'Task' as const, title: row.old_names[0] || plainName(row.name), id: row.name, href: `/desk/ai-function/${encodeURIComponent(row.name)}`, enabled: !!row.enabled,
      model: row.model, detail: row.description?.startsWith('Converted from AI Agent') ? null : row.description, use: use(row.runs, row.cost_month), usedBy: row.used_by, badges: [],
    })),
    ...(rest?.old_agents || []).map((agent) => ({
      key: `old:${agent.name}`, kind: 'Old engine' as const, title: agent.name, id: '', href: `/desk/ai-agent/${encodeURIComponent(agent.name)}`, enabled: true,
      model: agent.model, use: 'The old engine does not count runs', usedBy: agent.used_by, badges: [],
    })),
  ]
  return { rows: rows.map((row) => ({ ...row, words: [row.title, row.id, row.detail, ...row.usedBy].join(' ').toLowerCase() })), partial: !rest }
}

export function AgentsPage() {
  const loaded = useLoad(loadAgents, 'agents')
  const [search, setSearch] = useState('')
  const [kind, setKind] = useState<Kind | ''>('')
  const [status, setStatus] = useState('')
  const all = loaded.data?.rows || []
  const term = search.trim().toLowerCase()
  const rows = all.filter((row) => (!kind || row.kind === kind) && (!term || row.words.includes(term)) && (!status || row.enabled === (status === 'On')))
  const filter = (value: Kind | '', label: string, count: number) => (
    <button key={label} type="button" className={kind === value ? primaryButton : secondaryButton} aria-pressed={kind === value} onClick={() => setKind(value)}>{label} {count}</button>
  )
  return (
    <Page title="Agents" subtitle="Every AI agent in this ERP, in one list." actions={<StudioLink to="/agents/new" className={primaryButton}>New agent</StudioLink>}>
      <State loaded={loaded}>
        {loaded.data && (
          <>
            <div className="mb-2 flex flex-wrap gap-2" role="group" aria-label="Kind of agent">
              {filter('', 'All', all.length)}
              {KINDS.map(([value, label]) => filter(value, label, all.filter((row) => row.kind === value).length))}
            </div>
            <p className="text-muted mb-4 text-sm">{KINDS.find(([value]) => value === kind)?.[2] || 'Chat agents hold a conversation. Task agents do one job each time. Old engine agents have not moved yet.'}</p>
            {loaded.data.partial && <p className="text-muted mb-4 text-sm">Only chat agents are shown. The other agents could not be loaded: reload the page, or ask for access if this stays.</p>}
            <div className="mb-4 flex flex-wrap gap-2">
              <input className="studio-field max-w-xs" aria-label="Search agents" placeholder="Search by name or settings page" value={search} onChange={(event) => setSearch(event.target.value)} />
              <select className="studio-field max-w-[10rem]" aria-label="Status" value={status} onChange={(event) => setStatus(event.target.value)}>
                <option value="">On and off</option><option>On</option><option>Off</option>
              </select>
            </div>
            {rows.length ? (
              <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">{rows.map((row) => <AgentCard key={row.key} row={row} />)}</ul>
            ) : <Empty>No agents match.</Empty>}
          </>
        )}
      </State>
    </Page>
  )
}

function AgentCard({ row }: { row: Row }) {
  const name = 'text-heading min-w-0 break-words font-bold'
  return (
    <li className="surface-flat rounded-xl p-4">
      <div className="flex items-start justify-between gap-2">
        {row.to ? <StudioLink to={row.to} className={name}>{row.title}</StudioLink> : <a href={row.href} className={name}>{row.title}</a>}
        <span className="flex shrink-0 gap-1"><Pill tone={row.kind === 'Old engine' ? 'warn' : 'plain'}>{row.kind}</Pill><Pill tone={row.enabled ? 'good' : 'plain'}>{row.enabled ? 'On' : 'Off'}</Pill></span>
      </div>
      <p className="text-muted mt-1 break-words text-xs">{[row.id, row.model || 'Default model'].filter(Boolean).join(' · ')}</p>
      {row.detail && <p className="mt-2 text-xs">{row.detail}</p>}
      {row.usedBy.length > 0 && <p className="mt-2 text-xs"><b>Chosen in</b> {row.usedBy.join(', ')}</p>}
      {row.kind === 'Old engine' && !row.usedBy.length && <p className="text-muted mt-2 text-xs">No settings page chooses it. App code may still call it by name.</p>}
      <p className="text-muted mt-2 text-xs">{row.use}</p>
      {row.badges.length > 0 && <div className="mt-2 flex flex-wrap gap-1">{row.badges.map((badge) => <Pill key={badge}>{badge}</Pill>)}</div>}
    </li>
  )
}

type Detail = {
  name?: string; title: string; description: string; enabled: number; locked: boolean; app: string | null; model: string | null
  max_iterations: number; token_budget: number; instructions: string; public: number
  skills: string[]; knowledge_bases: string[]; tools: { name: string; requires_confirmation: boolean; description: string }[]
  profile: { grounding_mode: string; owner_user?: string; notes?: string; widget_enabled?: number }
  budget: { limit_cost?: number; limit_tokens?: number; warn_at_percent?: number; action?: string } | null
  automations: { name: string; title: string; enabled: number; status: string }[]
  can_write: boolean
}

const TABS = ['Identity', 'Instructions and skills', 'Knowledge and grounding', 'Tools and MCP', 'Automations', 'Channels and embed', 'Budget', 'Advanced'] as const
type Tab = (typeof TABS)[number]

const BLANK: Detail = {
  title: '', description: '', enabled: 1, locked: false, app: null, model: null, max_iterations: 10, token_budget: 0, instructions: '', public: 0,
  skills: [], knowledge_bases: [], tools: [], profile: { grounding_mode: 'Off' }, budget: null, automations: [], can_write: true,
}

export function AgentEditorPage() {
  const { agentId = '' } = useParams()
  const isNew = agentId === 'new'
  const loaded = useLoad(() => (isNew ? Promise.resolve(BLANK) : hub<Detail>('get_agent', { name: agentId })), agentId)
  return (
    <Page title={isNew ? 'New agent' : loaded.data?.title || agentId} actions={<StudioLink to="/agents" className={secondaryButton}>All agents</StudioLink>}>
      <State loaded={loaded}>{loaded.data && <Editor key={agentId + String(loaded.data.title)} initial={loaded.data} id={isNew ? undefined : agentId} />}</State>
    </Page>
  )
}

function Editor({ initial, id }: { initial: Detail; id?: string }) {
  const [form, setForm] = useState<Detail>(initial)
  const [tab, setTab] = useState<Tab>('Identity')
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null)
  const [saving, setSaving] = useState(false)
  const navigate = useNavigate()
  const models = useLoad(() => hub<{ models: { name: string; title: string; embedding: number }[] }>('list_models'), 'models')
  const readOnly = !form.can_write
  const locked = form.locked
  const set = <K extends keyof Detail>(key: K, value: Detail[K]) => setForm((current) => ({ ...current, [key]: value }))
  useEffect(() => setForm(initial), [initial])

  async function save() {
    setMessage(null)
    if (!form.model) return setMessage({ ok: false, text: 'Choose a model.' })
    setSaving(true)
    const values = locked
      ? { enabled: form.enabled, model: form.model }
      : {
          title: form.title, description: form.description, enabled: form.enabled, model: form.model, max_iterations: form.max_iterations,
          token_budget: form.token_budget, instructions: form.instructions, public: form.public,
          skills: form.skills, knowledge_bases: form.knowledge_bases, tools: form.tools.map((tool) => tool.name),
          profile: { grounding_mode: form.profile.grounding_mode, notes: form.profile.notes ?? '' },
          budget: form.budget ?? { limit_cost: 0, limit_tokens: 0 },
        }
    try {
      const saved = await hub<Detail & { name: string }>('save_agent', { values: JSON.stringify(values), name: id }, true)
      setMessage({ ok: true, text: 'Saved.' })
      if (!id) navigate(`/agents/${encodeURIComponent(saved.name)}`)
    } catch (error) {
      setMessage({ ok: false, text: error instanceof Error ? error.message : 'Save failed' })
    } finally {
      setSaving(false)
    }
  }

  async function openChat() {
    if (!id) return
    try {
      const chat = await hub<{ url: string }>('open_chat', { agent: id }, true)
      window.location.href = chat.url
    } catch (error) {
      setMessage({ ok: false, text: error instanceof Error ? error.message : 'Could not open chat' })
    }
  }

  const text = (key: 'title' | 'description' | 'instructions', label: string, rows = 0, hint?: string) => (
    <Field label={label} hint={hint}>
      {rows ? (
        <textarea className="studio-field" rows={rows} disabled={readOnly || locked} value={form[key] ?? ''} onChange={(event) => set(key, event.target.value)} />
      ) : (
        <input className="studio-field" disabled={readOnly || locked} value={form[key] ?? ''} onChange={(event) => set(key, event.target.value)} />
      )}
    </Field>
  )

  return (
    <div>
      {locked && <p className="mb-4 rounded-lg bg-amber-50 p-3 text-sm text-amber-900">This agent is declared in code by {form.app}. You can turn it on or off and choose its model. Everything else is read only.</p>}
      <div role="tablist" aria-label="Agent sections" className="mb-5 flex flex-wrap border-b border-[var(--border-color)]">
        {TABS.map((name) => <button key={name} role="tab" type="button" className="studio-tab" aria-selected={tab === name} onClick={() => setTab(name)}>{name}</button>)}
      </div>
      <div role="tabpanel" className="grid max-w-3xl gap-4">
        {tab === 'Identity' && (
          <>
            {text('title', 'Title')}
            {text('description', 'Description', 3)}
            <Field label="Model">
              <select className="studio-field" disabled={readOnly} value={form.model ?? ''} onChange={(event) => set('model', event.target.value || null)}>
                <option value="" disabled>Choose a model</option>
                {(models.data?.models ?? []).filter((model) => !model.embedding).map((model) => <option key={model.name} value={model.name}>{model.title || model.name}</option>)}
              </select>
            </Field>
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" disabled={readOnly} checked={!!form.enabled} onChange={(event) => set('enabled', event.target.checked ? 1 : 0)} />Enabled</label>
          </>
        )}
        {tab === 'Instructions and skills' && (
          <>
            {text('instructions', 'Instructions', 12, 'What the agent is for and how it should answer.')}
            <Field label="Skills" hint="One skill name per line. Manage skills on the Skills page.">
              <textarea className="studio-field" rows={4} disabled={readOnly || locked} value={form.skills.join('\n')} onChange={(event) => set('skills', event.target.value.split('\n').map((line) => line.trim()).filter(Boolean))} />
            </Field>
          </>
        )}
        {tab === 'Knowledge and grounding' && (
          <>
            <Field label="Grounding" hint="With grounding on, the agent answers from the knowledge bases below and says so when it cannot.">
              <select className="studio-field" disabled={readOnly || locked} value={form.profile.grounding_mode} onChange={(event) => set('profile', { ...form.profile, grounding_mode: event.target.value })}>
                <option>Off</option><option>Prefer</option><option>Strict</option>
              </select>
            </Field>
            <Field label="Knowledge bases" hint="One name per line.">
              <textarea className="studio-field" rows={4} disabled={readOnly || locked} value={form.knowledge_bases.join('\n')} onChange={(event) => set('knowledge_bases', event.target.value.split('\n').map((line) => line.trim()).filter(Boolean))} />
            </Field>
          </>
        )}
        {tab === 'Tools and MCP' && (
          <>
            <Field label="Tools" hint="One Flow Tool name per line, such as finbyzai/ask_knowledge. MCP tools appear here after Flow lists them.">
              <textarea className="studio-field" rows={8} disabled={readOnly || locked} value={form.tools.map((tool) => tool.name).join('\n')} onChange={(event) => set('tools', event.target.value.split('\n').map((line) => line.trim()).filter(Boolean).map((name) => ({ name, requires_confirmation: false, description: '' })))} />
            </Field>
            <ul className="text-muted text-xs">{form.tools.filter((tool) => tool.requires_confirmation).map((tool) => <li key={tool.name}>{tool.name} asks for approval</li>)}</ul>
          </>
        )}
        {tab === 'Automations' && (
          form.automations.length ? (
            <ul className="surface-flat divide-y divide-[var(--border-color)] rounded-xl">
              {form.automations.map((automation) => <li key={automation.name} className="flex justify-between px-4 py-2 text-sm"><a href={`/app/agent-automation/${encodeURIComponent(automation.name)}`}>{automation.title || automation.name}</a><Pill tone={automation.enabled ? 'good' : 'plain'}>{automation.status || (automation.enabled ? 'On' : 'Off')}</Pill></li>)}
            </ul>
          ) : <Empty>No automations for this agent yet. {id && <a href="/app/agent-automation/new">Create one in Desk</a>}</Empty>
        )}
        {tab === 'Channels and embed' && (
          <>
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" disabled={readOnly || locked} checked={!!form.public} onChange={(event) => set('public', event.target.checked ? 1 : 0)} />Public agent (visible to Guest in Flow)</label>
            <p className="text-muted text-sm">Widget and embed settings live on the agent's profile. {id && <a href={`/app/ai-agent-profile?agent=${encodeURIComponent(id)}`}>Open profile in Desk</a>}</p>
          </>
        )}
        {tab === 'Budget' && (
          <>
            <p className="text-muted text-sm">Monthly limit for this agent. Leave both at 0 for no limit.</p>
            <Field label="Cost limit (USD)"><input type="number" min={0} step="0.01" className="studio-field" disabled={readOnly || locked} value={form.budget?.limit_cost ?? 0} onChange={(event) => set('budget', { ...(form.budget ?? {}), limit_cost: Number(event.target.value) })} /></Field>
            <Field label="Token limit"><input type="number" min={0} className="studio-field" disabled={readOnly || locked} value={form.budget?.limit_tokens ?? 0} onChange={(event) => set('budget', { ...(form.budget ?? {}), limit_tokens: Number(event.target.value) })} /></Field>
          </>
        )}
        {tab === 'Advanced' && (
          <>
            <Field label="Maximum steps per run"><input type="number" min={1} className="studio-field" disabled={readOnly || locked} value={form.max_iterations} onChange={(event) => set('max_iterations', Number(event.target.value))} /></Field>
            <Field label="Token budget per run (0 for Flow default)"><input type="number" min={0} className="studio-field" disabled={readOnly || locked} value={form.token_budget} onChange={(event) => set('token_budget', Number(event.target.value))} /></Field>
            <Field label="Notes"><textarea className="studio-field" rows={3} disabled={readOnly || locked} value={form.profile.notes ?? ''} onChange={(event) => set('profile', { ...form.profile, notes: event.target.value })} /></Field>
          </>
        )}
      </div>
      <div className="mt-6 flex items-center gap-3">
        <button type="button" className={primaryButton} disabled={saving || readOnly} onClick={save}>{saving ? 'Saving' : 'Save'}</button>
        {id && <button type="button" className={secondaryButton} onClick={openChat}>Open chat</button>}
        {message && <span role={message.ok ? 'status' : 'alert'} className={message.ok ? 'text-sm text-emerald-700' : 'text-sm text-red-700'}>{message.text}</span>}
      </div>
    </div>
  )
}
