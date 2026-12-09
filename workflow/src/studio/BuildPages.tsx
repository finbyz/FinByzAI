import { useState } from 'react'
import { hub } from '../lib/api'
import { Empty, Field, Page, Pill, State, primaryButton, secondaryButton, useLoad } from './common'

type Tool = { name: string; title: string; type: string; enabled: number; requires_confirmation: number; description: string; agents: string[]; is_system_generated: number }
type ToolList = { groups: { group: string; tools: Tool[] }[]; mcp: { name: string; parent: string; tool_name: string; enabled: number; requires_approval: number; description: string; agents: string[] }[] }

export function ToolsPage() {
  const loaded = useLoad(() => hub<ToolList>('list_tools'), 'tools')
  const [error, setError] = useState('')
  async function toggle(tool: Tool) {
    setError('')
    try {
      await hub('set_tool_approval', { tool: tool.name, requires_confirmation: tool.requires_confirmation ? 0 : 1 }, true)
      loaded.reload()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not change the tool')
    }
  }
  return (
    <Page title="Tools" subtitle="What agents can do. A tool that asks for approval pauses the run until a person agrees.">
      {error && <p role="alert" className="mb-3 text-sm text-red-700">{error}</p>}
      <State loaded={loaded}>
        {loaded.data && (
          <>
            {loaded.data.groups.map((group) => (
              <section key={group.group} className="mb-6">
                <h2 className="text-heading mb-2 text-sm font-bold">{group.group}</h2>
                <ul className="surface-flat divide-y divide-[var(--border-color)] rounded-xl">
                  {group.tools.map((tool) => (
                    <li key={tool.name} className="flex flex-wrap items-center justify-between gap-2 px-4 py-2 text-sm">
                      <span><b>{tool.title || tool.name}</b> <span className="text-light text-xs">{tool.name}</span>{tool.agents.length > 0 && <span className="text-muted block text-xs">Used by {tool.agents.join(', ')}</span>}</span>
                      <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={!!tool.requires_confirmation} onChange={() => toggle(tool)} />Ask for approval</label>
                    </li>
                  ))}
                </ul>
              </section>
            ))}
            {loaded.data.mcp.length > 0 && (
              <section>
                <h2 className="text-heading mb-2 text-sm font-bold">MCP tools</h2>
                <ul className="surface-flat divide-y divide-[var(--border-color)] rounded-xl">
                  {loaded.data.mcp.map((tool) => <li key={tool.name} className="flex justify-between px-4 py-2 text-sm"><span>{tool.parent} / {tool.tool_name}</span><Pill tone={tool.requires_approval ? 'warn' : 'plain'}>{tool.requires_approval ? 'Approval' : 'Direct'}</Pill></li>)}
                </ul>
              </section>
            )}
            {!loaded.data.groups.length && !loaded.data.mcp.length && <Empty>No tools yet.</Empty>}
          </>
        )}
      </State>
    </Page>
  )
}

type SkillRow = { name: string; title: string; enabled: number; is_global: number; user_invocable: number; is_system_generated: number; app: string | null; description: string }
type SkillDoc = { name?: string; title: string; enabled: number; is_global: number; user_invocable: number; description: string; instructions: string; locked: boolean; can_write: boolean }

export function SkillsPage() {
  const loaded = useLoad(() => hub<SkillRow[]>('list_skills'), 'skills')
  const [editing, setEditing] = useState<string | null>(null)
  return (
    <Page title="Skills" subtitle="Reusable instructions an agent loads when the description matches." actions={<button type="button" className={primaryButton} onClick={() => setEditing('')}>New skill</button>}>
      <State loaded={loaded}>
        {loaded.data && (
          <div className="grid gap-6 lg:grid-cols-[320px_1fr]">
            <ul className="grid gap-2 self-start">
              {loaded.data.map((skill) => (
                <li key={skill.name}><button type="button" className="surface-flat w-full rounded-xl p-3 text-left" onClick={() => setEditing(skill.name)}>
                  <span className="text-heading block text-sm font-bold">{skill.title || skill.name}</span>
                  <span className="text-muted text-xs">{skill.is_system_generated ? `Declared by ${skill.app}` : skill.enabled ? 'On' : 'Off'}</span>
                </button></li>
              ))}
              {!loaded.data.length && <Empty>No skills yet.</Empty>}
            </ul>
            {editing !== null ? <SkillEditor key={editing || 'new'} name={editing} onSaved={(name) => { setEditing(name); loaded.reload() }} /> : <Empty>Choose a skill or create one.</Empty>}
          </div>
        )}
      </State>
    </Page>
  )
}

const BLANK_SKILL: SkillDoc = { title: '', enabled: 1, is_global: 0, user_invocable: 0, description: '', instructions: '', locked: false, can_write: true }

