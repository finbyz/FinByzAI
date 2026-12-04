import { useState } from 'react'
import { hub } from '../lib/api'
import { Empty, Field, Page, Pill, State, primaryButton, secondaryButton, useLoad } from './common'

type Provider = { name: string; provider: string; enabled: number; base_url: string | null; has_key: boolean }
type Model = { name: string; title: string; enabled: number; embedding: number; provider: string; model_id: string; context_window: number | null; has_key: boolean }

export function ModelsPage() {
  const loaded = useLoad(() => hub<{ providers: Provider[]; models: Model[] }>('list_models'), 'models')
  const [results, setResults] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState('')
  const [keyFor, setKeyFor] = useState<{ doctype: 'provider' | 'model'; name: string } | null>(null)
  const [key, setKey] = useState('')
  const [error, setError] = useState('')

  async function test(name: string) {
    setBusy(name)
    try {
      const result = await hub<{ ok: boolean; reply?: string; error?: string; latency_ms?: number }>('test_model', { model: name }, true)
      setResults((current) => ({ ...current, [name]: result.ok ? `Works (${result.latency_ms} ms)` : `Failed: ${result.error}` }))
    } catch (failure) {
      setResults((current) => ({ ...current, [name]: failure instanceof Error ? failure.message : 'Test failed' }))
    } finally {
      setBusy('')
    }
  }

  async function saveKey() {
    if (!keyFor || !key) return
    setError('')
    try {
      await hub(keyFor.doctype === 'provider' ? 'save_provider' : 'save_model', { values: JSON.stringify({ api_key: key }), name: keyFor.name }, true)
      setKey('')
      setKeyFor(null)
      loaded.reload()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Save failed')
    }
  }

  return (
    <Page title="Models" subtitle="Providers and models Flow can use. Keys are write only, Studio never shows them.">
      <State loaded={loaded}>
        {loaded.data && (
          <>
            <h2 className="text-heading mb-2 text-sm font-bold">Providers</h2>
            <ul className="surface-flat mb-8 divide-y divide-[var(--border-color)] rounded-xl">
              {loaded.data.providers.map((provider) => (
                <li key={provider.name} className="flex flex-wrap items-center justify-between gap-2 px-4 py-2 text-sm">
                  <span>{provider.name} <span className="text-light text-xs">{provider.provider}</span></span>
                  <span className="flex items-center gap-2">
                    <Pill tone={provider.has_key ? 'good' : 'warn'}>{provider.has_key ? 'Key set' : 'No key'}</Pill>
                    <button type="button" className={secondaryButton} onClick={() => setKeyFor({ doctype: 'provider', name: provider.name })}>Set key</button>
                  </span>
                </li>
              ))}
              {!loaded.data.providers.length && <li className="p-4"><Empty>No providers.</Empty></li>}
            </ul>
            <h2 className="text-heading mb-2 text-sm font-bold">Models</h2>
            <ul className="surface-flat divide-y divide-[var(--border-color)] rounded-xl">
              {loaded.data.models.map((model) => (
                <li key={model.name} className="flex flex-wrap items-center justify-between gap-2 px-4 py-2 text-sm">
                  <span>{model.title || model.name} <span className="text-light text-xs">{model.provider} · {model.model_id}{model.embedding ? ' · embedding' : ''}</span></span>
                  <span className="flex items-center gap-2">
                    {results[model.name] && <span role="status" className="text-xs">{results[model.name]}</span>}
                    {!model.embedding && <button type="button" className={secondaryButton} disabled={busy === model.name} onClick={() => test(model.name)}>{busy === model.name ? 'Testing' : 'Test'}</button>}
                    <button type="button" className={secondaryButton} onClick={() => setKeyFor({ doctype: 'model', name: model.name })}>Set key</button>
                  </span>
                </li>
              ))}
              {!loaded.data.models.length && <li className="p-4"><Empty>No models.</Empty></li>}
            </ul>
          </>
        )}
      </State>
      {keyFor && (
        <div className="fixed inset-0 z-[100] grid place-items-center bg-black/40" role="dialog" aria-modal="true" aria-label="Set API key">
          <div className="surface-flat w-[min(420px,92vw)] rounded-xl bg-[var(--fg-color)] p-5">
            <Field label={`API key for ${keyFor.name}`} hint="Write only. Leave this page after saving, the key is not shown again.">
              <input type="password" autoComplete="off" className="studio-field" value={key} onChange={(event) => setKey(event.target.value)} />
            </Field>
            {error && <p role="alert" className="mt-2 text-sm text-red-700">{error}</p>}
            <div className="mt-4 flex gap-2"><button type="button" className={primaryButton} onClick={saveKey}>Save key</button><button type="button" className={secondaryButton} onClick={() => { setKey(''); setKeyFor(null) }}>Cancel</button></div>
          </div>
        </div>
      )}
    </Page>
  )
}

type Base = { name: string; title: string; enabled: number; description: string; sources: number; chunks: number; failed: number; pending: number }
type Source = { name: string; title: string; source_type: string; status: string; chunk_count: number; url: string | null; error_log: string | null }
type KnowledgeDetail = { name: string; sources: Source[]; sitemaps: { name: string; sitemap_url: string; status: string; page_count: number }[]; agents: string[] }

