import { useState } from 'react'
import { hub } from '../lib/api'
import { Empty, Field, Page, Pill, State, money, primaryButton, secondaryButton, useLoad } from './common'

function failed(failure: unknown, fallback: string): string {
  return failure instanceof Error ? failure.message : fallback
}

// --- MCP servers -----------------------------------------------------------------------

type McpTool = { tool_name: string; enabled: number; requires_approval: number; read_only: number; description: string }
type McpServer = {
  name: string; title: string; enabled: number; url: string; auth_type: string; engine: string | null; last_synced_on: string | null; sync_error: string | null
  tools: McpTool[]; signed_in: boolean; has_key: boolean | null
}
const AUTH_TYPES = ['None', 'API Key Header', 'Bearer Token', 'OAuth']

export function McpServersPage() {
  const loaded = useLoad(() => hub<McpServer[]>('list_mcp_servers'), 'mcp')
  const [adding, setAdding] = useState(false)
  return (
    <Page title="MCP servers" subtitle="Outside tool servers agents can use. Keys are write only." actions={<button type="button" className={primaryButton} onClick={() => setAdding(true)}>Add server</button>}>
      {adding && <McpForm done={() => { setAdding(false); loaded.reload() }} />}
      <State loaded={loaded}>
        {loaded.data && (loaded.data.length ? (
          <ul className="grid gap-3">{loaded.data.map((server) => <McpCard key={server.name} server={server} changed={loaded.reload} />)}</ul>
        ) : <Empty>No MCP servers yet. Add one to give agents its tools.</Empty>)}
      </State>
    </Page>
  )
}

function McpForm({ server, done }: { server?: McpServer; done: () => void }) {
  const [values, setValues] = useState({ title: server?.title ?? '', url: server?.url ?? '', auth_type: server?.auth_type ?? 'None', header_name: '', api_key: '' })
  const [error, setError] = useState('')
  const set = (key: keyof typeof values, value: string) => setValues((current) => ({ ...current, [key]: value }))
  const needsKey = values.auth_type === 'API Key Header' || values.auth_type === 'Bearer Token'
  async function save() {
    setError('')
    try {
      const { header_name, api_key, ...rest } = values  // empty means keep what is saved
      await hub('save_mcp_server', { values: JSON.stringify({ ...rest, ...(header_name && { header_name }), ...(api_key && { api_key }) }), name: server?.name }, true)
      done()
    } catch (failure) {
      setError(failed(failure, 'Save failed'))
    }
  }
  return (
    <div className="surface-flat mb-4 grid max-w-xl gap-3 rounded-xl p-4">
      <Field label="Title"><input className="studio-field" value={values.title} onChange={(event) => set('title', event.target.value)} /></Field>
      <Field label="Address" hint="The server's MCP address, starting with https://."><input className="studio-field" value={values.url} onChange={(event) => set('url', event.target.value)} /></Field>
      <Field label="Authentication">
        <select className="studio-field" value={values.auth_type} onChange={(event) => set('auth_type', event.target.value)}>{AUTH_TYPES.map((type) => <option key={type}>{type}</option>)}</select>
      </Field>
      {values.auth_type === 'API Key Header' && <Field label="Header name"><input className="studio-field" value={values.header_name} onChange={(event) => set('header_name', event.target.value)} /></Field>}
      {needsKey && <Field label="Key" hint={server?.has_key ? 'A key is set. Leave this empty to keep it.' : undefined}><input type="password" autoComplete="off" className="studio-field" value={values.api_key} onChange={(event) => set('api_key', event.target.value)} /></Field>}
      <div className="flex gap-2"><button type="button" className={primaryButton} onClick={save}>Save</button><button type="button" className={secondaryButton} onClick={done}>Cancel</button></div>
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
    </div>
  )
}

