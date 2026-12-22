import { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { hub } from '../lib/api'
import { Empty, Field, Page, Pill, State, StudioLink, money, plainName, primaryButton, secondaryButton, useLoad } from './common'

type Card = {
  name: string; title: string; app: string | null; model: string | null; enabled: number; locked: boolean
  runs: number; cost_month: number; last_run: string | null; badges: string[]; grounding: string
}

type FunctionRow = { name: string; kind: string; model: string | null; enabled: number; description: string | null; runs: number; cost_month: number; old_names: string[] }
type OldAgent = { name: string; model: string | null; knowledge_base: string | null; used_by: string[] }
const KINDS = [['chat', 'Chat agents'], ['tasks', 'Task agents'], ['old', 'Not moved yet']] as const
type Kind = (typeof KINDS)[number][0]

export function AgentsPage() {
  const [kind, setKind] = useState<Kind>('chat')
  return (
    <Page title="Agents" subtitle="Chat agents hold a conversation and use tools. Task agents do one job each time, such as writing meeting minutes." actions={<StudioLink to="/agents/new" className={primaryButton}>New agent</StudioLink>}>
      <div className="mb-4 flex flex-wrap gap-2" role="group" aria-label="Kind of agent">
        {KINDS.map(([key, label]) => <button key={key} type="button" className={kind === key ? primaryButton : secondaryButton} aria-pressed={kind === key} onClick={() => setKind(key)}>{label}</button>)}
      </div>
      {kind === 'chat' ? <ChatAgents /> : <TaskAgents key={kind} old={kind === 'old'} />}
    </Page>
  )
}

function TaskAgents({ old }: { old: boolean }) {
  const loaded = useLoad(() => hub<{ functions: FunctionRow[]; old_agents: OldAgent[] }>('list_functions'), 'functions')
  const [search, setSearch] = useState('')
  const term = search.trim().toLowerCase()
  const has = (...words: (string | null)[]) => !term || words.join(' ').toLowerCase().includes(term)
  return (
    <State loaded={loaded}>
      {loaded.data && (
        <>
          <p className="text-muted mb-3 text-sm">{old ? 'These still run on the old engine. They work as before and will move to Flow.' : 'These are the AI Functions. Most were AI Agents before, and the ERP runs them in the background.'}</p>
          <input className="studio-field mb-4 max-w-xs" aria-label="Search agents" placeholder="Search agents" value={search} onChange={(event) => setSearch(event.target.value)} />
          <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {old ? loaded.data.old_agents.filter((agent) => has(agent.name)).map((agent) => (
              <li key={agent.name} className="surface-flat rounded-xl p-4">
                <div className="flex items-start justify-between gap-2"><b className="text-heading">{agent.name}</b><Pill tone="warn">Old engine</Pill></div>
                <p className="text-muted mt-1 text-xs">{agent.model || 'Default model'}</p>
                {agent.used_by.length > 0 && <p className="mt-2 text-xs"><b>Runs {agent.used_by.join(', ')}</b></p>}
              </li>
            )) : loaded.data.functions.filter((row) => has(row.name, row.description, ...row.old_names)).map((row) => (
              <li key={row.name} className="surface-flat rounded-xl p-4">
                <div className="flex items-start justify-between gap-2"><b className="text-heading">{row.old_names[0] || plainName(row.name)}</b><Pill tone={row.enabled ? 'good' : 'plain'}>{row.enabled ? 'On' : 'Off'}</Pill></div>
                <p className="text-muted mt-1 text-xs">{row.name} · {row.model || 'Default model'}</p>
                {row.description && <p className="mt-2 text-xs">{row.description}</p>}
                <p className="text-muted mt-2 text-xs">{row.runs} runs · {money(row.cost_month)} this month</p>
              </li>
            ))}
          </ul>
        </>
      )}
    </State>
  )
}

function ChatAgents() {
  const [search, setSearch] = useState('')
  const [status, setStatus] = useState('')
  const loaded = useLoad(() => hub<Card[]>('list_agents', { search: search || undefined, status: status || undefined }), `${search}|${status}`)
  return (
    <>
      <div className="mb-4 flex flex-wrap gap-2">
        <input className="studio-field max-w-xs" aria-label="Search agents" placeholder="Search agents" value={search} onChange={(event) => setSearch(event.target.value)} />
        <select className="studio-field max-w-[10rem]" aria-label="Status" value={status} onChange={(event) => setStatus(event.target.value)}>
          <option value="">All</option><option>Enabled</option><option>Disabled</option>
        </select>
      </div>
      <State loaded={loaded}>
        {loaded.data && (loaded.data.length ? (
          <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {loaded.data.map((agent) => (
              <li key={agent.name} className="surface-flat rounded-xl p-4">
                <div className="flex items-start justify-between gap-2">
                  <StudioLink to={`/agents/${encodeURIComponent(agent.name)}`} className="text-heading font-bold">{plainName(agent.title || agent.name)}</StudioLink>
                  <Pill tone={agent.enabled ? 'good' : 'plain'}>{agent.enabled ? 'On' : 'Off'}</Pill>
                </div>
                <p className="text-muted mt-1 text-xs">{agent.app || 'Custom'} · {agent.model || 'Default model'}{agent.locked ? ' · Locked' : ''}</p>
                <p className="text-muted mt-2 text-xs">{agent.runs} runs · {money(agent.cost_month)} this month</p>
                <div className="mt-2 flex flex-wrap gap-1">{agent.badges.map((badge) => <Pill key={badge}>{badge}</Pill>)}</div>
              </li>
            ))}
          </ul>
        ) : <Empty>No agents match. Create one with New agent.</Empty>)}
      </State>
    </>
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