export function KnowledgePage() {
  const [open, setOpen] = useState('')
  const loaded = useLoad(() => hub<Base[]>('list_knowledge_bases'), 'bases')
  return (
    <Page title="Knowledge" subtitle="Knowledge bases agents can ground their answers on.">
      <State loaded={loaded}>
        {loaded.data && (loaded.data.length ? (
          <div className="grid gap-6 lg:grid-cols-[320px_1fr]">
            <ul className="grid gap-2 self-start">
              {loaded.data.map((base) => (
                <li key={base.name}>
                  <button type="button" onClick={() => setOpen(base.name)} className="surface-flat w-full rounded-xl p-3 text-left" aria-pressed={open === base.name}>
                    <span className="text-heading block text-sm font-bold">{base.title || base.name}</span>
                    <span className="text-muted text-xs">{base.sources} sources · {base.chunks} chunks{base.failed ? ` · ${base.failed} failed` : ''}{base.pending ? ` · ${base.pending} pending` : ''}</span>
                  </button>
                </li>
              ))}
            </ul>
            {open ? <KnowledgeDetailView key={open} name={open} /> : <Empty>Choose a knowledge base.</Empty>}
          </div>
        ) : <Empty>No knowledge bases yet. Create one in Flow, then add sources here.</Empty>)}
      </State>
    </Page>
  )
}

function KnowledgeDetailView({ name }: { name: string }) {
  const loaded = useLoad(() => hub<KnowledgeDetail>('get_knowledge_base', { name }), name)
  const [title, setTitle] = useState('')
  const [text, setText] = useState('')
  const [url, setUrl] = useState('')
  const [message, setMessage] = useState('')
  const [chunks, setChunks] = useState<{ source: string; rows: { name: string; chunk_index: number; content: string }[] } | null>(null)

  async function add(type: 'Text' | 'URL') {
    setMessage('')
    try {
      await hub('add_knowledge_source', { knowledge_base: name, source_type: type, title, values: JSON.stringify(type === 'Text' ? { content: text } : { url }) }, true)
      setTitle(''); setText(''); setUrl('')
      loaded.reload()
    } catch (failure) {
      setMessage(failure instanceof Error ? failure.message : 'Could not add source')
    }
  }

  async function showChunks(source: string) {
    const rows = await hub<{ name: string; chunk_index: number; content: string }[]>('list_chunks', { source, limit: 20 })
    setChunks({ source, rows })
  }

  async function runQuestions() {
    try {
      const run = await hub<string>('run_knowledge_tests', { knowledge_base: name }, true)
      setMessage(`Question test started: ${run}`)
    } catch (failure) {
      setMessage(failure instanceof Error ? failure.message : 'Could not start the test')
    }
  }

  return (
    <State loaded={loaded}>
      {loaded.data && (
        <section>
          <div className="mb-3 flex items-center justify-between"><h2 className="text-heading font-bold">{name}</h2><button type="button" className={secondaryButton} onClick={runQuestions}>Run question tests</button></div>
          {loaded.data.agents.length > 0 && <p className="text-muted mb-3 text-xs">Used by {loaded.data.agents.join(', ')}</p>}
          <ul className="surface-flat mb-5 divide-y divide-[var(--border-color)] rounded-xl">
            {loaded.data.sources.map((source) => (
              <li key={source.name} className="px-4 py-2 text-sm">
                <div className="flex items-center justify-between gap-2"><span>{source.title}<span className="text-light text-xs"> · {source.source_type} · {source.chunk_count} chunks</span></span><span className="flex items-center gap-2"><Pill tone={source.status === 'Failed' ? 'bad' : source.status === 'Ready' ? 'good' : 'warn'}>{source.status}</Pill><button type="button" className="text-xs underline" onClick={() => showChunks(source.name)}>Chunks</button></span></div>
                {source.error_log && <p className="mt-1 text-xs text-red-700">{source.error_log.slice(0, 200)}</p>}
              </li>
            ))}
            {!loaded.data.sources.length && <li className="p-4"><Empty>No sources yet.</Empty></li>}
          </ul>
          <h3 className="text-heading mb-2 text-sm font-bold">Add a source</h3>
          <div className="grid max-w-xl gap-3">
            <Field label="Title"><input className="studio-field" value={title} onChange={(event) => setTitle(event.target.value)} /></Field>
            <Field label="Text"><textarea className="studio-field" rows={4} value={text} onChange={(event) => setText(event.target.value)} /></Field>
            <div><button type="button" className={primaryButton} disabled={!title || !text} onClick={() => add('Text')}>Add text</button></div>
            <Field label="Or a web address"><input className="studio-field" value={url} onChange={(event) => setUrl(event.target.value)} placeholder="https://" /></Field>
            <div><button type="button" className={primaryButton} disabled={!title || !url} onClick={() => add('URL')}>Add address</button></div>
            <p className="text-light text-xs">Files, sitemaps and bulk imports are added in Desk.</p>
          </div>
          {message && <p role="status" className="mt-3 text-sm">{message}</p>}
          {chunks && (
            <div className="mt-5"><h3 className="text-heading mb-2 text-sm font-bold">Chunks of {chunks.source}</h3>
              <ol className="grid gap-2">{chunks.rows.map((row) => <li key={row.name} className="surface-flat rounded-lg p-3 text-xs"><b>#{row.chunk_index}</b> {row.content.slice(0, 400)}</li>)}</ol></div>
          )}
        </section>
      )}
    </State>
  )
}