function McpCard({ server, changed }: { server: McpServer; changed: () => void }) {
  const [editing, setEditing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  async function act(work: () => Promise<unknown>, done: string) {
    setBusy(true)
    setMessage('')
    try {
      await work()
      setMessage(done)
      changed()
    } catch (failure) {
      setMessage(failed(failure, 'The request failed'))
    } finally {
      setBusy(false)
    }
  }
  async function signIn() {
    try {
      window.location.href = await hub<string>('mcp_login_url', { server: server.name }, true)
    } catch (failure) {
      setMessage(failed(failure, 'Could not start the sign-in'))
    }
  }
  if (editing) return <li><McpForm server={server} done={() => { setEditing(false); changed() }} /></li>
  return (
    <li className="surface-flat grid gap-2 rounded-xl p-4 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span><b>{server.title || server.name}</b> <span className="text-light text-xs">{server.url}</span></span>
        <span className="flex flex-wrap items-center gap-2">
          <Pill tone={server.enabled ? 'good' : 'plain'}>{server.enabled ? 'On' : 'Off'}</Pill>
          {server.engine && <Pill>{server.engine}</Pill>}
          {server.has_key === false && <Pill tone="warn">No key</Pill>}
          {server.auth_type === 'OAuth' && (server.signed_in
            ? <button type="button" className={secondaryButton} disabled={busy} onClick={() => act(() => hub('mcp_sign_out', { server: server.name }, true), 'Signed out.')}>Sign out</button>
            : <button type="button" className={secondaryButton} onClick={signIn}>Sign in</button>)}
          <button type="button" className={secondaryButton} disabled={busy} onClick={() => act(() => hub('sync_mcp_server', { server: server.name }, true), 'Tools synced.')}>Sync tools</button>
          <button type="button" className={secondaryButton} onClick={() => setEditing(true)}>Edit</button>
        </span>
      </div>
      <span className="text-light text-xs">{server.last_synced_on ? `Last synced ${String(server.last_synced_on).slice(0, 16)}` : 'Never synced'}</span>
      {server.sync_error && <p role="alert" className="text-red-700">{server.sync_error}</p>}
      {server.tools.length > 0 && (
        <ul className="divide-y divide-[var(--border-color)]">
          {server.tools.map((tool) => (
            <li key={tool.tool_name} className="flex flex-wrap items-center justify-between gap-2 py-1.5">
              <span><b>{tool.tool_name}</b>{tool.read_only ? <span className="text-light text-xs"> read only</span> : null}<span className="text-muted block text-xs">{tool.description}</span></span>
              <span className="flex gap-3 text-xs">
                <label className="flex items-center gap-1"><input type="checkbox" checked={!!tool.enabled} disabled={busy} onChange={() => act(() => hub('set_mcp_tool', { server: server.name, tool_name: tool.tool_name, enabled: tool.enabled ? 0 : 1 }, true), 'Saved.')} />On</label>
                <label className="flex items-center gap-1"><input type="checkbox" checked={!!tool.requires_approval} disabled={busy} onChange={() => act(() => hub('set_mcp_tool', { server: server.name, tool_name: tool.tool_name, requires_approval: tool.requires_approval ? 0 : 1 }, true), 'Saved.')} />Ask for approval</label>
              </span>
            </li>
          ))}
        </ul>
      )}
      {message && <p role="status" className="text-xs">{message}</p>}
    </li>
  )
}

// --- channels --------------------------------------------------------------------------

type Gateway = { name: string; gateway_name: string; adapter: string; enabled: number; run_as: string; default_agent: string | null; default_workflow: string | null; after_hours_mode: string | null; outbox_waiting: number }
type Adapter = { name: string; title: string; engine: string | null }

export function ChannelsPage() {
  const loaded = useLoad(() => hub<{ gateways: Gateway[]; adapters: Adapter[] }>('list_channels'), 'channels')
  return (
    <Page title="Channels" subtitle="Where people talk to agents: the web widget, and channels that engines add." actions={<a className={primaryButton} href="/app/channel-gateway/new">New gateway</a>}>
      <State loaded={loaded}>
        {loaded.data && (
          <>
            <h2 className="text-heading mb-2 text-sm font-bold">Gateways</h2>
            {loaded.data.gateways.length ? (
              <div className="surface-flat mb-8 overflow-x-auto rounded-xl">
                <table className="w-full text-left text-sm">
                  <thead className="text-muted text-xs"><tr><th className="p-3">Gateway</th><th>Channel</th><th>Answers with</th><th>Run as</th><th>After hours</th><th>Waiting to send</th><th>Status</th></tr></thead>
                  <tbody>
                    {loaded.data.gateways.map((gateway) => (
                      <tr key={gateway.name} className="border-t border-[var(--border-color)]">
                        <td className="p-3"><a className="text-heading font-bold" href={`/app/channel-gateway/${encodeURIComponent(gateway.name)}`}>{gateway.gateway_name || gateway.name}</a></td>
                        <td>{gateway.adapter}</td>
                        <td>{gateway.default_agent || gateway.default_workflow || '–'}</td>
                        <td>{gateway.run_as}</td>
                        <td>{gateway.after_hours_mode || '–'}</td>
                        <td>{gateway.outbox_waiting ? <Pill tone="warn">{gateway.outbox_waiting}</Pill> : 0}</td>
                        <td><Pill tone={gateway.enabled ? 'good' : 'plain'}>{gateway.enabled ? 'On' : 'Off'}</Pill></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <div className="mb-8"><Empty>No gateways yet. A gateway connects a channel to an agent or a workflow.</Empty></div>}
            <h2 className="text-heading mb-2 text-sm font-bold">Channel types</h2>
            <ul className="surface-flat divide-y divide-[var(--border-color)] rounded-xl text-sm">
              <li className="px-4 py-2"><b>Web widget</b> <span className="text-light text-xs">built in. Set it up on an agent's Embed tab with a public API key.</span></li>
              {loaded.data.adapters.map((adapter) => <li key={adapter.name} className="px-4 py-2"><b>{adapter.title}</b> <span className="text-light text-xs">{adapter.engine ? `from ${adapter.engine}` : adapter.name}</span></li>)}
              {!loaded.data.adapters.length && <li className="text-muted px-4 py-2 text-xs">WhatsApp, email and other channels appear here when an engine that provides them is installed.</li>}
            </ul>
          </>
        )}
      </State>
    </Page>
  )
}

// --- API keys --------------------------------------------------------------------------

type ApiKey = {
  name: string; label: string; key_type: 'Secret' | 'Public'; enabled: number; owner_user: string; key_id: string; expires_on: string | null; last_used: string | null
  scope_chat: number; scope_run_function: number; scope_read_runs: number; allowed_origins: string; agents: string[]; functions: string[]
}
type NewKey = { label: string; key_type: 'Secret' | 'Public'; scope_chat: number; scope_run_function: number; scope_read_runs: number; allowed_origins: string; expires_on: string; agents: string; functions: string }
const BLANK_KEY: NewKey = { label: '', key_type: 'Secret', scope_chat: 1, scope_run_function: 0, scope_read_runs: 0, allowed_origins: '', expires_on: '', agents: '', functions: '' }

function lines(value: string): string[] {
  return value.split(/[\n,]/).map((item) => item.trim()).filter(Boolean)
}

export function ApiKeysPage() {
  const loaded = useLoad(() => hub<ApiKey[]>('list_api_keys'), 'keys')
  const [form, setForm] = useState<NewKey | null>(null)
  const [made, setMade] = useState<{ key: string; key_id: string } | null>(null)
  const [error, setError] = useState('')
  const [snippet, setSnippet] = useState<{ key: string; agent: string; text: string } | null>(null)

  async function create() {
    if (!form) return
    setError('')
    try {
      const out = await hub<{ key: string; key_id: string }>('create_api_key', { values: JSON.stringify({ ...form, agents: lines(form.agents), functions: lines(form.functions) }) }, true)
      setMade(out)
      setForm(null)
      loaded.reload()
    } catch (failure) {
      setError(failed(failure, 'Could not make the key'))
    }
  }
  async function revoke(key: ApiKey) {
    if (!window.confirm(`Revoke ${key.label || key.key_id}? Anything that uses it stops working at once.`)) return
    setError('')
    try {
      await hub('revoke_api_key', { name: key.name }, true)
      loaded.reload()
    } catch (failure) {
      setError(failed(failure, 'Could not revoke the key'))
    }
  }
  async function embed(key: ApiKey, agent: string) {
    setError('')
    try {
      const out = await hub<{ snippet: string }>('embed_snippet', { key: key.name, agent })
      setSnippet({ key: key.name, agent, text: out.snippet })
    } catch (failure) {
      setError(failed(failure, 'Could not make the snippet'))
    }
  }
  const set = <K extends keyof NewKey>(key: K, value: NewKey[K]) => setForm((current) => (current ? { ...current, [key]: value } : current))

  return (
    <Page title="API keys" subtitle="Keys for outside apps and the chat widget. A key's full text is shown once, when it is made." actions={<button type="button" className={primaryButton} onClick={() => { setMade(null); setForm(BLANK_KEY) }}>New key</button>}>
      {made && (
        <div role="status" className="mb-4 rounded-xl border border-amber-300 bg-amber-50 p-4 text-sm text-amber-900">
          <b>Copy this key now. It is not shown again.</b>
          <pre className="mt-2 text-xs break-all whitespace-pre-wrap">{made.key}</pre>
          <div className="mt-2 flex gap-2">
            <button type="button" className={secondaryButton} onClick={() => navigator.clipboard?.writeText(made.key)}>Copy</button>
            <button type="button" className={secondaryButton} onClick={() => setMade(null)}>Done</button>
          </div>
        </div>
      )}
      {form && (
        <div className="surface-flat mb-4 grid max-w-xl gap-3 rounded-xl p-4">
          <Field label="Label"><input className="studio-field" value={form.label} onChange={(event) => set('label', event.target.value)} /></Field>
          <Field label="Kind" hint="A public key goes in a web page and can only chat with the agents it names. A secret key stays on a server.">
            <select className="studio-field" value={form.key_type} onChange={(event) => set('key_type', event.target.value as NewKey['key_type'])}><option>Secret</option><option>Public</option></select>
          </Field>
          <fieldset className="flex flex-wrap gap-4 text-sm">
            <legend className="text-heading mb-1 text-xs font-bold">May</legend>
            <label className="flex items-center gap-1"><input type="checkbox" checked={!!form.scope_chat} onChange={(event) => set('scope_chat', event.target.checked ? 1 : 0)} />Chat with agents</label>
            <label className="flex items-center gap-1"><input type="checkbox" checked={!!form.scope_run_function} onChange={(event) => set('scope_run_function', event.target.checked ? 1 : 0)} />Run AI Functions</label>
            <label className="flex items-center gap-1"><input type="checkbox" checked={!!form.scope_read_runs} onChange={(event) => set('scope_read_runs', event.target.checked ? 1 : 0)} />Read runs</label>
          </fieldset>
          <Field label="Agents" hint="One per line. Empty for none."><textarea className="studio-field" rows={2} value={form.agents} onChange={(event) => set('agents', event.target.value)} /></Field>
          <Field label="AI Functions" hint="One per line."><textarea className="studio-field" rows={2} value={form.functions} onChange={(event) => set('functions', event.target.value)} /></Field>
          {form.key_type === 'Public' && <Field label="Allowed web sites" hint="One origin per line, such as https://www.example.com."><textarea className="studio-field" rows={2} value={form.allowed_origins} onChange={(event) => set('allowed_origins', event.target.value)} /></Field>}
          <Field label="Expires on"><input type="date" className="studio-field" value={form.expires_on} onChange={(event) => set('expires_on', event.target.value)} /></Field>
          <div className="flex gap-2"><button type="button" className={primaryButton} onClick={create}>Make key</button><button type="button" className={secondaryButton} onClick={() => setForm(null)}>Cancel</button></div>
        </div>
      )}
      {error && <p role="alert" className="mb-3 text-sm text-red-700">{error}</p>}
      <State loaded={loaded}>
        {loaded.data && (loaded.data.length ? (
          <ul className="grid gap-2">
            {loaded.data.map((key) => (
              <li key={key.name} className="surface-flat grid gap-2 rounded-xl p-4 text-sm">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span><b>{key.label || key.name}</b> <code className="text-light text-xs">{key.key_id}</code></span>
                  <span className="flex items-center gap-2">
                    <Pill>{key.key_type}</Pill>
                    <Pill tone={key.enabled ? 'good' : 'bad'}>{key.enabled ? 'Active' : 'Revoked'}</Pill>
                    {!!key.enabled && <button type="button" className={secondaryButton} onClick={() => revoke(key)}>Revoke</button>}
                  </span>
                </div>
                <span className="text-muted text-xs">
                  {[key.scope_chat && 'chat', key.scope_run_function && 'run functions', key.scope_read_runs && 'read runs'].filter(Boolean).join(', ') || 'no scopes'}
                  {key.agents.length > 0 && `, agents: ${key.agents.join(', ')}`}
                  {key.functions.length > 0 && `, functions: ${key.functions.join(', ')}`}
                  {`. Last used ${key.last_used ? String(key.last_used).slice(0, 16) : 'never'}`}
                  {key.expires_on && `, expires ${key.expires_on}`}
                </span>
                {key.key_type === 'Public' && !!key.enabled && key.agents.length > 0 && (
                  <div className="flex flex-wrap gap-2">{key.agents.map((agent) => <button key={agent} type="button" className={secondaryButton} onClick={() => embed(key, agent)}>Embed code for {agent}</button>)}</div>
                )}
                {snippet?.key === key.name && <pre aria-label="Embed code" className="rounded-lg bg-[var(--subtle-fg)] p-3 text-xs whitespace-pre-wrap">{snippet.text}</pre>}
              </li>
            ))}
          </ul>
        ) : <Empty>No API keys yet.</Empty>)}
      </State>
    </Page>
  )
}

// --- engines ---------------------------------------------------------------------------

type Engine = {
  app: string; title: string; version: string | null; status: string; enabled: number; description: string | null; settings_doctype: string | null; settings_link?: string
  spend_this_month: number; last_error: string | null; studio_pages: { route: string; label: string }[]
}

export function EnginesPage() {
  const loaded = useLoad(() => hub<Engine[]>('engine_overview'), 'engines')
  return (
    <Page title="Engines" subtitle="Apps that add agents, AI Functions, channels and pages to the hub.">
      <State loaded={loaded}>
        {loaded.data && (loaded.data.length ? (
          <ul className="grid gap-3 md:grid-cols-2">
            {loaded.data.map((engine) => (
              <li key={engine.app} className="surface-flat grid gap-2 rounded-xl p-4 text-sm">
                <div className="flex items-center justify-between gap-2">
                  <span><b>{engine.title || engine.app}</b> <span className="text-light text-xs">{engine.app}{engine.version ? ` ${engine.version}` : ''}</span></span>
                  <Pill tone={!engine.enabled ? 'plain' : engine.last_error ? 'bad' : 'good'}>{engine.enabled ? engine.status || 'On' : 'Off'}</Pill>
                </div>
                {engine.description && <p className="text-muted">{engine.description}</p>}
                <span>Spend this month: {money(engine.spend_this_month)}</span>
                {engine.last_error && <p role="alert" className="text-xs text-red-700">{engine.last_error}</p>}
                <div className="flex flex-wrap gap-2">
                  {engine.studio_pages.map((page) => <a key={page.route} className={secondaryButton} href={`/ai/${page.route}`}>{page.label}</a>)}
                  {engine.settings_link && <a className={secondaryButton} href={engine.settings_link}>Settings</a>}
                </div>
              </li>
            ))}
          </ul>
        ) : <Empty>No engines are installed.</Empty>)}
      </State>
    </Page>
  )
}

export function SettingsPage() {
  return (
    <Page title="Settings" subtitle="Site-wide hub settings live in Desk.">
      <ul className="surface-flat divide-y divide-[var(--border-color)] rounded-xl text-sm">
        <li className="px-4 py-2"><a className="underline" href="/app/finbyzai-hub-settings">FinByzAI Hub Settings</a> <span className="text-light text-xs">kill switch, defaults</span></li>
        <li className="px-4 py-2"><a className="underline" href="/app/ai-budget">AI Budgets</a></li>
        <li className="px-4 py-2"><a className="underline" href="/app/automation-settings">Automation Settings</a></li>
        <li className="px-4 py-2"><a className="underline" href="/app/flow-provider">Flow Providers</a> <span className="text-light text-xs">model provider keys</span></li>
      </ul>
    </Page>
  )
}
