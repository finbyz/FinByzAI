import { useState } from 'react'
import { hub } from '../lib/api'
import { Empty, Field, Page, Pill, State, StudioLink, plainName, primaryButton, secondaryButton, useLoad } from './common'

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

type UsedBy = { kind: string; name: string; title: string; enabled: number }
type Base = { name: string; title: string; enabled: number; description: string | null; sources: number; chunks: number; failed: number; pending: number; used_by: UsedBy[] }
type Source = { name: string; title: string; source_type: string; status: string; chunk_count: number; url: string | null; error_log: string | null }
type KnowledgeDetail = {
  name: string; title: string; description: string | null; sources: Source[]; used_by: UsedBy[]; can_delete: boolean
  sitemaps: { name: string; sitemap_url: string; status: string; page_count: number }[]
  last_test: { passed: number; total: number; creation: string } | null
}
const SOURCES_SHOWN = 25
const count = (value: number, one: string, many = `${one}s`) => `${value.toLocaleString('en-US')} ${value === 1 ? one : many}`
// a sitemap page is titled with its own address: show the path, the site is named above the list
const sourceTitle = (source: Source) => (source.title === source.url ? source.title.replace(/^https?:\/\/[^/]+/, '') || '/' : source.title)
const sourceTone = (status: string) => (status === 'Failed' ? 'bad' as const : status === 'Completed' || status === 'Ready' ? 'good' as const : 'warn' as const)

