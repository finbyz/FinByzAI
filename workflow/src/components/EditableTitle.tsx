import { Pencil } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { call, mutationEnvelope } from '../lib/api'

/** The workflow name in the editor header. Click it, type a new name and press Enter. */
export function EditableTitle({ workflowId, title }: { workflowId: string; title: string }) {
  const [shown, setShown] = useState(title)
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(title)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const input = useRef<HTMLInputElement>(null)

  useEffect(() => setShown(title), [title])
  useEffect(() => {
    if (editing) input.current?.select()
  }, [editing])

  function open() {
    setDraft(shown)
    setError('')
    setEditing(true)
  }

  async function save() {
    const next = draft.replace(/\s+/g, ' ').trim()
    if (!next || next === shown) {
      setEditing(false)
      setError(next ? '' : 'Enter a name')
      if (!next) setDraft(shown)
      return
    }
    setSaving(true)
    try {
      const result = await call<{ title: string }>('rename_workflow', mutationEnvelope(workflowId, { title: next }), true)
      setShown(result.title)
      setEditing(false)
      setError('')
      // The Desk page that frames the editor shows the name in its own title and breadcrumb.
      window.parent?.postMessage({ type: 'workflow-renamed', workflow: workflowId, title: result.title }, window.location.origin)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to rename this workflow')
    } finally {
      setSaving(false)
    }
  }

  if (editing) {
    return (
      <span className="flex min-w-0 flex-col">
        <input
          ref={input}
          aria-label="Workflow name"
          className="text-heading w-56 rounded-md border border-[var(--border-color)] bg-transparent px-1.5 py-0.5 text-[13px] font-bold"
          value={draft}
          maxLength={140}
          disabled={saving}
          onChange={(event) => setDraft(event.target.value)}
          onBlur={() => void save()}
          onKeyDown={(event) => {
            if (event.key === 'Enter') void save()
            if (event.key === 'Escape') {
              setEditing(false)
              setError('')
            }
          }}
        />
        {error && <span role="alert" className="text-[10px] text-red-600">{error}</span>}
      </span>
    )
  }
  return (
    <span className="flex min-w-0 flex-col">
      <button type="button" className="group flex min-w-0 items-center gap-1.5 text-left" title="Click to rename this workflow" onClick={open}>
        <h1 className="text-heading truncate text-[13px] font-bold">{shown}</h1>
        <Pencil size={11} className="text-light shrink-0 opacity-0 group-hover:opacity-100 group-focus-visible:opacity-100" aria-hidden />
      </button>
      {error && <span role="alert" className="text-[10px] text-red-600">{error}</span>}
    </span>
  )
}