function SkillEditor({ name, onSaved }: { name: string; onSaved: (name: string) => void }) {
  const loaded = useLoad(() => (name ? hub<SkillDoc>('get_skill', { name }) : Promise.resolve(BLANK_SKILL)), name)
  const [form, setForm] = useState<SkillDoc | null>(null)
  const [message, setMessage] = useState('')
  const doc = form ?? loaded.data
  const set = <K extends keyof SkillDoc>(key: K, value: SkillDoc[K]) => doc && setForm({ ...doc, [key]: value })
  async function save() {
    if (!doc) return
    setMessage('')
    try {
      const saved = await hub<{ name: string }>('save_skill', { values: JSON.stringify({ title: doc.title, enabled: doc.enabled, is_global: doc.is_global, user_invocable: doc.user_invocable, description: doc.description, instructions: doc.instructions }), name: name || undefined }, true)
      setMessage('Saved.')
      onSaved(saved.name)
    } catch (failure) {
      setMessage(failure instanceof Error ? failure.message : 'Save failed')
    }
  }
  return (
    <State loaded={loaded}>
      {doc && (
        <div className="grid max-w-2xl gap-4">
          {doc.locked && <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">This skill is declared in code. It is read only.</p>}
          <Field label="Title"><input className="studio-field" disabled={doc.locked} value={doc.title} onChange={(event) => set('title', event.target.value)} /></Field>
          <Field label="Description" hint="Required. Agents decide from this line whether to load the skill."><input className="studio-field" disabled={doc.locked} value={doc.description} onChange={(event) => set('description', event.target.value)} /></Field>
          <Field label="Instructions"><textarea className="studio-field" rows={12} disabled={doc.locked} value={doc.instructions} onChange={(event) => set('instructions', event.target.value)} /></Field>
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" disabled={doc.locked} checked={!!doc.enabled} onChange={(event) => set('enabled', event.target.checked ? 1 : 0)} />Enabled</label>
          <div className="flex items-center gap-3"><button type="button" className={primaryButton} disabled={doc.locked || !doc.can_write} onClick={save}>Save</button>{message && <span role="status" className="text-sm">{message}</span>}</div>
        </div>
      )}
    </State>
  )
}

type PromptRow = { name: string; prompt_name: string; engine: string | null; category: string | null; published_version: string | null; versions: number; description: string }
type Version = { name: string; version: number; status: string; published_on: string | null; variables: string | null; system_text: string; user_template: string }

export function PromptsPage() {
  const loaded = useLoad(() => hub<PromptRow[]>('list_prompts'), 'prompts')
  const [open, setOpen] = useState('')
  return (
    <Page title="Prompts" subtitle="Versioned prompts. Nothing runs from a draft until it is published.">
      <State loaded={loaded}>
        {loaded.data && (
          <div className="grid gap-6 lg:grid-cols-[320px_1fr]">
            <ul className="grid gap-2 self-start">
              {loaded.data.map((prompt) => (
                <li key={prompt.name}><button type="button" className="surface-flat w-full rounded-xl p-3 text-left" onClick={() => setOpen(prompt.name)}>
                  <span className="text-heading block text-sm font-bold">{prompt.prompt_name}</span>
                  <span className="text-muted text-xs">{prompt.engine || 'Hub'} · {prompt.versions} {prompt.versions === 1 ? 'version' : 'versions'}</span>
                </button></li>
              ))}
              {!loaded.data.length && <Empty>No prompts yet.</Empty>}
            </ul>
            {open ? <PromptDetail key={open} name={open} /> : <Empty>Choose a prompt.</Empty>}
          </div>
        )}
      </State>
    </Page>
  )
}

function PromptDetail({ name }: { name: string }) {
  const loaded = useLoad(() => hub<{ versions: Version[] }>('get_prompt', { name }), name)
  const [system, setSystem] = useState<string | null>(null)
  const [template, setTemplate] = useState<string | null>(null)
  const [compare, setCompare] = useState('')
  const [message, setMessage] = useState('')
  const versions = loaded.data?.versions ?? []
  const latest = versions[0]
  const base = compare ? versions.find((version) => version.name === compare) : undefined

  async function saveDraft() {
    setMessage('')
    try {
      await hub('save_prompt_draft', { prompt: name, system_text: system ?? latest?.system_text ?? '', user_template: template ?? latest?.user_template ?? '' }, true)
      setSystem(null); setTemplate(null)
      loaded.reload()
    } catch (failure) {
      setMessage(failure instanceof Error ? failure.message : 'Save failed')
    }
  }
  async function publish(version: string) {
    setMessage('')
    try {
      await hub('publish_prompt_version', { version }, true)
      loaded.reload()
    } catch (failure) {
      setMessage(failure instanceof Error ? failure.message : 'Publish failed')
    }
  }
  return (
    <State loaded={loaded}>
      <section className="grid gap-4">
        <h2 className="text-heading font-bold">{name}</h2>
        <Field label="System text"><textarea className="studio-field" rows={8} value={system ?? latest?.system_text ?? ''} onChange={(event) => setSystem(event.target.value)} /></Field>
        <Field label="User template"><textarea className="studio-field" rows={4} value={template ?? latest?.user_template ?? ''} onChange={(event) => setTemplate(event.target.value)} /></Field>
        <div className="flex items-center gap-3"><button type="button" className={primaryButton} onClick={saveDraft}>Save as new draft</button>{message && <span role="alert" className="text-sm text-red-700">{message}</span>}</div>
        <h3 className="text-heading text-sm font-bold">Versions</h3>
        <ul className="surface-flat divide-y divide-[var(--border-color)] rounded-xl">
          {versions.map((version) => (
            <li key={version.name} className="flex items-center justify-between px-4 py-2 text-sm">
              <span>v{version.version} <Pill tone={version.status === 'Published' ? 'good' : 'plain'}>{version.status}</Pill></span>
              <span className="flex gap-2"><button type="button" className="text-xs underline" onClick={() => setCompare(version.name)}>Compare</button>{version.status === 'Draft' && <button type="button" className={secondaryButton} onClick={() => publish(version.name)}>Publish</button>}</span>
            </li>
          ))}
        </ul>
        {base && latest && base.name !== latest.name && (
          <div className="grid gap-3 sm:grid-cols-2"><pre className="surface-flat overflow-auto rounded-lg p-3 text-xs whitespace-pre-wrap">{`v${base.version}\n\n${base.system_text}\n\n${base.user_template}`}</pre><pre className="surface-flat overflow-auto rounded-lg p-3 text-xs whitespace-pre-wrap">{`v${latest.version}\n\n${latest.system_text}\n\n${latest.user_template}`}</pre></div>
        )}
      </section>
    </State>
  )
}


