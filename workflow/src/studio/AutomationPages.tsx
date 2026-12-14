import { useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { PolicyConditionEditor } from '../components/InspectorHelpers'
import { fetchFieldCatalog, hub, searchDoctypes } from '../lib/api'
import type { ConditionExpression, FieldCatalogItem } from '../types'
import { Empty, Field, Page, Pill, State, StudioLink, money, primaryButton, secondaryButton, useLoad } from './common'

type Row = { name: string; title: string; enabled: number; status: string; target: string; when: string; primary_doctype: string; runs: number; last_fired: string | null; cost_recent: number; last_error: string | null }

export function AutomationsPage() {
  const loaded = useLoad(() => hub<Row[]>('list_automations'), 'automations')
  return (
    <Page title="Automations" subtitle="An automation runs an agent or an AI Function when something happens to a record." actions={<StudioLink to="/automations/new" className={primaryButton}>New automation</StudioLink>}>
      <State loaded={loaded}>
        {loaded.data && (loaded.data.length ? (
          <div className="surface-flat overflow-x-auto rounded-xl">
            <table className="w-full text-left text-sm">
              <thead className="text-muted text-xs"><tr><th className="p-3">Title</th><th>Agent or function</th><th>When</th><th>Last fired</th><th>Runs</th><th>Cost (recent)</th><th>Status</th></tr></thead>
              <tbody>
                {loaded.data.map((row) => (
                  <tr key={row.name} className="border-t border-[var(--border-color)]">
                    <td className="p-3"><StudioLink to={`/automations/${encodeURIComponent(row.name)}`} className="text-heading font-bold">{row.title}</StudioLink><span className="text-light block text-xs">{row.primary_doctype}</span></td>
                    <td>{row.target}</td>
                    <td>{row.when}</td>
                    <td>{row.last_fired ? String(row.last_fired).slice(0, 16) : '–'}</td>
                    <td>{row.runs}</td>
                    <td>{money(row.cost_recent)}</td>
                    <td><Pill tone={row.status === 'Error' ? 'bad' : row.enabled ? 'good' : 'plain'}>{row.status === 'Error' ? 'Error' : row.enabled ? 'On' : 'Off'}</Pill></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : <Empty>No automations yet. An automation watches a record type, runs an agent, and writes the answer back. Start with New automation.</Empty>)}
      </State>
    </Page>
  )
}

type When = { type: string; config: Record<string, unknown> }
type Then = { type: string; [key: string]: unknown }
type Form = {
  title: string; primary_doctype: string; run_as: string; agent: string; ai_function: string; prompt_template: string; function_input: string
  when_json: When[]; then_json: Then[]; field_mapping: Record<string, string>
  debounce_seconds: number; max_runs_per_hour: number; max_concurrent_runs: number; show_buttons: number; chain_after: string; chain_max_cost: number
  enabled?: number; status?: string; last_error?: string | null; webhook_url?: string | null; can_write?: boolean
}
type Options = { agents: { name: string; title: string }[]; functions: { name: string; title: string }[]; automations: { name: string; title: string; primary_doctype: string }[]; users: { name: string; full_name: string }[] }
type TestResult = { valid: boolean; issues: { message?: string; code?: string }[]; prompt: string | null; path: unknown[]; note?: string }

const BLANK: Form = {
  title: '', primary_doctype: '', run_as: '', agent: '', ai_function: '', prompt_template: '', function_input: 'text', when_json: [], then_json: [], field_mapping: {},
  debounce_seconds: 0, max_runs_per_hour: 0, max_concurrent_runs: 0, show_buttons: 0, chain_after: '', chain_max_cost: 0,
}
const STEPS = ['General', 'When', 'Agent and prompt', 'Then', 'Guards', 'Test and enable'] as const
const WHEN_KINDS: Record<string, string> = {
  '': 'By hand or by button',
  'trigger.document_insert': 'A record is created',
  'trigger.document_change': 'A record changes',
  'trigger.filter_criteria': 'A record matches conditions',
  'trigger.schedule': 'On a schedule',
  'trigger.webhook': 'A webhook is called',
}
const THEN_KINDS: Record<string, { label: string; keys: string[] }> = {
  comment: { label: 'Add a comment', keys: ['text'] },
  notify: { label: 'Notify a user', keys: ['users', 'subject', 'message'] },
  todo: { label: 'Create a ToDo', keys: ['allocated_to', 'description'] },
  start_workflow: { label: 'Start a workflow', keys: ['workflow'] },
}

export function AutomationBuilderPage() {
  const { automationId = '' } = useParams()
  const isNew = automationId === 'new'
  const loaded = useLoad(() => (isNew ? Promise.resolve(BLANK) : hub<Form>('get_automation', { name: automationId })), automationId)
  const options = useLoad(() => hub<Options>('automation_options'), 'options')
  return (
    <Page title={isNew ? 'New automation' : loaded.data?.title || automationId} actions={<StudioLink to="/automations" className={secondaryButton}>All automations</StudioLink>}>
      <State loaded={loaded}>{loaded.data && !loaded.loading && options.data && <Builder key={automationId} initial={loaded.data} options={options.data} id={isNew ? undefined : automationId} />}</State>
    </Page>
  )
}

function Builder({ initial, options, id }: { initial: Form; options: Options; id?: string }) {
  const [form, setForm] = useState<Form>(initial)
  const [step, setStep] = useState(0)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const [fields, setFields] = useState<FieldCatalogItem[]>([])
  const navigate = useNavigate()
  // The page keys the builder by address and mounts it only once the record has loaded: after
  // the first save a new automation opens at its own address with its saved state, so a second
  // save updates it instead of creating another.
  const set = <K extends keyof Form>(key: K, value: Form[K]) => {
    setError('')  // it was about the form as it stood
    setForm((current) => ({ ...current, [key]: value }))
  }

  useEffect(() => {
    if (!form.primary_doctype) return setFields([])
    let live = true
    fetchFieldCatalog(form.primary_doctype, 'read').then((catalog) => live && setFields(catalog.fields ?? []), () => live && setFields([]))
    return () => { live = false }
  }, [form.primary_doctype])

  /** Only the definition: status fields change on save and must not reset a passed test. */
  function payload() {
    const { enabled: _enabled, status: _status, last_error: _error, webhook_url: _url, can_write: _write, ...definition } = form
    return definition
  }

  /** Save the form. A new automation moves to its own address unless `stay` is set. */
  async function save(stay = false): Promise<string | null> {
    setSaving(true)
    setError('')
    try {
      const saved = await hub<Form & { name: string }>('save_automation', { values: JSON.stringify(payload()), name: id }, true)
      if (!id && !stay) navigate(`/automations/${encodeURIComponent(saved.name)}`)
      setForm((current) => ({ ...current, enabled: saved.enabled, status: saved.status, last_error: saved.last_error }))
      return saved.name
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Save failed')
      return null
    } finally {
      setSaving(false)
    }
  }

  const readOnly = id !== undefined && form.can_write === false
  return (
    <div>
      <ol className="mb-6 flex flex-wrap gap-1" aria-label="Steps">
        {STEPS.map((name, index) => (
          <li key={name}><button type="button" className="studio-tab" aria-selected={step === index} aria-current={step === index ? 'step' : undefined} onClick={() => setStep(index)}>{index + 1}. {name}</button></li>
        ))}
      </ol>
      <fieldset disabled={readOnly} className="grid max-w-3xl gap-4 border-0 p-0">
        {step === 0 && <General form={form} set={set} options={options} />}
        {step === 1 && <WhenStep form={form} set={set} fields={fields} options={options} />}
        {step === 2 && <PromptStep form={form} set={set} fields={fields} options={options} />}
        {step === 3 && <ThenStep form={form} set={set} fields={fields} />}
        {step === 4 && <Guards form={form} set={set} />}
        {step === 5 && <TestStep form={form} payload={payload} save={save} id={id} reload={(patch) => setForm((current) => ({ ...current, ...patch }))} opened={(name) => navigate(`/automations/${encodeURIComponent(name)}`)} />}
      </fieldset>
      <div className="mt-6 flex items-center gap-3">
        <button type="button" className={secondaryButton} disabled={step === 0} onClick={() => setStep(step - 1)}>Back</button>
        <button type="button" className={secondaryButton} disabled={step === STEPS.length - 1} onClick={() => setStep(step + 1)}>Next</button>
        <button type="button" className={primaryButton} disabled={saving || readOnly} onClick={() => save()}>{saving ? 'Saving' : 'Save'}</button>
        {error && <span role="alert" className="text-sm text-red-700">{error}</span>}
      </div>
    </div>
  )
}

type StepProps = { form: Form; set: <K extends keyof Form>(key: K, value: Form[K]) => void }

function General({ form, set, options }: StepProps & { options: Options }) {
  const [matches, setMatches] = useState<string[]>([])
  useEffect(() => {
    const timer = window.setTimeout(() => searchDoctypes('read', form.primary_doctype).then((rows) => setMatches(rows.slice(0, 20).map((row) => row.name)), () => setMatches([])), 200)
    return () => window.clearTimeout(timer)
  }, [form.primary_doctype])
  return (
    <>
      <Field label="Title"><input className="studio-field" value={form.title} onChange={(event) => set('title', event.target.value)} /></Field>
      <Field label="Record type" hint="The kind of record this automation watches, such as Lead.">
        <input className="studio-field" list="doctype-matches" value={form.primary_doctype} onChange={(event) => set('primary_doctype', event.target.value)} />
        <datalist id="doctype-matches">{matches.map((name) => <option key={name} value={name} />)}</datalist>
      </Field>
      <Field label="Run as" hint="A named service user. Never Administrator. The automation can touch only what this user may.">
        <select className="studio-field" value={form.run_as} onChange={(event) => set('run_as', event.target.value)}>
          <option value="">Choose a user</option>
          {options.users.map((user) => <option key={user.name} value={user.name}>{user.full_name || user.name}</option>)}
          {form.run_as && !options.users.some((user) => user.name === form.run_as) && <option value={form.run_as}>{form.run_as} (not allowed)</option>}
        </select>
      </Field>
    </>
  )
}

function WhenStep({ form, set, fields, options }: StepProps & { fields: FieldCatalogItem[]; options: Options }) {
  const several = form.when_json.length > 1
  const current = form.when_json[0]
  const kind = current?.type ?? ''
  const setKind = (type: string) => set('when_json', type ? [{ type, config: {} }] : [])
  const hasCondition = ['trigger.document_insert', 'trigger.document_change', 'trigger.filter_criteria'].includes(kind)
  return (
    <>
      {several ? <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">This automation has several triggers. They are kept as they are. Edit them in the workflow canvas.</p> : (
        <>
          <Field label="Start when">
            <select className="studio-field" value={kind} onChange={(event) => setKind(event.target.value)}>{Object.entries(WHEN_KINDS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select>
          </Field>
          {hasCondition && (
            <div>
              <p className="text-heading mb-1 text-xs font-bold">{kind === 'trigger.filter_criteria' ? 'Conditions (required)' : 'Only when (optional)'}</p>
              {form.primary_doctype ? (
                <PolicyConditionEditor value={(current.config.condition as ConditionExpression | null) ?? null} fields={fields} primaryDoctype={form.primary_doctype} onChange={(condition) => set('when_json', [{ type: kind, config: { ...current.config, condition } }])} />
              ) : <p className="text-muted text-sm">Choose a record type in step 1 first.</p>}
            </div>
          )}
          {kind === 'trigger.document_change' && (
            <Field label="Only when these fields change" hint="Field names, separated by commas. Leave empty for any field.">
              <input className="studio-field" value={((current.config.watch_fields as string[]) ?? []).join(', ')} onChange={(event) => set('when_json', [{ type: kind, config: { ...current.config, watch_fields: event.target.value.split(',').map((item) => item.trim()).filter(Boolean) } }])} />
            </Field>
          )}
          {kind === 'trigger.webhook' && <p className="text-muted text-sm">{form.webhook_url ? <>Send an authenticated POST to <code>{form.webhook_url}</code>. The secret is set on the workflow after you enable this automation.</> : 'The webhook address appears after the first save.'}</p>}
          {kind === 'trigger.schedule' && <p className="text-muted text-sm">After you enable this automation, set the time in the workflow's schedule settings.</p>}
        </>
      )}
      <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={!!form.show_buttons} onChange={(event) => set('show_buttons', event.target.checked ? 1 : 0)} />Show a Run button on the record</label>
      <Field label="Run after another automation (chaining)" hint="Starts when that automation finishes on the same record, and gets its answer as input.">
        <select className="studio-field" value={form.chain_after} onChange={(event) => set('chain_after', event.target.value)}>
          <option value="">Not chained</option>
          {options.automations.filter((item) => item.primary_doctype === form.primary_doctype).map((item) => <option key={item.name} value={item.name}>{item.title}</option>)}
        </select>
      </Field>
    </>
  )
}

function PromptStep({ form, set, fields, options }: StepProps & { fields: FieldCatalogItem[]; options: Options }) {
  const [record, setRecord] = useState('')
  const [samples, setSamples] = useState<{ name: string }[]>([])
  const [preview, setPreview] = useState<{ text: string; error?: boolean } | null>(null)
  const useAgent = !form.ai_function
  useEffect(() => {
    if (!form.primary_doctype) return
    hub<{ name: string }[]>('sample_records', { doctype: form.primary_doctype }).then(setSamples, () => setSamples([]))
  }, [form.primary_doctype])
  useEffect(() => {
    if (!record || !form.prompt_template) return setPreview(null)
    const timer = window.setTimeout(() => {
      hub<{ prompt: string }>('preview_prompt', { doctype: form.primary_doctype, record_name: record, template: form.prompt_template }, true).then(
        (out) => setPreview({ text: out.prompt }),
        (failure: unknown) => setPreview({ text: failure instanceof Error ? failure.message : 'Preview failed', error: true }),
      )
    }, 400)
    return () => window.clearTimeout(timer)
  }, [record, form.prompt_template, form.primary_doctype])
  return (
    <>
      <Field label="Run">
        <select className="studio-field" value={useAgent ? 'agent' : 'function'} onChange={(event) => { set('agent', ''); set('ai_function', ''); if (event.target.value === 'function' && options.functions[0]) set('ai_function', options.functions[0].name) }}>
          <option value="agent">A Flow Agent</option><option value="function">An AI Function</option>
        </select>
      </Field>
      {useAgent ? (
        <Field label="Agent"><select className="studio-field" value={form.agent} onChange={(event) => set('agent', event.target.value)}><option value="">Choose an agent</option>{options.agents.map((agent) => <option key={agent.name} value={agent.name}>{agent.title || agent.name}</option>)}</select></Field>
      ) : (
        <>
          <Field label="AI Function"><select className="studio-field" value={form.ai_function} onChange={(event) => set('ai_function', event.target.value)}>{options.functions.map((fn) => <option key={fn.name} value={fn.name}>{fn.title || fn.name}</option>)}</select></Field>
          <Field label="Function input name"><input className="studio-field" value={form.function_input} onChange={(event) => set('function_input', event.target.value)} /></Field>
        </>
      )}
      <Field label="Prompt" hint="Use {{ doc.fieldname }} to put a field of the record in the prompt.">
        <textarea className="studio-field" rows={7} value={form.prompt_template} onChange={(event) => set('prompt_template', event.target.value)} />
      </Field>
      <Field label="Insert a field">
        <select className="studio-field" value="" onChange={(event) => event.target.value && set('prompt_template', `${form.prompt_template}{{ doc.${event.target.value} }}`)}>
          <option value="">Choose a field to add</option>
          {fields.filter((field) => !['Section Break', 'Column Break', 'Tab Break'].includes(field.fieldtype)).map((field) => <option key={field.fieldname} value={field.fieldname}>{field.label || field.fieldname}</option>)}
        </select>
      </Field>
      <Field label="Preview on a record">
        <select className="studio-field" value={record} onChange={(event) => setRecord(event.target.value)}><option value="">Choose a record</option>{samples.map((sample) => <option key={sample.name} value={sample.name}>{sample.name}</option>)}</select>
      </Field>
      {preview && <pre aria-label="Rendered prompt" className={`surface-flat rounded-lg p-3 text-xs whitespace-pre-wrap ${preview.error ? 'text-red-700' : ''}`}>{preview.text}</pre>}
    </>
  )
}

function ThenStep({ form, set, fields }: StepProps & { fields: FieldCatalogItem[] }) {
  const mapping = Object.entries(form.field_mapping)
  const writable = fields.filter((field) => !field.read_only)
  const setStep = (index: number, patch: Partial<Then>) => set('then_json', form.then_json.map((step, i) => (i === index ? { ...step, ...patch } : step)))
  return (
    <>
      <section>
        <h3 className="text-heading mb-1 text-sm font-bold">Write the answer to fields</h3>
        <p className="text-muted mb-2 text-xs">Each row takes one key of the agent's answer and writes it to a field of the record.</p>
        {mapping.map(([field, path], index) => (
          <div key={index} className="mb-2 flex gap-2">
            <select aria-label="Record field" className="studio-field" value={field} onChange={(event) => { const next = { ...form.field_mapping }; delete next[field]; next[event.target.value] = path; set('field_mapping', next) }}>
              <option value={field}>{field || 'Choose a field'}</option>{writable.filter((f) => f.fieldname !== field).map((f) => <option key={f.fieldname} value={f.fieldname}>{f.label || f.fieldname}</option>)}
            </select>
            <input aria-label="Answer key" className="studio-field" placeholder="Answer key" value={path} onChange={(event) => set('field_mapping', { ...form.field_mapping, [field]: event.target.value })} />
            <button type="button" className={secondaryButton} onClick={() => { const next = { ...form.field_mapping }; delete next[field]; set('field_mapping', next) }}>Remove</button>
          </div>
        ))}
        <button type="button" className={secondaryButton} onClick={() => set('field_mapping', { ...form.field_mapping, [writable[0]?.fieldname ?? `field_${mapping.length + 1}`]: '' })}>Add a field</button>
      </section>
      <section>
        <h3 className="text-heading mb-1 text-sm font-bold">Then</h3>
        {form.then_json.map((step, index) => (
          <div key={index} className="surface-flat mb-2 grid gap-2 rounded-xl p-3">
            <div className="flex justify-between"><b className="text-sm">{THEN_KINDS[step.type]?.label ?? step.type}</b><button type="button" className="text-xs underline" onClick={() => set('then_json', form.then_json.filter((_, i) => i !== index))}>Remove</button></div>
            {(THEN_KINDS[step.type]?.keys ?? []).map((key) => (
              <input key={key} className="studio-field" aria-label={key} placeholder={key} value={String(step[key] ?? '')} onChange={(event) => setStep(index, { [key]: event.target.value })} />
            ))}
          </div>
        ))}
        <select aria-label="Add a step" className="studio-field max-w-xs" value="" onChange={(event) => event.target.value && set('then_json', [...form.then_json, { type: event.target.value }])}>
          <option value="">Add a step</option>{Object.entries(THEN_KINDS).map(([value, kind]) => <option key={value} value={value}>{kind.label}</option>)}
        </select>
        <p className="text-light mt-1 text-xs">Create record steps are set up in the workflow canvas.</p>
      </section>
    </>
  )
}

function Guards({ form, set }: StepProps) {
  const number = (key: 'debounce_seconds' | 'max_runs_per_hour' | 'max_concurrent_runs' | 'chain_max_cost', label: string, hint: string) => (
    <Field label={label} hint={hint}><input type="number" min={0} className="studio-field" value={form[key]} onChange={(event) => set(key, Number(event.target.value))} /></Field>
  )
  return (
    <>
      {number('debounce_seconds', 'Debounce (seconds)', 'Ignore a second start on the same record within this time. 0 for none.')}
      {number('max_runs_per_hour', 'Runs per hour', 'Across all records. 0 for no limit.')}
      {number('max_concurrent_runs', 'Runs at the same time', '0 for no limit.')}
      {number('chain_max_cost', 'Chain cost limit (USD)', 'A chain stops when it has cost this much. 0 for none.')}
      <p className="text-muted text-sm">The service user is chosen in step 1. Set a monthly budget for the agent on its Budget tab.</p>
    </>
  )
}

type TestProps = { form: Form; payload: () => unknown; save: (stay?: boolean) => Promise<string | null>; id?: string; reload: (patch: Partial<Form>) => void; opened: (name: string) => void }

function TestStep({ form, payload, save, id, reload, opened }: TestProps) {
  const [record, setRecord] = useState('')
  const [samples, setSamples] = useState<{ name: string }[]>([])
  const [result, setResult] = useState<TestResult | null>(null)
  const [message, setMessage] = useState('')
  const [tested, setTested] = useState(false)
  const key = useMemo(() => JSON.stringify(payload()), [payload])
  useEffect(() => setTested(false), [key])
  useEffect(() => {
    if (form.primary_doctype) hub<{ name: string }[]>('sample_records', { doctype: form.primary_doctype }).then(setSamples, () => setSamples([]))
  }, [form.primary_doctype])

  async function test() {
    setMessage('')
    setResult(null)
    try {
      const out = await hub<TestResult>('test_automation', { values: JSON.stringify(payload()), record_name: record }, true)
      setResult(out)
      setTested(out.valid)
    } catch (failure) {
      setMessage(failure instanceof Error ? failure.message : 'The test failed')
    }
  }

  async function enable(on: boolean) {
    setMessage('')
    const name = await save(true)  // the definition on screen is the one that gets enabled
    if (!name) return
    try {
      const out = await hub<Form>('set_automation_enabled', { name, enabled: on ? 1 : 0 }, true)
      if (!id) return opened(name)
      reload({ enabled: out.enabled, status: out.status, last_error: out.last_error })
      setMessage(on ? 'Enabled.' : 'Switched off.')
    } catch (failure) {
      setMessage(failure instanceof Error ? failure.message : 'Could not change the automation')
    }
  }

  return (
    <>
      <p className="text-muted text-sm">A test is a dry run on one record. It shows the prompt and the steps the workflow would take. It calls no model and writes nothing.</p>
      <Field label="Record to test on"><select className="studio-field" value={record} onChange={(event) => setRecord(event.target.value)}><option value="">Choose a record</option>{samples.map((sample) => <option key={sample.name} value={sample.name}>{sample.name}</option>)}</select></Field>
      <div><button type="button" className={secondaryButton} disabled={!record} onClick={test}>Test on a record</button></div>
      {result && (
        <div className="surface-flat rounded-xl p-4 text-sm" role="status">
          {result.valid ? (
            <>
              <p className="text-emerald-700">The test passed. {result.note}</p>
              <p className="mt-2 font-bold">Prompt</p><pre className="text-xs whitespace-pre-wrap">{result.prompt}</pre>
              <p className="mt-2 font-bold">Steps</p><pre className="text-xs whitespace-pre-wrap">{JSON.stringify(result.path, null, 2)}</pre>
            </>
          ) : <><p className="text-red-700">The workflow is not valid:</p><ul>{result.issues.map((issue, index) => <li key={index}>{issue.message || issue.code}</li>)}</ul></>}
        </div>
      )}
      <div className="flex items-center gap-3">
        <Pill tone={form.enabled ? 'good' : 'plain'}>{form.enabled ? 'On' : 'Off'}</Pill>
        {form.enabled ? <button type="button" className={secondaryButton} onClick={() => enable(false)}>Switch off</button> : <button type="button" className={primaryButton} disabled={!tested} title={tested ? undefined : 'Test on a record first'} onClick={() => enable(true)}>Enable</button>}
        {!tested && !form.enabled && <span className="text-light text-xs">Enable unlocks after a passing test.</span>}
      </div>
      {form.last_error && <p role="alert" className="text-sm text-red-700">{form.last_error}</p>}
      {message && <p role="status" className="text-sm">{message}</p>}
      {id && <p className="text-muted text-sm">After it runs, find its runs and cost on <StudioLink to="/runs">Runs</StudioLink>.</p>}
    </>
  )
}