export function KnowledgePage() {
  const [picked, setPicked] = useState('')
  const loaded = useLoad(() => hub<Base[]>('list_knowledge_bases'), 'bases')
  const open = loaded.data?.some((base) => base.name === picked) ? picked : loaded.data?.[0]?.name ?? ''
  return (
    <Page title="Knowledge" subtitle="What your agents know. Each knowledge base shows who reads it and what is inside.">
      <State loaded={loaded}>
        {loaded.data && (loaded.data.length ? (
          <div className="grid gap-6 lg:grid-cols-[320px_1fr]">
            <ul className="grid gap-2 self-start">
              {loaded.data.map((base) => (
                <li key={base.name}>
                  <button type="button" onClick={() => setPicked(base.name)} className={`surface-flat w-full rounded-xl p-4 text-left ${open === base.name ? 'ring-2 ring-[var(--primary)]' : ''}`} aria-pressed={open === base.name}>
                    <span className="text-heading block text-sm font-bold">{base.title || base.name}</span>
                    {base.description && <span className="text-muted mt-1 block text-xs">{base.description}</span>}
                    <span className="mt-2 flex flex-wrap gap-1">
                      <Pill tone={base.sources ? 'good' : 'warn'}>{base.sources ? count(base.sources, 'source') : 'Empty'}</Pill>
                      <Pill>{base.used_by.length ? `Used by ${base.used_by.length}` : 'Not used'}</Pill>
                      {base.failed > 0 && <Pill tone="bad">{base.failed} failed</Pill>}
                      {base.pending > 0 && <Pill tone="warn">{base.pending} loading</Pill>}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
            <KnowledgeDetailView key={open} name={open} onChanged={loaded.reload} />
          </div>
        ) : <Empty>No knowledge bases yet. Create one in Flow, then add sources here.</Empty>)}
      </State>
    </Page>
  )
}

function KnowledgeDetailView({ name, onChanged }: { name: string; onChanged: () => void }) {
  const loaded = useLoad(() => hub<KnowledgeDetail>('get_knowledge_base', { name }), name)
  const [title, setTitle] = useState('')
  const [text, setText] = useState('')
  const [url, setUrl] = useState('')
  const [adding, setAdding] = useState(false)
  const [search, setSearch] = useState('')
  const [shown, setShown] = useState(SOURCES_SHOWN)
  const [confirming, setConfirming] = useState(false)
  const [message, setMessage] = useState('')
  const [chunks, setChunks] = useState<{ source: string; rows: { name: string; chunk_index: number; content: string }[] } | null>(null)
  const failed = (failure: unknown, fallback: string) => setMessage(failure instanceof Error ? failure.message : fallback)

  async function add(type: 'Text' | 'URL') {
    setMessage('')
    try {
      await hub('add_knowledge_source', { knowledge_base: name, source_type: type, title, values: JSON.stringify(type === 'Text' ? { content: text } : { url }) }, true)
      setTitle(''); setText(''); setUrl(''); setAdding(false)
      loaded.reload()
      onChanged()
    } catch (failure) {
      failed(failure, 'Could not add source')
    }
  }

  async function showChunks(source: string) {
    if (chunks?.source === source) return setChunks(null)
    setMessage('')
    try {
      setChunks({ source, rows: await hub<{ name: string; chunk_index: number; content: string }[]>('list_chunks', { source, limit: 20 }) })
    } catch (failure) {
      failed(failure, 'Could not read this source')
    }
  }

  async function runQuestions() {
    setMessage('')
    try {
      await hub<string>('run_knowledge_tests', { knowledge_base: name }, true)
      setMessage('Question test started. The score shows here when it is done, usually in a few minutes.')
    } catch (failure) {
      failed(failure, 'Could not start the test')
    }
  }

  async function remove() {
    setMessage('')
    try {
      await hub('delete_knowledge_base', { name }, true)
      onChanged()
    } catch (failure) {
      setConfirming(false)
      failed(failure, 'Could not remove it')
    }
  }

  const data = loaded.data
  const term = search.trim().toLowerCase()
  const matches = data ? data.sources.filter((source) => !term || `${source.title} ${source.url ?? ''}`.toLowerCase().includes(term)) : []
  return (
    <State loaded={loaded}>
      {data && (
        <section className="min-w-0">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 className="text-heading text-lg font-bold">{data.title}</h2>
              {data.description && <p className="text-muted text-sm">{data.description}</p>}
              <p className="text-light mt-1 text-xs">
                {count(data.sources.length, 'source')} · {count(data.sources.reduce((sum, source) => sum + (source.chunk_count || 0), 0), 'passage')}
                {data.last_test ? ` · Last question test: ${data.last_test.passed} of ${data.last_test.total} passed` : ''}
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              {data.sources.length > 0 && <button type="button" className={secondaryButton} onClick={runQuestions}>Run question test</button>}
              <button type="button" className={primaryButton} onClick={() => setAdding(!adding)} aria-expanded={adding}>{adding ? 'Close' : 'Add a source'}</button>
            </div>
          </div>
          {message && <p role="status" className="mt-3 text-sm">{message}</p>}

          <h3 className="text-heading mb-2 mt-6 text-sm font-bold">Used by</h3>
          {data.used_by.length ? (
            <ul className="grid gap-2 sm:grid-cols-2">
              {data.used_by.map((user) => (
                <li key={`${user.kind}-${user.name}`} className="surface-flat flex items-center justify-between gap-2 rounded-xl px-4 py-3 text-sm">
                  <span className="min-w-0">
                    {user.kind === 'Agent' ? <StudioLink to={`/agents/${encodeURIComponent(user.name)}`} className="text-heading font-bold underline">{plainName(user.title)}</StudioLink> : <b className="text-heading">{plainName(user.title)}</b>}
                    <span className="text-muted block break-all text-xs">{user.kind}{user.name !== plainName(user.title) ? ` · ${user.name}` : ''}</span>
                  </span>
                  <Pill tone={user.enabled ? 'good' : 'plain'}>{user.enabled ? 'On' : 'Off'}</Pill>
                </li>
              ))}
            </ul>
          ) : <p className="text-muted text-sm">Nothing reads this knowledge base. Pick it in an agent, under Knowledge and grounding.</p>}

          {adding && (
            <div className="surface-flat mt-6 grid max-w-xl gap-3 rounded-xl p-4">
              <h3 className="text-heading text-sm font-bold">Add a source</h3>
              <Field label="Title"><input className="studio-field" value={title} onChange={(event) => setTitle(event.target.value)} /></Field>
              <Field label="Text"><textarea className="studio-field" rows={4} value={text} onChange={(event) => setText(event.target.value)} /></Field>
              <div><button type="button" className={primaryButton} disabled={!title || !text} onClick={() => add('Text')}>Add text</button></div>
              <Field label="Or a web address"><input className="studio-field" value={url} onChange={(event) => setUrl(event.target.value)} placeholder="https://" /></Field>
              <div><button type="button" className={primaryButton} disabled={!title || !url} onClick={() => add('URL')}>Add address</button></div>
              <p className="text-light text-xs">Files, sitemaps and bulk imports are added in Desk.</p>
            </div>
          )}

          <div className="mb-2 mt-6 flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-heading text-sm font-bold">What is inside</h3>
            {data.sources.length > SOURCES_SHOWN && <input className="studio-field max-w-xs" aria-label="Search sources" placeholder="Search sources" value={search} onChange={(event) => { setSearch(event.target.value); setShown(SOURCES_SHOWN) }} />}
          </div>
          {data.sitemaps.map((sitemap) => <p key={sitemap.name} className="text-muted mb-2 text-xs">Filled from {sitemap.sitemap_url} ({count(sitemap.page_count || 0, 'page')})</p>)}
          {matches.length ? (
            <ul className="surface-flat divide-y divide-[var(--border-color)] rounded-xl">
              {matches.slice(0, shown).map((source) => (
                <li key={source.name} className="px-4 py-2 text-sm">
                  <div className="flex items-center justify-between gap-3">
                    <span className="min-w-0"><span className="block truncate" title={source.title}>{sourceTitle(source)}</span><span className="text-light block truncate text-xs">{source.url && source.url !== source.title ? `${source.url} · ` : ''}{count(source.chunk_count || 0, 'passage')}</span></span>
                    <span className="flex shrink-0 items-center gap-2"><Pill tone={sourceTone(source.status)}>{source.status === 'Completed' ? 'Ready' : source.status}</Pill><button type="button" className="text-xs underline" aria-expanded={chunks?.source === source.name} onClick={() => showChunks(source.name)}>{chunks?.source === source.name ? 'Hide' : 'Read'}</button></span>
                  </div>
                  {source.error_log && <p className="mt-1 text-xs text-red-700">{source.error_log.slice(0, 200)}</p>}
                  {chunks?.source === source.name && (
                    <ol className="my-2 grid gap-2">{chunks.rows.map((row) => <li key={row.name} className="rounded-lg bg-[var(--subtle-fg)] p-3 text-xs">{row.content.slice(0, 400)}</li>)}{!chunks.rows.length && <li className="text-muted text-xs">No passages yet.</li>}</ol>
                  )}
                </li>
              ))}
            </ul>
          ) : <Empty>{data.sources.length ? 'No source matches.' : 'Nothing here yet. Add a source, or remove this knowledge base if you do not need it.'}</Empty>}
          {matches.length > shown && <button type="button" className={`${secondaryButton} mt-3`} onClick={() => setShown(shown + 50)}>Show more ({(matches.length - shown).toLocaleString('en-US')} left)</button>}

          {data.can_delete && (
            <div className="mt-6 flex flex-wrap items-center gap-2 text-sm">
              {confirming ? (
                <><span>Remove {data.title}? This cannot be undone.</span><button type="button" className={primaryButton} onClick={remove}>Remove it</button><button type="button" className={secondaryButton} onClick={() => setConfirming(false)}>Keep it</button></>
              ) : <button type="button" className={secondaryButton} onClick={() => setConfirming(true)}>Remove this empty knowledge base</button>}
            </div>
          )}
        </section>
      )}
    </State>
  )
}
