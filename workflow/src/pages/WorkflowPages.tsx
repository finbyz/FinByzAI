/* oxlint-disable react/only-export-components -- route components and their shared presentation helpers are colocated */
import { formatServerDate } from '../lib/dates'
import { EditableTitle } from '../components/EditableTitle'
import {
  Activity,
  AlertTriangle,
  ArrowLeft,
  Ban,
  CalendarClock,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  CircleDot,
  Clock3,
  Copy,
  Ellipsis,
  FileCheck2,
  Folder,
  FolderOpen,
  FlaskConical,
  Gauge,
  GitCompareArrows,
  History,
  Layers3,
  LayoutDashboard,
  Link2,
  LoaderCircle,
  MessageSquare,
  Pause,
  Play,
  Plus,
  Redo2,
  Save,
  Search,
  Send,
  Settings2,
  ShieldCheck,
  Sparkles,
  Trash2,
  Undo2,
  WandSparkles,
  Workflow,
  X,
  Zap,
  Pencil,
  Users,
} from 'lucide-react'
import { type CSSProperties, type FormEvent, type ReactNode, useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Controller, useForm } from 'react-hook-form'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { Inspector } from '../components/Inspector'
import { HelpTooltip } from '../components/HelpTooltip'
import { PolicyConditionEditor } from '../components/InspectorHelpers'
import { AsyncCombobox, type ComboboxOption } from '../components/AsyncCombobox'
import { AiWorkflowAssistant } from '../components/AiWorkflowAssistant'
import { useConfirmDialog } from '../components/useConfirmDialog'
import { NodeCatalog } from '../components/NodeCatalog'
import { SimulationOutcome } from '../components/SimulationOutcome'
import { MultiValueInput } from '../components/MultiValueInput'
import { ThemeToggle } from '../components/ThemeToggle'
import { useDialogA11y } from '../components/useDialogA11y'
import { WorkflowCanvas } from '../components/WorkflowCanvas'
import { call, fetchFieldCatalog, mutationEnvelope, searchDoctypes, searchLink } from '../lib/api'
import { RunArchivesDialog, WorkflowAccessDialog } from '../components/AccessDialogs'
import { projectRunTrace } from '../lib/runTrace'
import { useWorkflowActions, useWorkflowDocument, useWorkflowEditor, useWorkflowHistory, WorkflowProvider } from '../state/WorkflowContext'
import type { CanvasMetricsResponse, ConditionExpression, FieldCatalogItem, ManualEnrollmentResult, RunSummary, RuntimeHealth, RuntimePreflight, WorkflowGraph, WorkflowLookup, WorkflowSummary } from '../types'

const secondary = 'btn-core btn-secondary'
const primary = 'btn-core btn-primary'
const magic = 'btn-core btn-magic'
const ghost = 'btn-core btn-ghost'
const field = 'frappe-control px-3 py-2 text-sm'
const INSPECTOR_MIN_WIDTH = 340
const INSPECTOR_DEFAULT_WIDTH = 420
const INSPECTOR_EXPANDED_WIDTH = 720
const INSPECTOR_MAX_WIDTH = 960
const INSPECTOR_WIDTH_STORAGE_KEY = 'finbyz-workflow-inspector-width'

function availableInspectorWidth() {
  if (typeof window === 'undefined') return INSPECTOR_MAX_WIDTH
  const catalogWidth = window.innerWidth >= 1280 ? 280 : 240
  const minimumCanvasWidth = 340
  return Math.min(INSPECTOR_MAX_WIDTH, Math.max(INSPECTOR_MIN_WIDTH, window.innerWidth - catalogWidth - minimumCanvasWidth))
}

function clampInspectorWidth(width: number, maximum = availableInspectorWidth()) {
  return Math.min(maximum, Math.max(INSPECTOR_MIN_WIDTH, Math.round(width)))
}

function storedInspectorWidth() {
  if (typeof window === 'undefined') return INSPECTOR_DEFAULT_WIDTH
  const stored = Number(window.localStorage.getItem(INSPECTOR_WIDTH_STORAGE_KEY))
  return clampInspectorWidth(Number.isFinite(stored) && stored > 0 ? stored : INSPECTOR_DEFAULT_WIDTH)
}

// WF-38: goal events are stored by their technical topic and shown by name.
// WF-38: "GOAL_EVENT:crm.call.inbound" -> "Goal reached: Contact called us" in run histories.
function readableReason(code: string) {
  const [kind, topic] = String(code || '').split(':', 2)
  if (kind === 'GOAL_EVENT' && topic) return `Goal reached: ${GOAL_EVENT_OPTIONS.find((option) => option.value === topic)?.label || topic}`
  return code
}
const GOAL_EVENT_OPTIONS = [{ value: 'crm.call.inbound', label: 'Contact called us' }, { value: 'communication.responded', label: 'Contact wrote or replied' }, { value: 'crm.form.submitted', label: 'Contact submitted a form' }, { value: 'commerce.order.created', label: 'Contact placed an order' }, { value: 'commerce.store.login', label: 'Contact signed in to the portal' }, { value: 'email.clicked', label: 'Contact clicked an email link' }]

const PUBLISHER_ONLY = 'You cannot change suppression rules. This needs the Automation Publisher role. Ask your administrator to grant you access.'

export function hasRole(...roles: string[]) {
  const current = new Set(window.frappe?.boot?.roles || [])
  return current.has('System Manager') || roles.some((role) => current.has(role))
}

export function ProductBrand({ subtitle = 'Automation Studio' }: { subtitle?: string }) {
  return (
    <Link to="/" className="flex items-center gap-2.5 rounded-lg focus:outline-none focus-visible:ring-2 focus-visible:ring-brand-500">
      <span className="brand-mark shrink-0"><Workflow size={18} strokeWidth={2.25} /></span>
      <span className="leading-tight hidden sm:block">
        <strong className="text-heading block text-[13px] font-bold tracking-[-0.01em]">Workflow Builder</strong>
        <span className="text-light block text-[9px] font-semibold uppercase tracking-[0.12em]">{subtitle}</span>
      </span>
    </Link>
  )
}

export function Header({ children }: { children: ReactNode }) {
  return <header className="app-topbar px-4 sm:px-5">{children}</header>
}

export function DeskLink() {
  return <a className="btn-core btn-ghost" href="/app" title="Return to Frappe Desk"><LayoutDashboard size={14} /><span className="hidden sm:inline">Desk</span></a>
}

export function Status({ value }: { value: string }) {
  const tone = ['ACTIVE', 'COMPLETED', 'SUCCESS'].includes(value)
    ? 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-900 dark:bg-emerald-500/10 dark:text-emerald-300'
    : ['FAILED', 'DISABLED', 'CANCELLED'].includes(value)
      ? 'border-red-200 bg-red-50 text-red-700 dark:border-red-900 dark:bg-red-500/10 dark:text-red-300'
      : ['WAITING', 'PAUSED'].includes(value)
        ? 'border-amber-200 bg-amber-50 text-amber-700 dark:border-amber-900 dark:bg-amber-500/10 dark:text-amber-300'
        : 'border-[var(--border-color)] bg-[var(--subtle-fg)] text-[var(--text-muted)]'
  return <span className={`status-pill ${tone}`}>{value}</span>
}

export type ReenrollmentPolicy = 'NEVER' | 'AFTER_COMPLETION' | 'ALWAYS'

const reenrollmentOptions: Array<{ value: ReenrollmentPolicy; title: string; description: string }> = [
  { value: 'NEVER', title: 'Only once', description: 'Each record can enter this workflow only once.' },
  { value: 'AFTER_COMPLETION', title: 'After completion', description: 'Allow a new run after the previous run has finished.' },
  { value: 'ALWAYS', title: 'Every matching event', description: 'Allow every distinct matching event to start a new run.' },
]

export function ReenrollmentPolicySettings({ value, onChange }: { value: ReenrollmentPolicy; onChange(value: ReenrollmentPolicy): void }) {
  return (
    <section className="rounded-xl border border-[var(--border-color)] bg-white/60 p-4 backdrop-blur-md dark:bg-white/5 lg:col-span-2">
      <h3 className="text-heading text-sm font-bold">Enrollment frequency</h3>
      <p className="text-muted mt-1 text-[10px] leading-4">Choose whether the same record may enter this workflow again when another matching event occurs.</p>
      <div className="mt-4 grid gap-2 sm:grid-cols-3" role="radiogroup" aria-label="Re-enrollment policy">
        {reenrollmentOptions.map((option) => {
          const selected = value === option.value
          return (
            <label className={`cursor-pointer rounded-lg border p-3 transition ${selected ? 'border-brand-300 bg-brand-50 dark:border-brand-700 dark:bg-brand-500/10' : 'border-[var(--border-color)] bg-[var(--subtle-fg)]'}`} key={option.value}>
              <span className="flex items-center gap-2">
                <input type="radio" name="workflow-reenrollment-policy" value={option.value} checked={selected} onChange={() => onChange(option.value)} />
                <strong className="text-heading text-[11px]">{option.title}</strong>
              </span>
              <span className="text-muted mt-1.5 block pl-5 text-[9.5px] leading-4">{option.description}</span>
            </label>
          )
        })}
      </div>
      <p className="text-muted mt-3 text-[9.5px] leading-4">This is a versioned setting. Save and publish the resulting draft before it affects new enrollments. Duplicate delivery of the same event is still ignored.</p>
    </section>
  )
}

export function formatDate(value?: string) {
  return formatServerDate(value)
}

function formatJsonList(value?: string) {
  if (!value) return ''
  try {
    const parsed: unknown = JSON.parse(value)
    return Array.isArray(parsed) ? parsed.map(String).join(', ') : ''
  } catch {
    return ''
  }
}

function safeJsonEvidence(value?: string) {
  if (!value) return ''
  try {
    return JSON.stringify(JSON.parse(value), null, 2)
  } catch {
    return 'Evidence unavailable: malformed legacy JSON.'
  }
}

interface CreateForm { title: string; primary_doctype: string; folder: string }

function CreateDialog({ close, created, folders, initialFolder }: { close(): void; created(id: string): void; folders: WorkflowFolder[]; initialFolder: string }) {
  const dialogRef = useDialogA11y(true, close)
  const { register, control, handleSubmit, formState: { isSubmitting } } = useForm<CreateForm>({ defaultValues: { primary_doctype: '', folder: initialFolder } })
  const [error, setError] = useState('')
  const loadDoctypes = useCallback((search: string) => searchDoctypes('read', search).then((rows) => rows.map((row) => ({ value: row.name, label: row.label || row.name, description: row.module }))), [])
  const submit = handleSubmit(async (values) => {
    try {
      const result = await call<{ workflow: string }>('create_workflow', { envelope: { payload: { ...values, trigger_type: 'trigger.any' } } }, true)
      created(result.workflow)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to create workflow')
    }
  })
  return (
    <div className="dialog-backdrop fixed inset-0 z-50 grid place-items-center p-4" role="dialog" aria-modal="true" aria-labelledby="create-workflow-title" onClick={(e) => { if (e.target === e.currentTarget) close() }}>
      <div ref={dialogRef} tabIndex={-1} className="dialog-card grid w-full max-w-3xl overflow-hidden rounded-2xl md:grid-cols-[250px_1fr]">
        <aside className="relative hidden overflow-hidden bg-[#192733] p-7 text-white md:block">
          <div className="absolute -right-20 -top-16 size-52 rounded-full bg-brand-500/25 blur-2xl" />
          <div className="absolute -bottom-20 -left-16 size-48 rounded-full bg-magic-500/25 blur-2xl" />
          <span className="relative grid size-11 place-items-center rounded-xl bg-white/10 ring-1 ring-white/15"><WandSparkles size={21} /></span>
          <h2 className="relative mt-6 text-xl font-bold tracking-tight">Make busywork disappear.</h2>
          <p className="relative mt-2 text-xs leading-5 text-slate-300">Start with a business record, then configure enrollment directly on the canvas.</p>
          <div className="relative mt-8 space-y-3 text-[11px] text-slate-300">
            <p className="flex gap-2"><ShieldCheck className="shrink-0 text-emerald-400" size={15} />Frappe permissions stay authoritative</p>
            <p className="flex gap-2"><Layers3 className="shrink-0 text-brand-300" size={15} />Every published version is immutable</p>
            <p className="flex gap-2"><Sparkles className="shrink-0 text-violet-300" size={15} />Simulation never changes live data</p>
          </div>
        </aside>
        <form onSubmit={submit} className="bg-white/40 dark:bg-[#18212b]/40 backdrop-blur-sm p-5 sm:p-7">
          <div className="flex items-start justify-between gap-4">
            <div><p className="text-[10px] font-bold uppercase tracking-[0.14em] text-brand-600">New automation</p><h2 id="create-workflow-title" className="text-heading mt-1 text-xl font-bold tracking-tight">Create a workflow</h2><p className="text-muted mt-1 text-xs">Choose the workflow name and business record.</p></div>
            <button type="button" className="icon-button" onClick={close} aria-label="Close"><X size={18} /></button>
          </div>
          <div className="mt-6 space-y-4">
            <label className="text-heading block text-xs font-semibold">Workflow name<input className={`${field} mt-1.5`} placeholder="e.g. Qualify new enterprise leads" {...register('title', { required: true })} /></label>
            <label className="text-heading block text-xs font-semibold">Business DocType<span className="mt-1.5 block"><Controller control={control} name="primary_doctype" rules={{ required: true }} render={({ field: doctypeField }) => <AsyncCombobox ariaLabel="Business DocType" value={doctypeField.value} onChange={doctypeField.onChange} loadOptions={loadDoctypes} placeholder="Search DocTypes by name or module…" />}/></span><span className="text-muted mt-1.5 block text-[10px] font-normal">Only readable, automation-safe DocTypes appear here.</span></label>
			<label className="text-heading block text-xs font-semibold">Folder <span className="text-muted font-normal">(optional)</span><select className={`${field} mt-1.5`} {...register('folder')}><option value="">Unfiled</option>{folders.map((folder) => <option value={folder.name} key={folder.name}>{folder.name}</option>)}</select><span className="text-muted mt-1.5 block text-[10px] font-normal">Create nested folders from the workflow list.</span></label>
            {error && <p className="rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-700">{error}</p>}
          </div>
          <div className="mt-7 flex justify-end gap-2"><button type="button" className={secondary} onClick={close}>Cancel</button><button className={primary} disabled={isSubmitting}>{isSubmitting ? <LoaderCircle className="animate-spin" size={15} /> : <Plus size={15} />}Create workflow</button></div>
        </form>
      </div>
    </div>
  )
}

interface CreateAiForm {
  title: string
  primary_doctype: string
  folder: string
  prompt: string
}

const AI_STARTERS = [
  {
    label: 'Lead SLA & Routing',
    doctype: 'Lead',
    title: 'Lead SLA & Escalation',
    prompt: 'When a new Lead is created with high priority, wait 2 hours. If still unassigned, send an alert email to the Sales Manager and reassign to the on-call team.',
  },
  {
    label: 'Overdue Invoice Reminder',
    doctype: 'Sales Invoice',
    title: 'Overdue Payment Reminder',
    prompt: 'When a Sales Invoice is overdue by 7 days and outstanding amount is greater than 500, send a polite payment reminder email with PDF attachment, then wait 5 days.',
  },
  {
    label: 'VIP Customer Onboarding',
    doctype: 'Customer',
    title: 'VIP Customer Onboarding',
    prompt: 'When a Customer is marked as VIP, create a welcome task for the account executive, send a personalized onboarding email, and add a calendar milestone.',
  },
]

export function CreateWithAiDialog({ close, created, folders = [], initialFolder = '' }: { close(): void; created(id: string): void; folders?: WorkflowFolder[]; initialFolder?: string }) {
  const dialogRef = useDialogA11y(true, close, 'Create workflow with AI')
  const { register, control, handleSubmit, setValue, watch, formState: { isSubmitting } } = useForm<CreateAiForm>({
    defaultValues: { title: '', primary_doctype: '', folder: initialFolder, prompt: '' },
  })
  const [error, setError] = useState('')
  const promptVal = watch('prompt') || ''
  const doctypeVal = watch('primary_doctype') || ''

  const loadDoctypes = useCallback(
    (search: string) =>
      searchDoctypes('read', search).then((rows) =>
        rows.map((row) => ({ value: row.name, label: row.label || row.name, description: row.module }))
      ),
    []
  )

  const submit = handleSubmit(async (values) => {
    if (!values.prompt.trim()) {
      setError('Please describe what automation you want the AI to create.')
      return
    }
    if (!values.primary_doctype) {
      setError('Please select a Business DocType for this workflow.')
      return
    }
    setError('')
    try {
      const finalTitle = values.title.trim() || `${values.primary_doctype} AI Automation`
      const result = await call<{ workflow: string }>(
        'create_workflow',
        {
          envelope: {
            payload: {
              title: finalTitle,
              primary_doctype: values.primary_doctype,
              folder: values.folder || '',
              trigger_type: 'trigger.any',
            },
          },
        },
        true
      )
      window.sessionStorage.setItem(`finbyz:ai_initial_prompt:${result.workflow}`, values.prompt.trim())
      created(result.workflow)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to create workflow')
    }
  })

  return (
    <div
      className="dialog-backdrop fixed inset-0 z-50 grid place-items-center p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="create-ai-workflow-title"
      onClick={(e) => {
        if (e.target === e.currentTarget) close()
      }}
    >
      <div
        ref={dialogRef}
        tabIndex={-1}
        className="dialog-card w-full max-w-xl overflow-hidden rounded-xl border border-[var(--border-color)] bg-[var(--card-bg)] shadow-xl"
      >
        <form onSubmit={submit} className="flex flex-col">
          <div className="border-b border-[var(--border-color)] p-5 sm:p-6">
            <div className="flex items-start justify-between gap-4">
              <div className="flex items-start gap-3">
                <span className="grid size-9 shrink-0 place-items-center rounded-lg border border-[var(--border-color)] bg-[var(--subtle-fg)] text-[var(--heading-color)]">
                  <WandSparkles size={17} />
                </span>
                <div>
                  <div className="flex items-center gap-2">
                    <h2 id="create-ai-workflow-title" className="text-heading text-base font-bold tracking-tight">
                      New with AI
                    </h2>
                    <span className="rounded border border-[var(--border-color)] bg-[var(--subtle-fg)] px-1.5 py-0.5 text-[9px] font-medium text-[var(--text-muted)]">
                      AI Workflow Studio
                    </span>
                  </div>
                  <p className="text-muted mt-0.5 text-xs">
                    Describe your business requirements. The assistant configures nodes, logic, and triggers automatically.
                  </p>
                </div>
              </div>
              <button type="button" className="icon-button" onClick={close} aria-label="Close">
                <X size={17} />
              </button>
            </div>
          </div>

          <div className="space-y-4 p-5 sm:p-6">
            <div>
              <label className="text-heading block text-xs font-semibold">
                Business DocType <span className="text-red-500">*</span>
              </label>
              <span className="mt-1.5 block">
                <Controller
                  control={control}
                  name="primary_doctype"
                  rules={{ required: true }}
                  render={({ field: doctypeField }) => (
                    <AsyncCombobox
                      ariaLabel="Business DocType"
                      value={doctypeField.value}
                      onChange={doctypeField.onChange}
                      loadOptions={loadDoctypes}
                      placeholder="Choose record type (e.g. Sales Invoice, Lead, Customer)…"
                    />
                  )}
                />
              </span>
            </div>

            <div>
              <div className="flex items-center justify-between">
                <label className="text-heading block text-xs font-semibold">
                  Automation instructions <span className="text-red-500">*</span>
                </label>
                <span className="text-light text-[10px]">
                  {promptVal.length} chars
                </span>
              </div>
              <textarea
                className={`${field} mt-1.5 min-h-[95px] w-full resize-y rounded-lg leading-relaxed text-xs`}
                placeholder="e.g. When a Sales Invoice is overdue by 7 days and outstanding amount > 1000, send an email reminder to customer, wait 3 days, and notify accounts manager if unpaid."
                {...register('prompt', { required: true })}
              />
            </div>

            <div>
              <p className="text-light text-[9.5px] font-bold uppercase tracking-wider mb-1.5">
                Starter templates:
              </p>
              <div className="flex flex-wrap gap-1.5">
                {AI_STARTERS.map((s) => (
                  <button
                    key={s.label}
                    type="button"
                    onClick={() => {
                      setValue('primary_doctype', s.doctype)
                      setValue('title', s.title)
                      setValue('prompt', s.prompt)
                    }}
                    className="rounded border border-[var(--border-color)] bg-[var(--subtle-fg)] px-2.5 py-1 text-[11px] font-medium text-[var(--text-color)] transition-colors hover:border-[var(--dark-border-color)] hover:bg-[var(--control-hover-bg)]"
                  >
                    ✨ {s.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="grid gap-3 sm:grid-cols-2 pt-1">
              <label className="text-heading block text-xs font-semibold">
                Workflow title <span className="text-muted font-normal">(optional)</span>
                <input
                  className={`${field} mt-1.5`}
                  placeholder={doctypeVal ? `${doctypeVal} AI Automation` : 'e.g. Overdue Payment Reminder'}
                  {...register('title')}
                />
              </label>

              <label className="text-heading block text-xs font-semibold">
                Folder <span className="text-muted font-normal">(optional)</span>
                <select className={`${field} mt-1.5`} {...register('folder')}>
                  <option value="">Unfiled</option>
                  {folders.map((folder) => <option value={folder.name} key={folder.name}>{folder.name}</option>)}
                </select>
              </label>
            </div>

            {error && (
              <p className="rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-700 dark:border-red-900 dark:bg-red-500/10 dark:text-red-300">
                {error}
              </p>
            )}
          </div>

          <div className="flex justify-end gap-2 border-t border-[var(--border-color)] bg-[var(--subtle-fg)]/40 px-5 py-4 sm:px-6">
            <button type="button" className={secondary} onClick={close}>
              Cancel
            </button>
            <button className={magic} disabled={isSubmitting}>
              {isSubmitting ? (
                <LoaderCircle className="animate-spin" size={14} />
              ) : (
                <WandSparkles size={14} />
              )}
              Create with AI
            </button>
          </div>
        </form>
      </div>
    </div>
  )
}

export function DeleteWorkflowDialog({ workflow, close, deleted }: { workflow: WorkflowSummary; close(): void; deleted(): void }) {
  const dialogRef = useDialogA11y(true, close)
  const permanent = Boolean(workflow.latest_version) || workflow.status !== 'DRAFT'
  const [confirmText, setConfirmText] = useState('')
  const [deleting, setDeleting] = useState(false)
  const [error, setError] = useState('')
  const remove = async () => {
    setDeleting(true)
    setError('')
    try {
      await call('delete_workflow', mutationEnvelope(workflow.name, { delete_history: permanent ? 1 : 0 }), true)
      deleted()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to delete this workflow')
      setDeleting(false)
    }
  }
  return (
    <div className="dialog-backdrop fixed inset-0 z-50 grid place-items-center p-4" role="dialog" aria-modal="true" aria-labelledby="delete-workflow-title" onClick={(e) => { if (e.target === e.currentTarget) close() }}>
      <div ref={dialogRef} tabIndex={-1} className="dialog-card relative w-full max-w-md rounded-2xl p-5 sm:p-6">
        <button className="icon-button absolute right-4 top-4" onClick={close} aria-label="Close delete dialog"><X size={17} /></button>
        <span className="grid size-10 place-items-center rounded-xl bg-red-50 text-red-600 dark:bg-red-500/10"><Trash2 size={18} /></span>
        <h2 id="delete-workflow-title" className="text-heading mt-4 text-lg font-bold">{permanent ? 'Permanently delete workflow?' : 'Delete this draft?'}</h2>
        <p className="text-muted mt-2 text-xs leading-5">{permanent ? <>This permanently removes the workflow, versions, runs, enrollment history, logs, schedules, and comments. It cannot be undone. Type <strong className="text-heading">{workflow.name}</strong> to confirm.</> : <>Only this unpublished draft and its setup data will be removed. Type <strong className="text-heading">{workflow.name}</strong> to confirm.</>}</p>
        <input className={`${field} mt-4`} value={confirmText} onChange={(event) => setConfirmText(event.target.value)} placeholder={workflow.name} autoFocus />
        {error && <p className="mt-3 rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-700 dark:border-red-900 dark:bg-red-500/10 dark:text-red-300">{error}</p>}
        <div className="mt-6 flex justify-end gap-2"><button className={secondary} onClick={close} disabled={deleting}>Cancel</button><button className="btn-core border border-red-600 bg-red-600 text-white hover:bg-red-700" disabled={confirmText !== workflow.name || deleting} onClick={() => void remove()}>{deleting ? <LoaderCircle className="animate-spin" size={14} /> : <Trash2 size={14} />}{permanent ? 'Delete permanently' : 'Delete draft'}</button></div>
      </div>
    </div>
  )
}

export function MoveWorkflowDialog({ workflow, folders = [], close, moved }: { workflow: WorkflowSummary; folders?: WorkflowFolder[]; close(): void; moved(folder: string): Promise<void> | void }) {
  const dialogRef = useDialogA11y(true, close)
  const [folder, setFolder] = useState(workflow.folder || '')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const normalizedFolder = folder.trim()
  const unchanged = normalizedFolder === (workflow.folder || '')
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (unchanged) {
      close()
      return
    }
    setSaving(true)
    setError('')
    try {
      await moved(normalizedFolder)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to move this workflow')
      setSaving(false)
    }
  }
  return (
    <div className="dialog-backdrop fixed inset-0 z-50 grid place-items-center p-4" role="dialog" aria-modal="true" aria-labelledby="move-workflow-title" onClick={(event) => { if (event.target === event.currentTarget) close() }}>
      <div ref={dialogRef} tabIndex={-1} className="dialog-card relative w-full max-w-md rounded-2xl p-5 sm:p-6">
       <form onSubmit={(event) => void submit(event)}>
        <button type="button" className="icon-button absolute right-4 top-4" onClick={close} aria-label="Close move workflow dialog"><X size={17} /></button>
        <span className="grid size-10 place-items-center rounded-xl bg-brand-50 text-brand-600 dark:bg-brand-500/10"><Layers3 size={18} /></span>
        <h2 id="move-workflow-title" className="text-heading mt-4 text-lg font-bold">Move workflow</h2>
        <p className="text-muted mt-1 text-xs leading-5">Choose a folder for <strong className="text-heading">{workflow.title}</strong>. Leave it empty to show the workflow as Unfiled.</p>
        <div className="mt-5"><label htmlFor="move-workflow-folder" className="text-heading block text-xs font-semibold">Folder</label>
          <select id="move-workflow-folder" className={`${field} mt-1.5`} value={folder} onChange={(event) => setFolder(event.target.value)} autoFocus><option value="">Unfiled</option>{workflow.folder && !folders.some((item) => item.name === workflow.folder) && <option value={workflow.folder}>{workflow.folder}</option>}{folders.map((item) => <option value={item.name} key={item.name}>{item.name}</option>)}</select>
          <span className="text-muted mt-1.5 block text-[10px] font-normal">Choose an existing folder from the tree.</span>
        </div>
        {error && <p className="mt-3 rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-700 dark:border-red-900 dark:bg-red-500/10 dark:text-red-300">{error}</p>}
        <div className="mt-6 flex justify-end gap-2"><button type="button" className={secondary} onClick={close} disabled={saving}>Cancel</button><button type="submit" className={primary} disabled={saving || unchanged}>{saving ? <LoaderCircle className="animate-spin" size={14} /> : <Layers3 size={14} />}Move</button></div>
       </form>
      </div>
    </div>
  )
}

interface WorkflowFolder { name: string; folder_name: string; parent_folder?: string | null }

export function WorkflowListPage() {
  const [rows, setRows] = useState<WorkflowSummary[]>([])
  const [folders, setFolders] = useState<WorkflowFolder[]>([])
  const [selectedFolder, setSelectedFolder] = useState<string | null>(null)
  const [expandedFolders, setExpandedFolders] = useState<Set<string>>(new Set())
  const [folderName, setFolderName] = useState('')
  const [folderParent, setFolderParent] = useState('')
  const [addingFolder, setAddingFolder] = useState(false)
  const folderDialogRef = useDialogA11y(addingFolder, () => setAddingFolder(false), 'Create folder')
  const [savingFolder, setSavingFolder] = useState(false)
  const [folderError, setFolderError] = useState('')
  const [runtime, setRuntime] = useState<RuntimeHealth>()
  const [creating, setCreating] = useState(false)
  const [creatingAi, setCreatingAi] = useState(false)
  const [loading, setLoading] = useState(true)
  const [loadingMore, setLoadingMore] = useState(false)
  const [hasMoreWorkflows, setHasMoreWorkflows] = useState(false)
  const [workflowSearch, setWorkflowSearch] = useState('')
  const [appliedWorkflowSearch, setAppliedWorkflowSearch] = useState('')
  const workflowRequestSequence = useRef(0)
  const loadFolders = useCallback(async () => {
    const value = await call<{ rows: WorkflowFolder[] }>('list_workflow_folders')
    setFolders(value.rows)
    setExpandedFolders((current) => new Set([...current, ...value.rows.map((row) => row.name)]))
  }, [])
  useEffect(() => { void loadFolders().catch(() => setFolderError('Unable to load workflow folders')) }, [loadFolders])
  const [error, setError] = useState('')
  const [deleting, setDeleting] = useState<WorkflowSummary>()
  const [moving, setMoving] = useState<WorkflowSummary>()
  const confirmation = useConfirmDialog()
  const navigate = useNavigate()
  const load = useCallback(async (start = 0, append = false, signal?: AbortSignal) => {
	const sequence = ++workflowRequestSequence.current
	if (append) setLoadingMore(true)
	else setLoading(true)
    setError('')
    try {
      const [value, health] = await Promise.all([
		call<{ rows: WorkflowSummary[]; has_more: boolean }>('list_workflows', { search: appliedWorkflowSearch, folder: selectedFolder === null ? undefined : selectedFolder, start, page_length: 50 }, false, signal),
		call<RuntimeHealth>('get_runtime_health', {}, false, signal),
      ])
	  if (sequence !== workflowRequestSequence.current) return
	  setRows((current) => append ? [...current, ...value.rows] : value.rows)
	  setHasMoreWorkflows(value.has_more)
      setRuntime(health)
    } catch (reason) {
	  if (!signal?.aborted && sequence === workflowRequestSequence.current) setError(reason instanceof Error ? reason.message : 'Unable to load workflows')
    } finally {
	  if (sequence === workflowRequestSequence.current) { setLoading(false); setLoadingMore(false) }
    }
  }, [appliedWorkflowSearch, selectedFolder])
  useEffect(() => {
	const controller = new AbortController()
	void load(0, false, controller.signal)
	return () => controller.abort()
  }, [load])
  useEffect(() => {
	const timer = window.setTimeout(() => setAppliedWorkflowSearch(workflowSearch.trim()), 300)
	return () => window.clearTimeout(timer)
  }, [workflowSearch])
  const saveNewFolder = async (event: FormEvent) => {
    event.preventDefault()
    if (!folderName.trim()) return
    setSavingFolder(true)
    setFolderError('')
    try {
      const result = await call<{ path: string }>('create_workflow_folder', { folder_name: folderName.trim(), parent_folder: folderParent || undefined }, true)
      setFolderName('')
      setAddingFolder(false)
      await loadFolders()
      setSelectedFolder(result.path)
    } catch (reason) {
      setFolderError(reason instanceof Error ? reason.message : 'Unable to create folder')
    } finally {
      setSavingFolder(false)
    }
  }
  const removeFolder = async (path: string) => {
    if (!await confirmation.ask({ title: 'Delete this folder?', description: 'The folder must contain no workflows or subfolders.', confirmLabel: 'Delete folder', tone: 'danger' })) return
    try {
      await call('delete_workflow_folder', { path }, true)
      if (selectedFolder === path) setSelectedFolder(null)
      await loadFolders()
    } catch (reason) {
      setFolderError(reason instanceof Error ? reason.message : 'Unable to delete folder')
    }
  }
  const renameFolder = async (item: WorkflowFolder) => {
    const next = window.prompt('New folder name', item.folder_name)?.trim()
    if (!next || next === item.folder_name) return
    try {
      const result = await call<{ path: string }>('rename_workflow_folder', { path: item.name, new_name: next }, true)
      if (selectedFolder === item.name || selectedFolder?.startsWith(`${item.name}/`)) setSelectedFolder(result.path + selectedFolder.slice(item.name.length))
      await loadFolders()
      await load()
    } catch (reason) {
      setFolderError(reason instanceof Error ? reason.message : 'Unable to rename folder')
    }
  }
  const renderFolder = (item: WorkflowFolder, depth: number): ReactNode => {
    const children = folders.filter((row) => row.parent_folder === item.name)
    const expanded = expandedFolders.has(item.name)
    return <div key={item.name}>
      <div className={`group flex items-center rounded-lg ${selectedFolder === item.name ? 'bg-brand-50 text-brand-700 dark:bg-brand-500/10 dark:text-brand-300' : 'text-body hover:bg-[var(--subtle-fg)]'}`} style={{ paddingLeft: depth * 13 }}>
        <button type="button" className="grid size-6 shrink-0 place-items-center" aria-label={`${expanded ? 'Collapse' : 'Expand'} ${item.folder_name}`} onClick={() => setExpandedFolders((current) => { const next = new Set(current); if (expanded) next.delete(item.name); else next.add(item.name); return next })}>{children.length ? <ChevronRight size={13} className={expanded ? 'rotate-90' : ''} /> : null}</button>
        <button type="button" className="flex min-w-0 flex-1 items-center gap-2 py-2 text-left text-xs" onClick={() => setSelectedFolder(item.name)}>{expanded ? <FolderOpen size={14} /> : <Folder size={14} />}<span className="truncate" title={item.name}>{item.folder_name}</span></button>
        {canBuild && <button type="button" className="icon-button !size-6 opacity-0 group-hover:opacity-100 focus:opacity-100" aria-label={`Add subfolder in ${item.name}`} onClick={() => { setFolderParent(item.name); setFolderName(''); setFolderError(''); setAddingFolder(true) }}><Plus size={12} /></button>}
        {canBuild && <button type="button" className="icon-button !size-6 opacity-0 group-hover:opacity-100 focus:opacity-100" aria-label={`Rename folder ${item.name}`} onClick={() => void renameFolder(item)}><Pencil size={12} /></button>}
        {isSystemManager && <button type="button" className="icon-button !size-6 text-red-500 opacity-0 group-hover:opacity-100 focus:opacity-100" aria-label={`Delete folder ${item.name}`} onClick={() => void removeFolder(item.name)}><Trash2 size={12} /></button>}
      </div>
      {expanded && children.map((child) => renderFolder(child, depth + 1))}
    </div>
  }
  const [sharing, setSharing] = useState<{ id: string; title: string } | null>(null)
  const [archivesOpen, setArchivesOpen] = useState(false)
  const canBuild = hasRole('Automation Builder', 'Automation Publisher')
  const canOperate = hasRole('Automation Operator', 'Automation Publisher')
  const isSystemManager = hasRole('System Manager', 'Automation Manager')
  const setWorkflowState = async (workflowId: string, status: 'ACTIVE' | 'PAUSED' | 'DISABLED') => {
    if (status === 'DISABLED' && !await confirmation.ask({
      title: 'Disable this workflow?',
      description: 'New enrollments will stop. Active runs and waiting timers will be cancelled, while published history remains available.',
      confirmLabel: 'Disable workflow',
      tone: 'danger',
    })) return
    try {
      await call('set_state', mutationEnvelope(workflowId, { status }), true)
      await load()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to change workflow state')
    }
  }
  const cloneWorkflow = async (row: WorkflowSummary) => {
    try {
      const result = await call<{ workflow: string }>('clone_workflow', mutationEnvelope(row.name, { title: `Copy of ${row.title}` }), true)
      navigate(`/${result.workflow}`)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to clone workflow')
    }
  }
  return (
    <div className="app-shell">
      <Header>
        <ProductBrand />
        <div className="flex items-center gap-2">
          <div className="hidden text-right sm:block"><p className="text-heading text-[11px] font-semibold">{window.frappe?.boot?.user}</p><p className="text-light text-[9px]">{window.frappe?.boot?.site_name}</p></div>
          {canOperate && <Link className={secondary} to="/operations"><Activity size={14} /><span className="hidden sm:inline">Operations</span></Link>}
          <DeskLink />
          {isSystemManager && canBuild && <button type="button" className={secondary} onClick={() => setArchivesOpen(true)} title="Download archived run logs"><History size={13} />Archives</button>}<ThemeToggle />{sharing && <WorkflowAccessDialog workflowId={sharing.id} title={sharing.title} onClose={() => setSharing(null)} />}{archivesOpen && <RunArchivesDialog onClose={() => setArchivesOpen(false)} />}
          {canBuild && <Link className={secondary} to="/templates"><Layers3 size={14} /><span className="hidden sm:inline">Templates</span></Link>}
          {canBuild && <button className={magic} onClick={() => setCreatingAi(true)} title="Generate workflow from natural language with AI"><Sparkles size={14} /><span className="hidden sm:inline">New with AI</span></button>}
          {canBuild && <button className={primary} onClick={() => setCreating(true)}><Plus size={15} /><span className="hidden sm:inline">Create workflow</span></button>}
        </div>
      </Header>
      <main className="mx-auto w-full max-w-[1840px] px-4 pb-12 pt-4 sm:px-6 lg:px-8">
        {runtime && canOperate && <Link className="runtime-summary" data-healthy={runtime.healthy ? 'true' : 'false'} to="/operations" aria-label="Open automation runtime">
          <span className="runtime-summary__icon">{runtime.healthy ? <ShieldCheck size={16} /> : <AlertTriangle size={16} />}</span>
          <span className="min-w-0 flex-1"><span className="flex items-center gap-2"><strong className="text-heading text-[11px]">Automation runtime</strong><Status value={runtime.enabled ? 'ACTIVE' : 'DISABLED'} /></span><small>{runtime.healthy ? `${runtime.active_subscriptions} active subscriptions · no operational attention needed` : runtime.reasons.length ? runtime.reasons.join(', ') : 'Runtime needs attention'}</small></span>
          <span className="runtime-summary__counts"><span>{runtime.outbox.PENDING} ready</span>{runtime.outbox.FAILED > 0 && <span className="text-amber-600">{runtime.outbox.FAILED} retry</span>}{runtime.outbox.DEAD > 0 && <span className="text-red-600">{runtime.outbox.DEAD} dead</span>}</span>
          <span className="runtime-summary__open">View runtime <ChevronRight size={14} /></span>
        </Link>}

        <section className="mt-7">
          <div className="mb-3 flex items-end justify-between gap-4">
			<div><h2 className="text-heading text-base font-bold">Your workflows</h2><p className="text-muted mt-0.5 text-xs">Drafts, active automations, and operational controls.</p></div>
			<div className="flex items-center gap-3"><div className="relative w-56"><Search className="absolute left-3 top-1/2 -translate-y-1/2 text-[var(--text-light)]" size={13} /><input className="frappe-control h-9 w-full pl-9 text-xs" type="search" value={workflowSearch} onChange={(event) => setWorkflowSearch(event.target.value)} placeholder="Search workflows…" /></div><span className="text-light text-[10px]">{rows.length} shown</span></div>
          </div>
          <div className="grid items-start gap-4 lg:grid-cols-[232px_minmax(0,1fr)]">
            <aside className="surface-flat self-start rounded-xl border border-[var(--border-color)] p-3" aria-label="Workflow folders">
              <div className="mb-2 flex items-center justify-between px-2"><strong className="text-heading text-xs">Folders</strong>{canBuild && <button type="button" className="icon-button !size-7" aria-label="Create folder" onClick={() => { setFolderParent(selectedFolder || ''); setFolderName(''); setFolderError(''); setAddingFolder(true) }}><Plus size={15} /></button>}</div>
              <button type="button" className={`flex w-full items-center gap-2 rounded-lg px-2 py-2 text-left text-xs ${selectedFolder === null ? 'bg-brand-50 font-semibold text-brand-700 dark:bg-brand-500/10 dark:text-brand-300' : 'text-body hover:bg-[var(--subtle-fg)]'}`} onClick={() => setSelectedFolder(null)}><FolderOpen size={14} />All workflows</button>
              <button type="button" className={`flex w-full items-center gap-2 rounded-lg px-2 py-2 text-left text-xs ${selectedFolder === '' ? 'bg-brand-50 font-semibold text-brand-700 dark:bg-brand-500/10 dark:text-brand-300' : 'text-body hover:bg-[var(--subtle-fg)]'}`} onClick={() => setSelectedFolder('')}><Folder size={14} />Unfiled</button>
              <div className="mt-1 max-h-[430px] overflow-y-auto">{folders.filter((item) => !item.parent_folder).map((item) => renderFolder(item, 0))}</div>
              {folderError && !addingFolder && <p role="alert" className="mt-3 rounded-lg bg-red-50 p-2 text-[10px] text-red-700 dark:bg-red-500/10 dark:text-red-300">{folderError}</p>}
            </aside>
            <div className="min-w-0">
          <div className="surface-flat overflow-hidden rounded-xl">
            {loading ? (
              <div className="grid min-h-52 place-items-center"><LoaderCircle className="animate-spin text-brand-500" /></div>
            ) : error ? (
              <div className="px-6 py-12 text-center"><AlertTriangle className="mx-auto text-red-500" size={22} /><h3 className="text-heading mt-3 text-sm font-bold">Unable to load workflows</h3><p className="text-muted mx-auto mt-1 max-w-md text-xs">{error}</p><button className={`${primary} mt-4`} onClick={() => void load()}>Try again</button></div>
            ) : rows.length ? (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[1050px] text-left text-xs">
                  <thead className="bg-[var(--subtle-fg)] text-[9px] font-bold uppercase tracking-[0.11em] text-[var(--text-light)]"><tr><th className="px-5 py-3">Workflow</th><th className="px-5 py-3">Folder</th><th className="px-5 py-3">Business object</th><th className="px-5 py-3">Status</th><th className="px-5 py-3">Last updated</th><th className="px-5 py-3">Controls</th><th className="w-12" /></tr></thead>
                  <tbody>{rows.map((row) => (
                    <tr className="table-row" key={row.name}>
                      <td className="px-5 py-4"><div className="flex items-center gap-3"><span className="grid size-9 shrink-0 place-items-center rounded-[10px] bg-brand-50 text-brand-600 dark:bg-brand-500/10"><Workflow size={16} /></span><div>{(row.permissions?.write ?? canBuild) ? <Link className="text-heading font-bold hover:text-brand-600" to={`/${row.name}`}>{row.title}</Link> : canOperate ? <Link className="text-heading font-bold hover:text-brand-600" to={`/${row.name}/runs`}>{row.title}</Link> : <span className="text-heading font-bold" title="Your account can see this workflow in the list but cannot open it. Ask your administrator for the Automation Builder or Operator role.">{row.title}</span>}<p className="text-light mt-0.5 text-[9px]">{row.name}</p></div></div></td>
                      <td className="px-5 py-4"><button className="rounded-md border border-[var(--border-color)] bg-[var(--subtle-fg)] px-2 py-1 text-[10px] font-semibold hover:border-brand-300 hover:text-brand-600" disabled={!(row.permissions?.write ?? canBuild)} onClick={() => setMoving(row)} title={canBuild ? 'Move to another folder' : undefined}>{row.folder || 'Unfiled'}</button></td>
                      <td className="px-5 py-4"><span className="rounded-md border border-[var(--border-color)] bg-[var(--subtle-fg)] px-2 py-1 text-[10px] font-semibold">{row.primary_doctype}</span></td>
                      <td className="px-5 py-4"><Status value={row.status} /></td>
                      <td className="text-muted whitespace-nowrap px-5 py-4 text-[10px]">{formatDate(row.modified)}</td>
                      <td className="px-5 py-4"><div className="flex flex-wrap gap-1.5">{(row.permissions?.share ?? canBuild) && <button className={secondary} onClick={() => setSharing({ id: row.name, title: row.title })} title="Give one more person access to this workflow"><Users size={13} />Share</button>}{(row.permissions?.write ?? canBuild) && <button className={secondary} onClick={() => void cloneWorkflow(row)} title="Create an independent draft with fresh node and edge IDs"><Copy size={13} />Clone</button>}{(row.permissions?.operate ?? canOperate) && row.active_version && <>{row.trigger_type === 'trigger.manual' ? <Link className={secondary} to={`/${row.name}/runs`} title="Enroll a record manually and inspect runs"><Play size={13} />Enroll</Link> : <Link className={secondary} to={`/${row.name}/enrollment`} title={row.trigger_type === 'trigger.schedule' ? 'Manage schedules and backfills' : 'Enrol existing records'}><CalendarClock size={13} />{row.trigger_type === 'trigger.schedule' ? 'Schedules' : 'Backfill'}</Link>}{row.status === 'ACTIVE' ? <button className={secondary} title="Stop new enrollments while preserving resumable runtime state" onClick={() => void setWorkflowState(row.name, 'PAUSED')}><Pause size={13} />Pause</button> : row.status === 'PAUSED' ? <button className={primary} title="Revalidate the pinned version and resume execution" onClick={() => void setWorkflowState(row.name, 'ACTIVE')}><Play size={13} />Resume</button> : null}{row.status !== 'DISABLED' && <button className={ghost} title="Cancel active runs and timers; published history remains" onClick={() => void setWorkflowState(row.name, 'DISABLED')}><Ban size={13} />Disable</button>}</>}{(row.permissions?.delete ?? (canBuild && (row.owner === window.frappe?.boot?.user || isSystemManager))) && (row.status === 'DRAFT' || row.status === 'DISABLED') && <button className="btn-core btn-ghost text-red-600 hover:!bg-red-50 dark:hover:!bg-red-500/10" title={row.latest_version ? 'Permanently delete this disabled workflow and all history' : 'Delete this unpublished draft'} onClick={() => setDeleting(row)}><Trash2 size={13} />Delete</button>}</div></td>
                      <td>{(row.permissions?.write ?? canBuild) || canOperate ? <Link className="icon-button" aria-label={`Open ${row.title}`} to={(row.permissions?.write ?? canBuild) ? `/${row.name}` : `/${row.name}/runs`}><ChevronRight size={17} /></Link> : null}</td>
                    </tr>
                  ))}</tbody>
                </table>
				{hasMoreWorkflows && <div className="border-t border-[var(--border-color)] p-3 text-center"><button className={secondary} disabled={loadingMore} onClick={() => void load(rows.length, true)}>{loadingMore && <LoaderCircle className="animate-spin" size={13} />}Load more workflows</button></div>}
              </div>
            ) : (
              <div className="px-6 py-16 text-center">
                <span className="magic-orb mx-auto"><Sparkles size={20} /></span>
                <h3 className="text-heading mt-4 text-base font-bold">{!canBuild ? 'No workflows to show yet' : selectedFolder === null && !appliedWorkflowSearch ? 'Your first automation starts here' : 'No workflows found'}</h3>
                <p className="text-muted mx-auto mt-1 max-w-sm text-xs leading-5">{!canBuild ? 'You can see workflows that you own or that someone has shared with you. Ask the owner or your administrator to share one with you.' : selectedFolder === null && !appliedWorkflowSearch ? 'Choose a Frappe DocType, define an enrollment trigger, and build the journey visually or generate it with AI.' : 'Try another folder or search term, or create a workflow here.'}</p>
                {canBuild && (
                  <div className="mt-5 flex items-center justify-center gap-2">
                    <button className={magic} onClick={() => setCreatingAi(true)}><Sparkles size={15} />New with AI</button>
                    <button className={primary} onClick={() => setCreating(true)}><Plus size={15} />Create manually</button>
                  </div>
                )}
              </div>
            )}
          </div>
            </div>
          </div>
        </section>
      </main>
      {creating && <CreateDialog folders={folders} initialFolder={selectedFolder || ''} close={() => setCreating(false)} created={(id) => navigate(`/${id}`)} />}
      {creatingAi && <CreateWithAiDialog folders={folders} initialFolder={selectedFolder || ''} close={() => setCreatingAi(false)} created={(id) => navigate(`/${id}`)} />}
      {deleting && <DeleteWorkflowDialog workflow={deleting} close={() => setDeleting(undefined)} deleted={() => { setDeleting(undefined); void load() }} />}
      {moving && <MoveWorkflowDialog workflow={moving} folders={folders} close={() => setMoving(undefined)} moved={async (folder) => { await call('set_workflow_folder', mutationEnvelope(moving.name, { folder }), true); setMoving(undefined); await load() }} />}
      {addingFolder && createPortal(<div className="dialog-backdrop fixed inset-0 z-50 grid place-items-center p-4" role="dialog" aria-modal="true" aria-labelledby="create-folder-title" onClick={(event) => { if (event.target === event.currentTarget) setAddingFolder(false) }}>
        <div ref={folderDialogRef} tabIndex={-1} className="dialog-card relative w-full max-w-md rounded-2xl p-5 sm:p-6">
          <button type="button" className="icon-button absolute right-4 top-4" aria-label="Close create folder dialog" onClick={() => setAddingFolder(false)}><X size={17} /></button>
          <span className="grid size-10 place-items-center rounded-xl bg-brand-50 text-brand-600 dark:bg-brand-500/10"><Folder size={18} /></span>
          <h2 id="create-folder-title" className="text-heading mt-4 text-lg font-bold">Create folder</h2>
          <p className="text-muted mt-1 text-xs">Organize workflows into folders and subfolders.</p>
          <form className="mt-5 space-y-4" onSubmit={(event) => void saveNewFolder(event)}>
            <label className="text-heading block text-xs font-semibold">Parent folder<select className={`${field} mt-1.5`} value={folderParent} onChange={(event) => setFolderParent(event.target.value)}><option value="">Top level</option>{folders.map((item) => <option value={item.name} key={item.name}>{item.name}</option>)}</select></label>
            <label className="text-heading block text-xs font-semibold">Folder name<input className={`${field} mt-1.5`} value={folderName} maxLength={140} onChange={(event) => setFolderName(event.target.value)} autoFocus /></label>
            {folderError && <p role="alert" className="rounded-lg bg-red-50 p-3 text-xs text-red-700 dark:bg-red-500/10 dark:text-red-300">{folderError}</p>}
            <div className="flex justify-end gap-2"><button type="button" className={secondary} disabled={savingFolder} onClick={() => setAddingFolder(false)}>Cancel</button><button type="submit" className={primary} disabled={savingFolder || !folderName.trim()}>{savingFolder ? <LoaderCircle className="animate-spin" size={14} /> : <Plus size={14} />}Create folder</button></div>
          </form>
        </div>
      </div>, document.body)}
      {confirmation.dialog}
    </div>
  )
}

export function CommunicationSettingsButton({ menuItem = false, onActivated }: { menuItem?: boolean; onActivated?(): void } = {}) {
  const doc = useWorkflowDocument()
  const actions = useWorkflowActions()
  const [open, setOpen] = useState(false)
  const communication = doc.settings.communication || {}
  useDialogA11y(open, () => setOpen(false), 'Communication settings')
  const update = (values: Partial<typeof communication>) => actions.updateSettings({
    ...doc.settings,
    communication: { ...communication, ...values },
  })
  return <><button className={menuItem ? 'editor-more-item' : 'btn-core btn-ghost'} title="Configure senders and response handling" onClick={() => { setOpen(true); onActivated?.() }}><Send size={14} /><span><strong>Communication</strong>{menuItem && <small>Senders and response handling</small>}</span></button>{open && createPortal(<div className="dialog-backdrop fixed inset-0 z-50 grid place-items-center p-4" role="dialog" aria-modal="true" aria-labelledby="communication-settings-title" onClick={(event) => { if (event.target === event.currentTarget) setOpen(false) }}><div className="dialog-card flex max-h-[92vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl"><div className="hero-glow flex items-start justify-between border-b border-[var(--border-color)] px-5 py-5"><div><p className="text-[10px] font-bold uppercase tracking-[0.12em] text-brand-600">Workflow communication</p><h2 id="communication-settings-title" className="text-heading mt-1 text-xl font-bold">Senders and response handling</h2><p className="text-muted mt-1 text-xs">These settings are saved with the draft and pinned to every published version.</p></div><button className="icon-button" onClick={() => setOpen(false)} aria-label="Close communication settings"><X size={17} /></button></div><div className="min-h-0 flex-1 space-y-5 overflow-y-auto p-5"><section className="grid gap-3 rounded-xl border border-[var(--border-color)] p-4 sm:grid-cols-2"><label className="text-heading text-[10px] font-semibold">Default sender name<input className={`${field} mt-1.5`} value={communication.default_sender_name || ''} onChange={(event) => update({ default_sender_name: event.target.value })} placeholder="Finbyz Sales" /></label><div><label className="text-heading text-[10px] font-semibold">Authorized sender email</label><AsyncCombobox ariaLabel="Authorized sender email" value={communication.default_sender_email || ''} onChange={(default_sender_email) => update({ default_sender_email })} loadOptions={(search) => call<{ rows: ComboboxOption[] }>('list_email_senders', { search, page_length: 20 }).then((result) => result.rows)} placeholder="Choose enabled Email Account…" /></div><label className="text-heading text-[10px] font-semibold sm:col-span-2">Default SMS sender name / number<input className={`${field} mt-1.5`} value={communication.default_sms_sender || ''} onChange={(event) => update({ default_sms_sender: event.target.value })} placeholder="FINBYZ or +41…" /><span className="text-muted mt-1 block font-normal">The configured provider must allow this sender identity.</span></label></section><section className="space-y-2 rounded-xl border border-[var(--border-color)] p-4"><label className="flex items-start gap-3 rounded-lg bg-[var(--subtle-fg)] p-3"><input className="mt-0.5" type="checkbox" checked={Boolean(communication.stop_on_response)} onChange={(event) => update({ stop_on_response: event.target.checked })} /><span><strong className="text-heading block text-[11px]">Stop when this record responds</strong><span className="text-muted mt-0.5 block text-[10px] leading-4">An incoming Frappe Communication linked to the exact enrolled record cancels its active runs.</span></span></label><label className="flex items-start gap-3 rounded-lg bg-[var(--subtle-fg)] p-3"><input className="mt-0.5" type="checkbox" checked={Boolean(communication.mark_responses_read)} onChange={(event) => update({ mark_responses_read: event.target.checked })} /><span><strong className="text-heading block text-[11px]">Mark matching response as read</strong><span className="text-muted mt-0.5 block text-[10px] leading-4">Clear the linked Communication's unread notification when stop-on-response applies.</span></span></label></section></div><div className="flex justify-end border-t border-[var(--border-color)] px-5 py-4"><button className={primary} onClick={() => setOpen(false)}>Done</button></div></div></div>, document.body)}</>
}

export function EnrollmentFrequencyButton({ menuItem = false, onActivated }: { menuItem?: boolean; onActivated?(): void } = {}) {
  const doc = useWorkflowDocument()
  const actions = useWorkflowActions()
  const [open, setOpen] = useState(false)
  const value = doc.settings.reenrollment || 'NEVER'
  useDialogA11y(open, () => setOpen(false), 'Enrollment frequency')
  const update = (reenrollment: ReenrollmentPolicy) => actions.updateSettings({ ...doc.settings, reenrollment })
  return <><button className={menuItem ? 'editor-more-item' : 'btn-core btn-ghost'} title="Choose whether records may enter this workflow again" onClick={() => { setOpen(true); onActivated?.() }}><Zap size={14} /><span><strong>Enrollment frequency</strong>{menuItem && <small>Control when records may re-enter</small>}</span></button>{open && createPortal(<div className="dialog-backdrop fixed inset-0 z-50 grid place-items-center p-4" role="dialog" aria-modal="true" aria-labelledby="enrollment-frequency-title" onClick={(event) => { if (event.target === event.currentTarget) setOpen(false) }}><div className="dialog-card flex max-h-[92vh] w-full max-w-3xl flex-col overflow-hidden rounded-2xl"><div className="hero-glow flex items-start justify-between border-b border-[var(--border-color)] px-5 py-5"><div><p className="text-[10px] font-bold uppercase tracking-[0.12em] text-brand-600">Enrollment settings</p><h2 id="enrollment-frequency-title" className="text-heading mt-1 text-xl font-bold">Enrollment frequency</h2><p className="text-muted mt-1 text-xs">Decide whether a record can start another run after it has already enrolled.</p></div><button className="icon-button" onClick={() => setOpen(false)} aria-label="Close enrollment frequency"><X size={17} /></button></div><div className="min-h-0 flex-1 overflow-y-auto p-5"><ReenrollmentPolicySettings value={value} onChange={update} /></div><div className="flex items-center justify-between gap-3 border-t border-[var(--border-color)] px-5 py-4"><p className="text-muted text-[10px]">After changing this setting, save and publish the new draft version.</p><button className={primary} onClick={() => setOpen(false)}>Done</button></div></div></div>, document.body)}</>
}

interface WorkflowCommentRow {
  name: string
  step_id?: string
  content: string
  resolved: number
  resolved_by?: string
  owner: string
  creation: string
}

interface HumanApprovalRow {
  name: string
  run: string
  node_id: string
  record_doctype: string
  record_name: string
  reviewer: string
  status: string
  allow_edit: number
  title: string
  instructions?: string
  draft_text: string
  evidence_json?: string
  created_at: string
  expires_at?: string
}

function WorkflowConnectionsButton({ menuItem = false, onActivated }: { menuItem?: boolean; onActivated?(): void }) {
  const doc = useWorkflowDocument()
  const [open, setOpen] = useState(false)
  const [rows, setRows] = useState<Array<{ kind: string; name: string; detail?: string; node_ids: string[] }>>([])
  const [loading, setLoading] = useState(false)
  useDialogA11y(open, () => setOpen(false), 'Workflow connections')
  useEffect(() => {
    if (!open) return
    setLoading(true)
    void call<{ rows: typeof rows }>('get_workflow_connections', { workflow_id: doc.workflowId }).then((value) => setRows(value.rows)).finally(() => setLoading(false))
  }, [doc.workflowId, open])
  return <><button className={menuItem ? 'editor-more-item' : 'btn-core btn-ghost'} onClick={() => { setOpen(true); onActivated?.() }}><Link2 size={14} /><span><strong>Connections</strong>{menuItem && <small>Templates, accounts and integrations</small>}</span></button>{open && createPortal(<div className="dialog-backdrop editor-drawer-backdrop fixed inset-x-0 bottom-0 top-[110px] z-50 flex justify-end" role="dialog" aria-modal="true" onClick={(event) => { if (event.target === event.currentTarget) setOpen(false) }}><div className="dialog-card editor-utility-drawer flex h-full w-full max-w-[420px] flex-col overflow-hidden"><header className="flex items-start justify-between border-b border-[var(--border-color)] px-4 py-3.5"><div><p className="text-[8px] font-bold uppercase tracking-wider text-brand-600">Dependencies</p><h2 className="text-heading mt-0.5 text-sm font-bold">Connections</h2><p className="text-muted mt-1 text-[10px]">Everything this workflow depends on.</p></div><button className="icon-button" onClick={() => setOpen(false)} aria-label="Close workflow connections"><X size={16} /></button></header><div className="min-h-0 flex-1 overflow-y-auto p-3">{loading ? <p className="text-muted p-8 text-center text-xs">Loading connections…</p> : rows.length ? <div className="divide-y divide-[var(--border-color)]">{rows.map((row) => <article className="flex items-start justify-between gap-3 px-1 py-3" key={`${row.kind}:${row.name}`}><div className="min-w-0"><span className="text-light text-[8px] font-bold uppercase tracking-wider">{row.kind}</span><strong className="text-heading mt-0.5 block break-all text-[11px]">{row.name}</strong>{row.detail && <p className="text-muted mt-0.5 text-[9px] leading-4">{row.detail}</p>}</div><span className="status-pill shrink-0">{row.node_ids.length} step{row.node_ids.length === 1 ? '' : 's'}</span></article>)}</div> : <div className="p-8 text-center"><Link2 className="mx-auto text-[var(--text-light)]" size={19} /><p className="text-heading mt-2 text-[11px] font-semibold">No connections yet</p><p className="text-muted mt-1 text-[9px]">Templates and integrations appear here as you add actions.</p></div>}</div></div></div>, document.body)}</>
}

function WorkflowCommentsButton({ menuItem = false, onActivated }: { menuItem?: boolean; onActivated?(): void }) {
  const doc = useWorkflowDocument()
  const editor = useWorkflowEditor()
  const [open, setOpen] = useState(false)
  const [rows, setRows] = useState<WorkflowCommentRow[]>([])
  const [content, setContent] = useState('')
  const [mentions, setMentions] = useState('')
  const [busy, setBusy] = useState(false)
  useDialogA11y(open, () => setOpen(false), 'Workflow comments')
  const load = useCallback(async () => {
    const value = await call<{ rows: WorkflowCommentRow[] }>('list_workflow_comments', { workflow_id: doc.workflowId })
    setRows(value.rows)
  }, [doc.workflowId])
  useEffect(() => { if (open) void load() }, [load, open])
  const submit = async () => {
    if (!content.trim()) return
    setBusy(true)
    try {
      await call('create_workflow_comment', { workflow_id: doc.workflowId, step_id: editor.selectedNodeId || undefined, content: content.trim(), mention_users: mentions.split(',').map((value) => value.trim()).filter(Boolean) }, true)
      setContent('')
      setMentions('')
      await load()
    } finally { setBusy(false) }
  }
  const resolve = async (row: WorkflowCommentRow) => {
    await call('set_workflow_comment_resolved', { comment_id: row.name, resolved: row.resolved ? 0 : 1 }, true)
    await load()
  }
  const unresolved = rows.filter((row) => !row.resolved).length
  return <><button className={menuItem ? 'editor-more-item' : 'btn-core btn-ghost'} onClick={() => { setOpen(true); onActivated?.() }}><MessageSquare size={14} /><span><strong>Comments</strong>{menuItem && <small>Discuss this workflow or selected step</small>}</span>{unresolved ? <span className="status-pill">{unresolved}</span> : null}</button>{open && createPortal(<div className="dialog-backdrop editor-drawer-backdrop fixed inset-x-0 bottom-0 top-[110px] z-50 flex justify-end" role="dialog" aria-modal="true" onClick={(event) => { if (event.target === event.currentTarget) setOpen(false) }}><div className="dialog-card editor-utility-drawer flex h-full w-full max-w-[420px] flex-col overflow-hidden"><header className="flex items-start justify-between border-b border-[var(--border-color)] px-4 py-3.5"><div><p className="text-[8px] font-bold uppercase tracking-wider text-magic-600">Collaboration</p><h2 className="text-heading mt-0.5 text-sm font-bold">Comments</h2><p className="text-muted mt-1 text-[10px]">Adding to {editor.selectedNodeId ? 'the selected step' : 'the whole workflow'}.</p></div><button className="icon-button" onClick={() => setOpen(false)} aria-label="Close workflow comments"><X size={16} /></button></header><div className="min-h-0 flex-1 space-y-2 overflow-y-auto p-3">{rows.map((row) => <article className={`rounded-lg border p-3 ${row.resolved ? 'border-[var(--border-color)] opacity-60' : 'border-brand-200 dark:border-brand-800'}`} key={row.name}><div className="flex items-center justify-between gap-2"><span className="text-light truncate text-[8px] font-bold">{row.owner} · {formatDate(row.creation)}{row.step_id ? ' · Step comment' : ''}</span><button className={ghost} onClick={() => void resolve(row)}>{row.resolved ? 'Reopen' : 'Resolve'}</button></div><p className="text-heading mt-2 whitespace-pre-wrap text-[11px] leading-4">{row.content}</p></article>)}{!rows.length && <div className="p-8 text-center"><MessageSquare className="mx-auto text-[var(--text-light)]" size={19} /><p className="text-heading mt-2 text-[11px] font-semibold">No comments yet</p><p className="text-muted mt-1 text-[9px]">Start the first discussion below.</p></div>}</div><footer className="space-y-2 border-t border-[var(--border-color)] p-3"><textarea className={`${field} min-h-20 w-full resize-y`} value={content} onChange={(event) => setContent(event.target.value)} placeholder={editor.selectedNodeId ? 'Comment on selected step…' : 'Comment on workflow…'} /><details><summary className="text-muted cursor-pointer text-[9px] font-semibold">Mention teammates</summary><input className={`${field} mt-2 w-full`} value={mentions} onChange={(event) => setMentions(event.target.value)} placeholder="User emails, separated by commas" /></details><div className="flex justify-end"><button className={primary} disabled={busy || !content.trim()} onClick={() => void submit()}><Send size={13} />Comment</button></div></footer></div></div>, document.body)}</>
}

function WorkflowApprovalsButton({ menuItem = false, onActivated }: { menuItem?: boolean; onActivated?(): void }) {
  const doc = useWorkflowDocument()
  const [open, setOpen] = useState(false)
  const [rows, setRows] = useState<HumanApprovalRow[]>([])
  const [selected, setSelected] = useState<HumanApprovalRow>()
  const [finalText, setFinalText] = useState('')
  const [comment, setComment] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useDialogA11y(open, () => setOpen(false), 'Human approvals')
  const load = useCallback(async () => {
    const value = await call<{ rows: HumanApprovalRow[] }>('list_human_approvals', { workflow_id: doc.workflowId, status: 'PENDING', page_length: 100 })
    setRows(value.rows)
    setSelected((current) => current && value.rows.find((row) => row.name === current.name) ? current : value.rows[0])
  }, [doc.workflowId])
  useEffect(() => { if (open) void load() }, [load, open])
  useEffect(() => { setFinalText(selected?.draft_text || ''); setComment(''); setError('') }, [selected])
  const decide = async (decision: 'APPROVE' | 'EDIT_AND_APPROVE' | 'REJECT') => {
    if (!selected) return
    setBusy(true)
    setError('')
    try {
      await call('resolve_human_approval', mutationEnvelope(`approval:${selected.name}:${decision}`, { approval_id: selected.name, decision, final_text: finalText, comment }), true)
      await load()
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Approval could not be resolved.') }
    finally { setBusy(false) }
  }
  const evidence = (() => { try { return selected?.evidence_json ? JSON.stringify(JSON.parse(selected.evidence_json), null, 2) : '' } catch { return '' } })()
  return <><button className={menuItem ? 'editor-more-item' : 'btn-core btn-ghost'} onClick={() => { setOpen(true); onActivated?.() }}><ShieldCheck size={14} /><span><strong>Approvals</strong>{menuItem && <small>Review drafts paused by this workflow</small>}</span>{rows.length ? <span className="status-pill">{rows.length}</span> : null}</button>{open && createPortal(<div className="dialog-backdrop editor-drawer-backdrop fixed inset-x-0 bottom-0 top-[110px] z-50 flex justify-end" role="dialog" aria-modal="true" onClick={(event) => { if (event.target === event.currentTarget) setOpen(false) }}><div className="dialog-card editor-utility-drawer flex h-full w-full max-w-[680px] flex-col overflow-hidden"><header className="flex items-start justify-between border-b border-[var(--border-color)] px-4 py-3.5"><div><p className="text-[8px] font-bold uppercase tracking-wider text-brand-600">Human in the loop</p><h2 className="text-heading mt-0.5 text-sm font-bold">Pending approvals</h2><p className="text-muted mt-1 text-[10px]">Review evidence before a workflow can continue.</p></div><button className="icon-button" onClick={() => setOpen(false)} aria-label="Close approvals"><X size={16} /></button></header><div className="grid min-h-0 flex-1 md:grid-cols-[220px_minmax(0,1fr)]"><div className="min-h-0 overflow-y-auto border-r border-[var(--border-color)] p-2">{rows.map((row) => <button type="button" className={`w-full rounded-lg p-3 text-left ${selected?.name === row.name ? 'bg-brand-50 ring-1 ring-brand-200 dark:bg-brand-500/10' : 'hover:bg-[var(--subtle-fg)]'}`} onClick={() => setSelected(row)} key={row.name}><strong className="text-heading block truncate text-[10.5px]">{row.title}</strong><span className="text-muted mt-1 block truncate text-[9px]">{row.record_doctype} · {row.record_name}</span><span className="text-light mt-1 block text-[8.5px]">Expires {formatDate(row.expires_at)}</span></button>)}{!rows.length && <p className="text-muted p-8 text-center text-[10px]">No pending approvals.</p>}</div><div className="min-h-0 overflow-y-auto p-4">{selected ? <div className="space-y-4"><div><div className="flex items-center justify-between gap-2"><h3 className="text-heading text-sm font-bold">{selected.title}</h3><Status value={selected.status} /></div><p className="text-muted mt-1 text-[10px]">Reviewer {selected.reviewer} · <Link className="text-brand-600" to={`/runs/${selected.run}`}>Open run</Link></p>{selected.instructions && <p className="text-body mt-3 rounded-lg bg-[var(--subtle-fg)] p-3 text-[10.5px] leading-4">{selected.instructions}</p>}</div>{evidence && <details><summary className="text-heading cursor-pointer text-[10px] font-bold">Evidence used</summary><pre className="text-muted mt-2 max-h-52 overflow-auto rounded-lg bg-[var(--subtle-fg)] p-3 text-[9px]">{evidence}</pre></details>}<div><label className="text-heading mb-1.5 block text-[10px] font-bold">Approved text</label><textarea className={`${field} min-h-44 w-full resize-y`} readOnly={!selected.allow_edit} value={finalText} onChange={(event) => setFinalText(event.target.value)} /></div><div><label className="text-heading mb-1.5 block text-[10px] font-bold">Decision note (optional)</label><textarea className={`${field} min-h-16 w-full resize-y`} value={comment} onChange={(event) => setComment(event.target.value)} /></div>{error && <p className="rounded-lg border border-red-200 bg-red-50 p-3 text-[10px] text-red-700">{error}</p>}<div className="flex flex-wrap justify-end gap-2"><button className={ghost} disabled={busy} onClick={() => void decide('REJECT')}>Reject</button>{Boolean(selected.allow_edit) && finalText !== selected.draft_text && <button className={secondary} disabled={busy || !finalText.trim()} onClick={() => void decide('EDIT_AND_APPROVE')}>Approve edited text</button>}<button className={primary} disabled={busy || !finalText.trim()} onClick={() => void decide('APPROVE')}>{busy && <LoaderCircle className="animate-spin" size={13} />}Approve</button></div></div> : <div className="grid h-full place-items-center text-center"><div><ShieldCheck className="mx-auto text-[var(--text-light)]" size={24} /><p className="text-muted mt-2 text-[10px]">Choose an approval to review.</p></div></div>}</div></div></div></div>, document.body)}</>
}

// WF-02: save the current draft as a reusable workflow template.
function SaveAsTemplateMenuItem({ workflowId, title, onActivated }: { workflowId: string; title: string; onActivated?: () => void }) {
  const [open, setOpen] = useState(false)
  const [name, setName] = useState('')
  const [category, setCategory] = useState('Marketing')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const save = async () => {
    setBusy(true)
    setMessage('')
    try {
      const result = await call<{ title: string }>('save_as_template', { workflow_id: workflowId, title: name, category }, true)
      setMessage(`Saved as template "${result.title}". It is offered when a new workflow is created.`)
    } catch (error) {
      setMessage(error instanceof Error ? error.message : 'Could not save the template.')
    } finally {
      setBusy(false)
    }
  }
  return <><button className="editor-more-item" onClick={() => { setName(title); setMessage(''); setOpen(true); onActivated?.() }}><Copy size={14} /><span><strong>Save as workflow template</strong><small>Reuse these steps in new workflows</small></span></button>{open && createPortal(<div className="dialog-backdrop fixed inset-0 z-50 grid place-items-center p-4" role="dialog" aria-modal="true" aria-label="Save as workflow template" onClick={(event) => { if (event.target === event.currentTarget) setOpen(false) }}><div className="dialog-card w-full max-w-md overflow-hidden rounded-2xl"><div className="border-b border-[var(--border-color)] px-5 py-4"><h2 className="text-heading text-base font-bold">Save as workflow template</h2><p className="text-muted mt-1 text-xs">The saved draft (triggers, steps and settings) becomes a template.</p></div><div className="space-y-3 p-5"><label className="text-heading block text-[10px] font-semibold">Template name<input className={`${field} mt-1.5`} value={name} onChange={(event) => setName(event.target.value)} /></label><label className="text-heading block text-[10px] font-semibold">Category<select className={`${field} mt-1.5`} value={category} onChange={(event) => setCategory(event.target.value)}>{['Marketing', 'Sales', 'Operations', 'Support'].map((option) => <option key={option}>{option}</option>)}</select></label>{message && <p className="text-muted text-[11px]">{message}</p>}</div><div className="flex justify-end gap-2 border-t border-[var(--border-color)] px-5 py-4"><button className={secondary} onClick={() => setOpen(false)}>Close</button><button className={primary} disabled={busy || !name.trim()} onClick={() => void save()}>{busy ? <LoaderCircle className="animate-spin" size={14} /> : <Copy size={14} />}Save template</button></div></div></div>, document.body)}</>
}

export function EditorMoreMenu() {
  const doc = useWorkflowDocument()
  const actions = useWorkflowActions()
  const [open, setOpen] = useState(false)
	const buttonRef = useRef<HTMLButtonElement>(null)
	const menuRef = useRef<HTMLDivElement>(null)
	const [position, setPosition] = useState({ top: 0, left: 8 })
	const triggerType = doc.graph?.nodes.find((node) => node.id === doc.graph?.start_node_id)?.type
	const showEnrollmentPage = Boolean(doc.publication?.has_published_version && triggerType !== 'trigger.manual')
	const enrollmentLabel = triggerType === 'trigger.schedule' ? 'Schedules' : triggerType === 'trigger.webhook' ? 'Webhooks' : 'Backfill'
	  const positionMenu = useCallback(() => {
		const anchor = buttonRef.current?.getBoundingClientRect()
		if (!anchor) return
		const menuWidth = 270
		const menuHeight = menuRef.current?.offsetHeight || 360
		const below = anchor.bottom + 7
		const top = below + menuHeight <= window.innerHeight - 8 ? below : Math.max(8, anchor.top - menuHeight - 7)
		const left = Math.min(Math.max(8, anchor.left), Math.max(8, window.innerWidth - menuWidth - 8))
		setPosition({ top, left })
	}, [])
	useEffect(() => {
		if (!open) return
		positionMenu()
		const close = (event: PointerEvent) => {
			const target = event.target as globalThis.Node
			if (!menuRef.current?.contains(target) && !buttonRef.current?.contains(target)) setOpen(false)
		}
		const escape = (event: KeyboardEvent) => { if (event.key === 'Escape') setOpen(false) }
		const reposition = () => positionMenu()
		document.addEventListener('pointerdown', close)
		document.addEventListener('keydown', escape)
		window.addEventListener('resize', reposition)
		window.addEventListener('scroll', reposition, true)
		return () => { document.removeEventListener('pointerdown', close); document.removeEventListener('keydown', escape); window.removeEventListener('resize', reposition); window.removeEventListener('scroll', reposition, true) }
	}, [open, positionMenu])
  return <div>
    <button ref={buttonRef} className="btn-core btn-ghost" aria-haspopup="menu" aria-expanded={open} onClick={() => { if (!open) positionMenu(); setOpen((value) => !value) }}><Ellipsis size={15} /><span className="max-xl:hidden">More</span></button>
    {createPortal(<div ref={menuRef} className="editor-more-menu" data-open={open ? 'true' : 'false'} role="menu" style={position}>
	  <EnrollmentFrequencyButton menuItem onActivated={() => setOpen(false)} />
	  <SaveAsTemplateMenuItem workflowId={doc.workflowId} title={doc.title || ''} onActivated={() => setOpen(false)} /><button className="editor-more-item" onClick={() => { setOpen(false); actions.toggle('policiesOpen', true) }}><Settings2 size={14} /><span><strong>Workflow settings</strong><small>Eligibility, timing, goals and suppressions</small></span></button>
	  <CommunicationSettingsButton menuItem onActivated={() => setOpen(false)} />
	  {showEnrollmentPage && <Link className="editor-more-item" to={`/${doc.workflowId}/enrollment`} onClick={() => setOpen(false)}><CalendarClock size={14} /><span><strong>{enrollmentLabel}</strong><small>Manage enrollment operations</small></span></Link>}
	  <button className="editor-more-item" onClick={() => { setOpen(false); void actions.validate() }}><FileCheck2 size={14} /><span><strong>Check workflow</strong><small>Validate the saved draft and permissions</small></span></button>
      <WorkflowConnectionsButton menuItem onActivated={() => setOpen(false)} />
      <WorkflowCommentsButton menuItem onActivated={() => setOpen(false)} />
      <WorkflowApprovalsButton menuItem onActivated={() => setOpen(false)} />
      <button className="editor-more-item" onClick={() => { setOpen(false); actions.toggle('versionsOpen', true) }}><GitCompareArrows size={14} /><span><strong>Version history</strong><small>Compare or restore a published version</small></span></button>
    </div>, document.body)}
  </div>
}

function EditorHeader() {
  const doc = useWorkflowDocument()
  const history = useWorkflowHistory()
	const editor = useWorkflowEditor()
  const actions = useWorkflowActions()
  const canPublish = hasRole('Automation Publisher')
  const canOperate = hasRole('Automation Operator', 'Automation Publisher')
  const publication = doc.publication
  const [resuming, setResuming] = useState(false)
  const [resumeError, setResumeError] = useState('')
  // A paused workflow whose draft has no changes has nothing to publish, so it is resumed from here.
  const pausedWithoutChanges = doc.status === 'PAUSED' && publication.has_published_version && !publication.has_unpublished_changes
  const resume = async () => {
    setResuming(true)
    setResumeError('')
    try {
      await call('set_state', mutationEnvelope(doc.workflowId, { status: 'ACTIVE' }), true)
      await actions.reload()
    } catch (reason) {
      setResumeError(reason instanceof Error ? reason.message : 'Unable to resume this workflow')
    } finally {
      setResuming(false)
    }
  }
  const triggerType = doc.graph?.nodes.find((node) => node.id === doc.graph?.start_node_id)?.type
  const publishedAndCurrent = publication.has_published_version && !publication.has_unpublished_changes && publication.state !== 'READY_TO_ACTIVATE'
  const publishLabel = publication.has_published_version
    ? publication.has_unpublished_changes
      ? 'Review changes & publish'
      : `Published v${publication.latest_version_no}`
    : 'Review & publish'
  return (
    <>
      <Header>
        <div className="flex min-w-0 items-center gap-3">
          <ProductBrand subtitle="Visual editor" />
          <span className="hidden h-7 w-px bg-[var(--border-color)] sm:block" />
          <Link to="/" className="icon-button hidden sm:grid" aria-label="Back to workflows"><ArrowLeft size={16} /></Link>
          <div className="min-w-0" title={doc.workflowId}><div className="flex items-center gap-2"><EditableTitle workflowId={doc.workflowId} title={doc.title} />{(!publication.has_published_version || doc.status !== 'ACTIVE') && <Status value={doc.status} />}{publication.has_published_version && <span className="status-pill border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-900 dark:bg-emerald-500/10 dark:text-emerald-300">Published v{publication.latest_version_no}</span>}{publication.has_unpublished_changes && publication.has_published_version && <span className="status-pill border-amber-200 bg-amber-50 text-amber-700 dark:border-amber-900 dark:bg-amber-500/10 dark:text-amber-300">Draft changes</span>}</div><p className="text-light mt-0.5 truncate text-[9px]">{doc.graph?.primary_doctype} workflow{publication.has_unpublished_changes ? ` · next version v${publication.next_version_no}` : publication.active_version_no ? ` · active version v${publication.active_version_no}` : ''}</p></div>
        </div>
        <div className="flex items-center gap-1"><DeskLink /><ThemeToggle /></div>
      </Header>
      <nav className="hide-scrollbar relative z-30 flex min-h-[52px] items-center gap-2 overflow-x-auto border-b border-[var(--border-color)] bg-white/50 dark:bg-[#18212b]/50 backdrop-blur-md px-3 shadow-[0_2px_8px_rgb(25_39_51_/_0.035)] sm:px-4">
        <div className="flex h-[52px] shrink-0 items-center gap-1">
          <button className="relative flex h-full items-center gap-2 px-3 text-[11px] font-bold text-brand-600 after:absolute after:inset-x-2 after:bottom-0 after:h-0.5 after:rounded-full after:bg-brand-500"><Layers3 size={14} />Build</button>
          {publication.has_published_version && <><Link className="btn-core btn-ghost" title={triggerType === 'trigger.manual' ? 'Enroll and view history' : 'Enrollment history'} to={`/${doc.workflowId}/runs`}><History size={14} /><span className="max-xl:hidden">{triggerType === 'trigger.manual' ? 'Enroll & history' : 'History'}</span></Link><Link className="btn-core btn-ghost" title="Workflow performance" to={`/${doc.workflowId}/performance`}><Gauge size={14} /><span className="max-xl:hidden">Performance</span></Link></>}
          <EditorMoreMenu />
        </div>
		<div className="ml-auto flex shrink-0 items-center gap-1.5">
		  <AiWorkflowAssistant />
		  <button className={secondary} aria-pressed={editor.catalogOpen} title="Open the action catalogue" onClick={() => actions.toggle('catalogOpen')}><Plus size={14} /><span className="max-xl:hidden">Add action</span></button>
          <button className="icon-button" disabled={!history.past.length} onClick={actions.undo} aria-label="Undo"><Undo2 size={15} /></button>
          <button className="icon-button" disabled={!history.future.length} onClick={actions.redo} aria-label="Redo"><Redo2 size={15} /></button>
          <span className="mx-1 h-5 w-px bg-[var(--border-color)]" />
          <span className={`mr-1 flex items-center gap-1.5 text-[10px] font-medium ${doc.dirty ? 'text-amber-600' : 'text-[var(--text-light)]'}`} title={`Draft revision ${doc.serverRevision}`}><CircleDot size={11} />{doc.saving ? 'Saving…' : doc.dirty ? 'Unsaved changes' : 'Saved'}</span>
          <button className={secondary} title="Persist this draft revision" onClick={() => void actions.save()} disabled={!doc.dirty}><Save size={14} /><span className="max-xl:hidden">Save</span></button>
          <button className={magic} title="Simulate selected nodes without changing live data" onClick={() => actions.toggle('simulationOpen', true)}><FlaskConical size={14} /><span className="max-xl:hidden">Test</span></button>
          {pausedWithoutChanges && canOperate && <button className={primary} disabled={resuming} title="Resume this workflow. Records waiting inside it continue from their current step." onClick={() => void resume()}><Play size={14} />{resuming ? 'Resuming…' : 'Resume workflow'}</button>}{resumeError && <span role="alert" className="text-[10px] text-red-600">{resumeError}</span>}{canPublish && !(pausedWithoutChanges && canOperate) && <button className={publishedAndCurrent ? secondary : primary} disabled={publishedAndCurrent} title={publishedAndCurrent ? 'The saved draft already matches the latest published version' : publication.state === 'READY_TO_ACTIVATE' ? `Review and activate published version ${publication.latest_version_no}` : `Review and publish this draft as version ${publication.next_version_no}`} onClick={() => actions.toggle('publishOpen', true)}>{publishedAndCurrent ? <CheckCircle2 size={14} /> : <Send size={14} />}{publishLabel}</button>}
        </div>
      </nav>
    </>
  )
}

function EditorPanels() {
  const canPublish = hasRole('Automation Publisher')
  const doc = useWorkflowDocument()
  const editor = useWorkflowEditor()
  const actions = useWorkflowActions()
  const [record, setRecord] = useState('')
  const [reenrollment, setReenrollment] = useState<'NEVER' | 'AFTER_COMPLETION' | 'ALWAYS'>('NEVER')
  const [policyFields, setPolicyFields] = useState<FieldCatalogItem[]>([])
  const [versions, setVersions] = useState<Array<{ name: string; version_no: number; published_at: string; published_by: string }>>([])
  const [leftVersion, setLeftVersion] = useState('')
  const [rightVersion, setRightVersion] = useState('DRAFT')
  const [versionDiff, setVersionDiff] = useState<{ nodes: { added: string[]; removed: string[]; changed: string[] }; edges: { added: string[]; removed: string[]; changed: string[] }; settings_changed: boolean }>()
  const [suppressions, setSuppressions] = useState<Array<{ name: string; title: string; reason?: string; enabled: number; condition_json: string }>>([])
  const [suppressionTitle, setSuppressionTitle] = useState('')
  const [suppressionCondition, setSuppressionCondition] = useState<ConditionExpression>()
  const [panelError, setPanelError] = useState('')
  const [panelBusy, setPanelBusy] = useState('')
  const [pauseCount, setPauseCount] = useState(0)
  // WF-12: records that already meet a condition trigger and can be enrolled on publish.
  const [existingMatches, setExistingMatches] = useState<{ supported: boolean; count: number; capped?: boolean } | null>(null)
  const [windowDefault, setWindowDefault] = useState<{ timezone: string; start_time: string; end_time: string; weekdays: number[] }>()
  const [liveOpen, setLiveOpen] = useState(false)
  const [liveConfirm, setLiveConfirm] = useState(false)
  const [liveEmail, setLiveEmail] = useState('')
  const [livePhone, setLivePhone] = useState('')
  const [preflight, setPreflight] = useState<RuntimePreflight>()
  useDialogA11y(editor.publishOpen, () => actions.toggle('publishOpen', false), 'Publish workflow')
  useDialogA11y(editor.policiesOpen, () => actions.toggle('policiesOpen', false), 'Workflow policies')
  useDialogA11y(editor.versionsOpen, () => actions.toggle('versionsOpen', false), 'Version comparison')
  useDialogA11y(doc.conflict, () => { void actions.resolveConflict('reload') }, 'Draft conflict')
  useEffect(() => {
    setReenrollment(doc.settings.reenrollment || 'NEVER')
  }, [doc.settings.reenrollment])
  useEffect(() => {
    if (!editor.policiesOpen || !doc.graph?.primary_doctype) return
    let active = true
    fetchFieldCatalog(doc.graph.primary_doctype, 'read', doc.workflowId).then((result) => {
      if (active) setPolicyFields(result.fields)
    }).catch((reason) => {
	  if (active) { setPolicyFields([]); setPanelError(reason instanceof Error ? reason.message : 'Unable to load policy fields') }
    })
    call<{ rows: Array<{ name: string; title: string; reason?: string; enabled: number; condition_json: string }> }>('list_suppressions', { workflow_id: doc.workflowId }).then((result) => {
      if (active) setSuppressions(result.rows)
    }).catch((reason) => { if (active) { setSuppressions([]); setPanelError(reason instanceof Error ? reason.message : 'Unable to load suppression rules') } })
    return () => { active = false }
  }, [doc.graph?.primary_doctype, doc.workflowId, editor.policiesOpen])
  useEffect(() => {
    if (!editor.versionsOpen) return
    call<{ rows: Array<{ name: string; version_no: number; published_at: string; published_by: string }> }>('get_versions', { workflow_id: doc.workflowId }).then((result) => {
      setVersions(result.rows)
      setLeftVersion((current) => current || result.rows[0]?.name || '')
    }).catch((reason) => { setVersions([]); setPanelError(reason instanceof Error ? reason.message : 'Unable to load versions') })
  }, [doc.workflowId, editor.versionsOpen])
  useEffect(() => {
    if (!editor.publishOpen) return
    let active = true
    setPanelError('')
    call<{ timezone: string; start_time: string; end_time: string; weekdays: number[] }>('marketing_window_default')
      .then((result) => { if (active) setWindowDefault(result) })
      .catch(() => { if (active) setWindowDefault(undefined) })
    call<{ count: number }>('pause_preview', { workflow_id: doc.workflowId })
      .then((result) => { if (active) setPauseCount(result.count || 0) })
      .catch(() => { if (active) setPauseCount(0) })
    setExistingMatches(null)
    call<{ supported: boolean; count: number; capped?: boolean }>('preview_existing_enrollment', { workflow_id: doc.workflowId })
      .then((result) => { if (active) setExistingMatches(result) })
      .catch(() => { if (active) setExistingMatches(null) })
    call<RuntimePreflight>('runtime_preflight', { workflow_id: doc.workflowId })
      .then((result) => { if (active) setPreflight(result) })
      .catch((reason) => { if (active) { setPreflight(undefined); setPanelError(reason instanceof Error ? reason.message : 'Runtime preflight failed') } })
    return () => { active = false }
  }, [doc.workflowId, editor.publishOpen])
  const compareSelectedVersions = async () => {
    if (!leftVersion) return
    try { setVersionDiff(await call('compare_versions', { workflow_id: doc.workflowId, left_version: leftVersion, right_version: rightVersion })) }
    catch (reason) { setVersionDiff(undefined); setPanelError(reason instanceof Error ? reason.message : 'Unable to compare versions') }
  }
  const restoreSelectedVersion = async () => {
    if (!leftVersion || panelBusy) return
    setPanelBusy('restore')
    setPanelError('')
    try {
      const revision = await actions.save()
      if (revision < 0) return
      await call('restore_version', mutationEnvelope(doc.workflowId, { version_id: leftVersion }, revision), true)
      await actions.reload()
      actions.toggle('versionsOpen', false)
    } catch (reason) {
      setPanelError(reason instanceof Error ? reason.message : 'Unable to restore this version')
    } finally {
      setPanelBusy('')
    }
  }
  const publishNow = async () => {
    if (panelBusy) return
    setPanelBusy('publish')
    setPanelError('')
    try {
	  const revision = await actions.save()
	  if (revision < 0) return
	  const latestPreflight = await call<RuntimePreflight>('runtime_preflight', { workflow_id: doc.workflowId })
	  setPreflight(latestPreflight)
      await actions.publish(true, reenrollment)
	} catch (reason) {
	  setPanelError(reason instanceof Error ? reason.message : 'Unable to complete publish preflight')
    } finally {
      setPanelBusy('')
    }
  }
  const updatePolicyCondition = (key: 'goal_condition' | 'eligibility_condition', value: ConditionExpression | null) => {
    actions.updateSettings({ ...doc.settings, [key]: value })
  }
  const saveSuppression = async () => {
    if (!suppressionTitle || !suppressionCondition) return
    if (!canPublish) { setPanelError(PUBLISHER_ONLY); return }
	setPanelBusy('suppression-save')
	setPanelError('')
	try {
	  await call('save_suppression', mutationEnvelope(doc.workflowId, { rule: { title: suppressionTitle, enabled: 1, priority: 100, condition: suppressionCondition } }), true)
	  setSuppressionTitle('')
	  setSuppressionCondition(undefined)
	  const result = await call<{ rows: Array<{ name: string; title: string; reason?: string; enabled: number; condition_json: string }> }>('list_suppressions', { workflow_id: doc.workflowId })
	  setSuppressions(result.rows)
	} catch (reason) {
	  setPanelError(reason instanceof Error ? reason.message : 'Unable to save suppression rule')
	} finally {
	  setPanelBusy('')
	}
  }
  const deleteSuppression = async (ruleId: string) => {
    if (!canPublish) { setPanelError(PUBLISHER_ONLY); return }
	if (panelBusy) return
	setPanelBusy(`suppression-delete:${ruleId}`)
	setPanelError('')
	try {
	  await call('delete_suppression', { workflow_id: doc.workflowId, rule_id: ruleId }, true)
	  setSuppressions((current) => current.filter((row) => row.name !== ruleId))
	} catch (reason) {
	  setPanelError(reason instanceof Error ? reason.message : 'Unable to delete suppression rule')
	} finally {
	  setPanelBusy('')
	}
  }
  const loadRecords = useCallback((search: string): Promise<ComboboxOption[]> => {
    if (!doc.graph?.primary_doctype) return Promise.resolve([])
    return searchLink(doc.graph.primary_doctype, search).then((rows) => rows.map((row) => ({ value: row.value, label: row.label || row.value, description: row.description })))
  }, [doc.graph?.primary_doctype])
  return (
    <>
	  {editor.notice && <div className="fixed left-1/2 top-20 z-[69] flex max-w-lg -translate-x-1/2 items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-800 shadow-lg dark:border-amber-900 dark:bg-amber-950 dark:text-amber-200" role="status" data-testid="workflow-notice"><AlertTriangle className="mt-0.5 shrink-0" size={14} /><span className="min-w-0 flex-1">{editor.notice}</span><button type="button" className="icon-button !size-5" aria-label="Dismiss message" onClick={() => actions.dismissNotice()}><X size={12} /></button></div>}
	  {panelError && <div className="fixed left-1/2 top-20 z-[70] flex max-w-lg -translate-x-1/2 items-start gap-2 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700 shadow-lg dark:border-red-900 dark:bg-red-950" role="alert"><AlertTriangle className="mt-0.5 shrink-0" size={14} /><span className="min-w-0 flex-1">{panelError}</span><button type="button" className="icon-button !size-6 shrink-0" onClick={() => setPanelError('')} aria-label="Dismiss error"><X size={13} /></button></div>}
      {editor.validationOpen && (
        <aside className="surface absolute bottom-4 left-4 right-4 z-30 max-h-[420px] overflow-hidden rounded-xl md:left-[296px] md:right-auto md:w-[430px]">
          <div className="flex items-start justify-between border-b border-[var(--border-color)] px-4 py-3"><div><div className="flex items-center gap-2"><span className="grid size-7 place-items-center rounded-lg bg-brand-50 text-brand-600 dark:bg-brand-500/10"><FileCheck2 size={14} /></span><h2 className="text-heading text-xs font-bold">Workflow check</h2></div><p className="text-muted ml-9 mt-0.5 text-[10px]">Publish readiness and configuration issues</p></div><button className="icon-button !size-7" onClick={() => actions.toggle('validationOpen', false)} aria-label="Close workflow check"><X size={15} /></button></div>
          <div className="max-h-72 overflow-y-auto p-3">{doc.validation.length ? <ul className="space-y-2">{doc.validation.map((issue, index) => <li className="rounded-lg border border-red-200 bg-red-50 p-3 text-[11px] leading-4 text-red-700 dark:border-red-900 dark:bg-red-500/10 dark:text-red-300" key={index}><strong>{issue.code}</strong><span className="mx-1">·</span>{issue.message}{issue.node_id && <button className="ml-2 font-bold underline" onClick={() => actions.select(issue.node_id)}>Open step</button>}</li>)}</ul> : <p className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-[11px] text-emerald-700 dark:border-emerald-900 dark:bg-emerald-500/10 dark:text-emerald-300"><CheckCircle2 size={15} />Everything looks ready.</p>}</div>
          <div className="border-t border-[var(--border-color)] p-3"><button className={`${secondary} w-full`} onClick={() => void actions.validate()}><FileCheck2 size={14} />Check saved draft again</button></div>
        </aside>
      )}
      {editor.simulationOpen && (
        <aside className="surface absolute bottom-4 left-4 right-4 top-[126px] z-40 flex flex-col overflow-hidden rounded-xl md:left-auto md:right-[356px] md:w-[410px]">
          <div className="relative overflow-hidden border-b border-[var(--border-color)] px-5 py-4"><div className="absolute right-0 top-0 size-28 rounded-full bg-magic-500/10 blur-2xl" /><div className="relative flex justify-between"><div><div className="flex items-center gap-2 text-[10px] font-bold uppercase tracking-[0.12em] text-magic-600"><Sparkles size={12} />Safe simulation</div><h2 className="text-heading mt-1 text-base font-bold">Test this workflow</h2><p className="text-muted mt-1 text-[10px]">See the predicted path without changing data.</p></div><button className="icon-button" onClick={() => actions.toggle('simulationOpen', false)} aria-label="Close simulation"><X size={17} /></button></div></div>
          <div className="border-b border-[var(--border-color)] p-4"><label className="text-heading text-[11px] font-semibold">{doc.graph?.primary_doctype} record</label><div className="mt-1.5 grid grid-cols-[minmax(0,1fr)_auto] gap-2"><AsyncCombobox ariaLabel={`${doc.graph?.primary_doctype} record`} value={record} onChange={setRecord} loadOptions={loadRecords} placeholder={`Search ${doc.graph?.primary_doctype || 'record'}…`} /><button className={magic} disabled={!record} onClick={() => void actions.simulate(record)}><Play size={14} />Run test</button>{editor.selectedNodeId && <button className={secondary} disabled={!record} onClick={() => void actions.testNode(record)}><FlaskConical size={14} />Test selected</button>}</div></div>
          <div className="border-b border-[var(--border-color)] p-4">
            <button type="button" className="text-heading text-[11px] font-semibold underline" aria-expanded={liveOpen} onClick={() => setLiveOpen(!liveOpen)}>{liveOpen ? 'Hide test with real sends' : 'Test with real sends to me'}</button>
            {liveOpen && <div className="mt-2 space-y-2" data-testid="live-test">
              <p className="text-muted text-[10px] leading-4">Email, SMS and notifications really go out, but only to the address and number below, marked [TEST]. Asana tasks are really created. Record changes are simulated and waits are skipped.</p>
              <input className={field} type="email" aria-label="Test email address" placeholder="Your email (default: your account)" value={liveEmail} onChange={(event) => setLiveEmail(event.target.value)} />
              <input className={field} type="tel" aria-label="Test phone number" placeholder="Your phone number (for SMS steps)" value={livePhone} onChange={(event) => setLivePhone(event.target.value)} />
              <label className="flex items-start gap-2 text-[10px] leading-4"><input type="checkbox" checked={liveConfirm} onChange={(event) => setLiveConfirm(event.target.checked)} />I understand this really sends messages and creates Asana tasks.</label>
              <button className={magic} disabled={!record || !liveConfirm} onClick={() => void actions.liveTest(record, { test_email: liveEmail.trim(), test_phone: livePhone.trim() })}><Play size={14} />Run real test</button>
            </div>}
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto p-4"><SimulationOutcome result={editor.simulation} onSelectNode={actions.select} /></div>
        </aside>
      )}
      {editor.publishOpen && (
        <div className="dialog-backdrop fixed inset-0 z-50 grid place-items-center p-4" role="dialog" aria-modal="true" aria-labelledby="publish-workflow-title" onClick={(e) => { if (e.target === e.currentTarget) actions.toggle('publishOpen', false) }}><div className="dialog-card w-full max-w-lg overflow-hidden rounded-2xl"><div className="hero-glow relative border-b border-[var(--border-color)] px-5 py-5 sm:px-6"><button className="icon-button absolute right-4 top-4" aria-label="Close publish dialog" onClick={() => actions.toggle('publishOpen', false)}><X size={17} /></button><span className="grid size-10 place-items-center rounded-xl bg-brand-50 text-brand-600 dark:bg-brand-500/10"><Send size={18} /></span><h2 id="publish-workflow-title" className="text-heading mt-4 text-xl font-bold tracking-tight">Review changes and publish v{doc.publication.next_version_no}</h2><p className="text-muted mt-1.5 text-xs leading-5">Publishing saves this version so it can no longer change. It goes live at once if the system is healthy. Records already inside continue where they are.</p></div><div className="space-y-3 p-5 sm:p-6"><div className="grid grid-cols-1 gap-3 sm:grid-cols-3"><div className="rounded-lg border border-[var(--border-color)] bg-[var(--subtle-fg)] p-3"><p className="text-light text-[9px] font-bold uppercase tracking-wider">New version</p><p className="text-heading mt-1 text-xs font-bold">v{doc.publication.next_version_no}</p></div><div className="rounded-lg border border-[var(--border-color)] bg-[var(--subtle-fg)] p-3"><p className="text-light text-[9px] font-bold uppercase tracking-wider">Business object</p><p className="text-heading mt-1 text-xs font-bold">{doc.graph?.primary_doctype}</p></div><div className="rounded-lg border border-[var(--border-color)] bg-[var(--subtle-fg)] p-3"><p className="text-light text-[9px] font-bold uppercase tracking-wider">Record values</p><p className="text-heading mt-1 text-xs font-bold">{doc.settings.read_mode === 'ENROLLMENT_SNAPSHOT' ? 'As at entry' : 'Always current'}</p></div></div><label className="text-heading block text-xs font-semibold">Re-enrollment policy<select className={`${field} mt-1.5`} value={reenrollment} onChange={(event) => { const value = event.target.value as typeof reenrollment; setReenrollment(value); actions.updateSettings({ ...doc.settings, reenrollment: value }) }}><option value="NEVER">Only once per workflow and record</option><option value="AFTER_COMPLETION">Again after the previous run finishes</option><option value="ALWAYS">Every distinct matching event</option></select><span className="text-muted mt-1 block text-[10px] font-normal">The same event never enters a record twice.</span></label>{existingMatches?.supported && <label className="flex items-start gap-3 rounded-lg border border-[var(--border-color)] bg-[var(--subtle-fg)] p-3" data-testid="publish-enroll-existing"><input className="mt-0.5" type="checkbox" checked={Boolean(doc.settings.enroll_existing_on_publish)} onChange={(event) => actions.updateSettings({ ...doc.settings, enroll_existing_on_publish: event.target.checked })} /><span><strong className="text-heading block text-[11px]">Enrol records that already meet the trigger</strong><span className="text-muted mt-0.5 block text-[10px] leading-4">{existingMatches.count === 0 ? 'No existing record meets the trigger right now.' : `${existingMatches.count.toLocaleString()}${existingMatches.capped ? '+' : ''} existing record${existingMatches.count === 1 ? '' : 's'} meet${existingMatches.count === 1 ? 's' : ''} the trigger and ${doc.settings.enroll_existing_on_publish ? 'will be enrolled right after publishing' : 'would be enrolled if you tick this'}.`} Without this, only records that change after publishing are enrolled. Eligibility and suppression rules still apply.</span></span></label>}{pauseCount > 0 && <p className="flex gap-2 rounded-lg border border-blue-200 bg-blue-50 p-3 text-[11px] leading-4 text-blue-700 dark:border-blue-900 dark:bg-blue-500/10 dark:text-blue-300" data-testid="publish-continue-note"><ShieldCheck className="shrink-0" size={15} />{pauseCount} record{pauseCount === 1 ? ' is' : 's are'} waiting inside this workflow. They continue from their current step on the new version. A record whose current step was removed starts again from the beginning.</p>}{preflight && <div className="rounded-lg border border-[var(--border-color)] bg-[var(--subtle-fg)] p-3"><div className="flex items-center justify-between"><div className="flex items-center gap-1.5"><strong className="text-heading text-[11px]">System check before publishing</strong><HelpTooltip label="System check" content="Checks the saved draft, the user the workflow runs as, the background workers, recent failures and the e-mail, SMS and webhook setup. If something is wrong, the version is saved but not switched on." /></div><Status value={preflight.ready ? 'READY' : 'ATTENTION'} /></div><p className="text-muted mt-1 text-[10px]">{preflight.workers} worker{preflight.workers === 1 ? '' : 's'} detected{!preflight.ready ? ' · publication will be held for later activation' : ''}</p>{preflight.issues.length > 0 && <ul className="mt-2 space-y-1 text-[10px] text-amber-700 dark:text-amber-300">{preflight.issues.map((issue) => <li key={issue.code}><strong>{issue.code}:</strong> {issue.message}</li>)}</ul>}<div className="mt-2 grid grid-cols-3 gap-1.5">{(['email', 'sms', 'webhook'] as const).map((transport) => <div className="rounded-md border border-[var(--border-color)] bg-white/50 p-2 text-center dark:bg-white/5" title={preflight.transports[transport].message} key={transport}><span className="text-light block text-[8px] font-bold uppercase">{transport}</span><span className={`mt-0.5 block text-[9px] font-semibold ${preflight.transports[transport].configured ? 'text-emerald-600' : 'text-amber-600'}`}>{preflight.transports[transport].configured ? 'Configured' : 'Not configured'}</span></div>)}</div></div>}{doc.validation.length > 0 && doc.validationFresh ? <p className="flex gap-2 rounded-lg border border-amber-200 bg-amber-50 p-3 text-[11px] leading-4 text-amber-800 dark:border-amber-900 dark:bg-amber-500/10 dark:text-amber-300"><AlertTriangle className="shrink-0" size={15} />Current check issues must be resolved. The saved revision will be checked again when you publish.</p> : <p className="flex gap-2 rounded-lg border border-blue-200 bg-blue-50 p-3 text-[11px] text-blue-700 dark:border-blue-900 dark:bg-blue-500/10 dark:text-blue-300"><ShieldCheck size={15} />Save and Check run automatically against the exact revision before publication.</p>}<div className="flex justify-end gap-2 pt-2"><button className={secondary} onClick={() => actions.toggle('publishOpen', false)}>Keep editing</button><button className={primary} disabled={Boolean(panelBusy) || (!doc.publication.has_unpublished_changes && doc.publication.state !== 'READY_TO_ACTIVATE')} onClick={() => void publishNow()}>{panelBusy === 'publish' ? <LoaderCircle className="animate-spin" size={14} /> : <Send size={14} />}{preflight?.ready ? `Save, check & publish v${doc.publication.next_version_no}` : `Force publish v${doc.publication.next_version_no} (ignore warnings)`}</button></div></div></div></div>
      )}
      {editor.policiesOpen && (
        <div className="dialog-backdrop fixed inset-0 z-50 grid place-items-center p-4" onClick={(e) => { if (e.target === e.currentTarget) actions.toggle('policiesOpen', false) }}><div className="dialog-card flex max-h-[92vh] w-full max-w-5xl flex-col overflow-hidden rounded-2xl"><div className="hero-glow shrink-0 flex items-start justify-between border-b border-[var(--border-color)] px-5 py-5 sm:px-6"><div><div className="flex items-center gap-2 text-[10px] font-bold uppercase tracking-[0.12em] text-brand-600"><Settings2 size={13} />Workflow settings</div><h2 className="text-heading mt-1 text-xl font-bold">Who can enter, when actions run, and when records leave</h2><p className="text-muted mt-1 text-xs">These settings apply to the next published version. Exclusion rules are checked every time a record would enter.</p></div><button className="icon-button" onClick={() => actions.toggle('policiesOpen', false)}><X size={17} /></button></div><div className="min-h-0 flex-1 overflow-y-auto p-5 sm:p-6"><div className="grid gap-5 lg:grid-cols-2"><section className="rounded-xl border border-[var(--border-color)] bg-white/60 dark:bg-white/5 backdrop-blur-md p-4"><h3 className="text-heading text-sm font-bold">Which record values steps use</h3><p className="text-muted mt-1 text-[10px] leading-4">Steps can use the current values of the record, or the values it had when it entered the workflow.</p><select className={`${field} mt-4`} value={doc.settings.read_mode || 'CURRENT'} onChange={(event) => actions.updateSettings({ ...doc.settings, read_mode: event.target.value as 'CURRENT' | 'ENROLLMENT_SNAPSHOT' })}><option value="CURRENT">Current values at every step</option><option value="ENROLLMENT_SNAPSHOT">Values from when the record entered</option></select><label className="mt-4 flex items-start gap-3 rounded-lg border border-[var(--border-color)] bg-[var(--subtle-fg)] p-3"><input className="mt-0.5" type="checkbox" checked={Boolean(doc.settings.unenroll_when_ineligible)} onChange={(event) => actions.updateSettings({ ...doc.settings, unenroll_when_ineligible: event.target.checked })} /><span><strong className="text-heading block text-[11px]">Stop when no longer eligible</strong><span className="text-muted mt-0.5 block text-[10px] leading-4">Before each step, check again that the record still meets the entry rules. If not, it leaves the workflow.</span></span></label><label className="mt-4 flex items-start gap-3 rounded-lg border border-[var(--border-color)] bg-[var(--subtle-fg)] p-3"><input className="mt-0.5" type="checkbox" checked={Boolean(doc.settings.allow_manual_enrollment)} onChange={(event) => actions.updateSettings({ ...doc.settings, allow_manual_enrollment: event.target.checked })} /><span><strong className="text-heading block text-[11px]">Allow manual start</strong><span className="text-muted mt-0.5 block text-[10px] leading-4">Operators can also enroll records by hand, in addition to the automatic triggers above.</span></span></label></section><section className="rounded-xl border border-[var(--border-color)] bg-white/60 dark:bg-white/5 backdrop-blur-md p-4"><div className="flex items-start justify-between"><div><h3 className="text-heading text-sm font-bold">Goal condition</h3><p className="text-muted mt-1 text-[10px] leading-4">Records that already meet the goal do not enter. A record inside the workflow leaves as soon as it meets the goal.</p></div>{doc.settings.goal_condition && <button className={ghost} onClick={() => updatePolicyCondition('goal_condition', null)}>Clear</button>}</div><div className="mt-4"><PolicyConditionEditor value={doc.settings.goal_condition} fields={policyFields} primaryDoctype={doc.graph?.primary_doctype} onChange={(value) => updatePolicyCondition('goal_condition', value)} /></div></section><section className="rounded-xl border border-[var(--border-color)] bg-white/60 dark:bg-white/5 backdrop-blur-md p-4 lg:col-span-2"><div className="flex items-start justify-between gap-4"><div><h3 className="text-heading text-sm font-bold">Action execution window</h3><p className="text-muted mt-1 text-[10px] leading-4">Keep customer-facing and operational actions inside selected local hours. Branches and delay calculations still run immediately.</p></div><label className="flex items-center gap-2 text-[10px] font-bold"><input type="checkbox" checked={Boolean(doc.settings.execution_window?.enabled)} onChange={(event) => actions.updateSettings({ ...doc.settings, execution_window: event.target.checked ? (doc.settings.execution_window || { enabled: true, timezone: windowDefault?.timezone || 'Europe/Zurich', start_time: windowDefault?.start_time || '09:00', end_time: windowDefault?.end_time || '17:00', weekdays: windowDefault?.weekdays || [0, 1, 2, 3, 4], calendar: '' }) : undefined })} />Enabled</label></div>{doc.settings.execution_window?.enabled && <div className="mt-4 grid gap-3 sm:grid-cols-2"><label className="text-heading text-[10px] font-semibold">Timezone<input className={`${field} mt-1.5`} value={doc.settings.execution_window.timezone || 'UTC'} onChange={(event) => actions.updateSettings({ ...doc.settings, execution_window: { ...doc.settings.execution_window!, timezone: event.target.value } })} placeholder="Europe/Berlin" /></label><label className="text-heading text-[10px] font-semibold">Holiday List (optional)<input className={`${field} mt-1.5`} value={doc.settings.execution_window.calendar || ''} onChange={(event) => actions.updateSettings({ ...doc.settings, execution_window: { ...doc.settings.execution_window!, calendar: event.target.value } })} placeholder="Company Holidays" /></label><label className="text-heading text-[10px] font-semibold">Starts<input type="time" className={`${field} mt-1.5`} value={doc.settings.execution_window.start_time || '09:00'} onChange={(event) => actions.updateSettings({ ...doc.settings, execution_window: { ...doc.settings.execution_window!, start_time: event.target.value } })} /></label><label className="text-heading text-[10px] font-semibold">Ends<input type="time" className={`${field} mt-1.5`} value={doc.settings.execution_window.end_time || '17:00'} onChange={(event) => actions.updateSettings({ ...doc.settings, execution_window: { ...doc.settings.execution_window!, end_time: event.target.value } })} /></label><div className="sm:col-span-2"><span className="text-heading block text-[10px] font-semibold">Allowed days</span><div className="mt-1.5 grid grid-cols-7 gap-1.5">{['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map((label, day) => { const selected = (doc.settings.execution_window?.weekdays || [0, 1, 2, 3, 4]).includes(day); return <label className={`cursor-pointer rounded-lg border px-2 py-2 text-center text-[9px] font-bold ${selected ? 'border-brand-300 bg-brand-50 text-brand-700 dark:bg-brand-500/10' : 'border-[var(--border-color)] text-[var(--text-muted)]'}`} key={label}><input type="checkbox" className="sr-only" checked={selected} onChange={() => { const days = new Set(doc.settings.execution_window?.weekdays || [0, 1, 2, 3, 4]); if (selected) days.delete(day); else days.add(day); actions.updateSettings({ ...doc.settings, execution_window: { ...doc.settings.execution_window!, weekdays: [...days].sort() } }) }} />{label}</label> })}</div></div><p className="text-muted text-[9.5px] leading-4 sm:col-span-2">Actions outside this window use a durable timer and resume at the next valid opening. If Ends is earlier than Starts, the window runs past midnight. ERPNext Holiday List dates are skipped. New workflows start from the shared default sending window{windowDefault ? ` (${windowDefault.start_time} to ${windowDefault.end_time}, ${windowDefault.timezone})` : ''}.</p></div>}</section><section className="rounded-xl border border-[var(--border-color)] bg-white/60 dark:bg-white/5 backdrop-blur-md p-4 lg:col-span-2" data-testid="exit-conditions"><h3 className="text-heading text-sm font-bold">Leave the workflow automatically</h3><p className="text-muted mt-1 text-[10px] leading-4">A record leaves when it unsubscribes from one of these mailing types, or when it is no longer in one of these segments. Leave a list empty to turn that rule off.</p><div className="mt-4 grid gap-3 sm:grid-cols-2"><div><span className="text-heading block text-[10px] font-semibold">Unsubscribes from mailing type</span><div className="mt-1.5"><MultiValueInput ariaLabel="Mailing types that end the workflow" values={doc.settings.exit_on_unsubscribe || []} onChange={(values) => actions.updateSettings({ ...doc.settings, exit_on_unsubscribe: values })} loadOptions={(search) => searchLink('Subscription Topic', search, { filters: { disabled: 0, category: 'Mailing Type' }, pageLength: 20 }).then((rows) => rows.map((row) => ({ value: row.value, label: row.label || row.value, description: row.description })))} placeholder="Add a mailing type…" /></div></div><div><span className="text-heading block text-[10px] font-semibold">Leaves segment</span><div className="mt-1.5"><MultiValueInput ariaLabel="Segments that end the workflow when left" values={doc.settings.exit_when_leaves_segment || []} onChange={(values) => actions.updateSettings({ ...doc.settings, exit_when_leaves_segment: values })} loadOptions={(search) => searchLink('Reach Segment', search, { pageLength: 20 }).then((rows) => rows.map((row) => ({ value: row.value, label: row.label || row.value, description: row.description })))} placeholder="Add a segment…" /></div></div><div className="sm:col-span-2"><span className="text-heading block text-[10px] font-semibold">Goal events <span className="text-muted font-normal">(the record leaves as soon as one happens, at any step)</span></span><div className="mt-1.5"><MultiValueInput ariaLabel="Events that reach the workflow goal" values={doc.settings.goal_events || []} onChange={(values) => actions.updateSettings({ ...doc.settings, goal_events: values })} labelFor={(value) => GOAL_EVENT_OPTIONS.find((option) => option.value === value)?.label || value} loadOptions={async (search) => GOAL_EVENT_OPTIONS.filter((option) => !search || option.label.toLowerCase().includes(search.toLowerCase()))} placeholder="Add a goal event…" /></div></div></div></section><section className="rounded-xl border border-[var(--border-color)] bg-white/60 dark:bg-white/5 backdrop-blur-md p-4 lg:col-span-2"><div className="flex items-start justify-between"><div><h3 className="text-heading text-sm font-bold">Who may enter</h3><p className="text-muted mt-1 text-[10px] leading-4">Optional. Leave empty to use the trigger filters.</p></div>{doc.settings.eligibility_condition && <button className={ghost} onClick={() => updatePolicyCondition('eligibility_condition', null)}>Use trigger</button>}</div><div className="mt-4"><PolicyConditionEditor value={doc.settings.eligibility_condition} fields={policyFields} primaryDoctype={doc.graph?.primary_doctype} onChange={(value) => updatePolicyCondition('eligibility_condition', value)} /></div></section><section className="rounded-xl border border-[var(--border-color)] bg-white/60 dark:bg-white/5 backdrop-blur-md p-4 lg:col-span-2"><div className="flex items-start justify-between gap-4"><div><h3 className="text-heading text-sm font-bold">Exclusion rules</h3><p className="text-muted mt-1 text-[10px] leading-4">Records that match a rule never enter this workflow. The reason is kept in the enrolment history.</p></div><span className="status-pill border-[var(--border-color)] bg-[var(--subtle-fg)] text-[var(--text-muted)]">{suppressions.length} rules</span></div>{suppressions.length > 0 && <div className="mt-3 grid gap-2">{suppressions.map((row) => <div className="flex items-center justify-between rounded-lg border border-[var(--border-color)] bg-[var(--subtle-fg)] p-3" key={row.name}><div><strong className="text-heading block text-[11px]">{row.title}</strong><span className="text-light text-[9px]">{row.name} · {row.enabled ? 'Enabled' : 'Disabled'}</span></div>{hasRole('Automation Publisher') && <button className="icon-button hover:!text-red-600" disabled={Boolean(panelBusy)} onClick={() => void deleteSuppression(row.name)} aria-label={`Delete ${row.title}`}><Trash2 size={13} /></button>}</div>)}</div>}{hasRole('Automation Publisher') && <div className="mt-4 rounded-xl border border-dashed border-[var(--border-color)] p-4"><input className={field} placeholder="Rule name, e.g. Exclude archived leads" value={suppressionTitle} onChange={(event) => setSuppressionTitle(event.target.value)} /><div className="mt-3"><PolicyConditionEditor value={suppressionCondition} fields={policyFields} primaryDoctype={doc.graph?.primary_doctype} onChange={setSuppressionCondition} /></div><button className={`${primary} mt-3`} disabled={!suppressionTitle || !suppressionCondition || Boolean(panelBusy)} onClick={() => void saveSuppression()}>{panelBusy === 'suppression-save' ? <LoaderCircle className="animate-spin" size={13} /> : <Plus size={13} />}Add suppression rule</button></div>}</section></div></div><div className="flex items-center justify-between border-t border-[var(--border-color)] px-5 py-4 sm:px-6"><p className="text-muted text-[10px]">Settings are checked when you save and publish.</p><button className={primary} onClick={() => actions.toggle('policiesOpen', false)}>Done</button></div></div></div>
      )}
      {editor.versionsOpen && (
        <div className="dialog-backdrop fixed inset-0 z-50 grid place-items-center p-4" onClick={(e) => { if (e.target === e.currentTarget) actions.toggle('versionsOpen', false) }}><div className="dialog-card w-full max-w-3xl overflow-hidden rounded-2xl"><div className="hero-glow flex items-start justify-between border-b border-[var(--border-color)] px-5 py-5 sm:px-6"><div><div className="flex items-center gap-2 text-[10px] font-bold uppercase tracking-[0.12em] text-magic-600"><GitCompareArrows size={13} />Immutable history</div><h2 className="text-heading mt-1 text-xl font-bold">Visual version diff</h2><p className="text-muted mt-1 text-xs">Compare stable node, edge, and policy identities without changing either version.</p></div><button className="icon-button" onClick={() => actions.toggle('versionsOpen', false)}><X size={17} /></button></div><div className="p-5 sm:p-6"><div className="grid gap-3 sm:grid-cols-[1fr_1fr_auto]"><label className="text-heading text-[10px] font-semibold">From<select className={`${field} mt-1.5`} value={leftVersion} onChange={(event) => setLeftVersion(event.target.value)}><option value="">Choose version</option>{versions.map((version) => <option value={version.name} key={version.name}>v{version.version_no} · {version.name}</option>)}</select></label><label className="text-heading text-[10px] font-semibold">To<select className={`${field} mt-1.5`} value={rightVersion} onChange={(event) => setRightVersion(event.target.value)}><option value="DRAFT">Current draft</option>{versions.map((version) => <option value={version.name} key={version.name}>v{version.version_no} · {version.name}</option>)}</select></label><button className={`${primary} self-end`} disabled={!leftVersion || leftVersion === rightVersion} onClick={() => void compareSelectedVersions()}><GitCompareArrows size={13} />Compare</button><button className={`${secondary} self-end`} disabled={!leftVersion || Boolean(panelBusy)} onClick={() => void restoreSelectedVersion()}>{panelBusy === 'restore' ? <LoaderCircle className="animate-spin" size={13} /> : <History size={13} />}Restore to draft</button></div>{versionDiff ? <div className="mt-5 grid gap-3 sm:grid-cols-3">{(['added', 'removed', 'changed'] as const).map((kind) => <div className="rounded-xl border border-[var(--border-color)] bg-[var(--subtle-fg)] p-4" key={kind}><p className="text-light text-[9px] font-bold uppercase tracking-wider">{kind}</p><strong className="text-heading mt-2 block text-2xl">{versionDiff.nodes[kind].length + versionDiff.edges[kind].length}</strong><p className="text-muted mt-1 text-[10px]">{versionDiff.nodes[kind].length} nodes · {versionDiff.edges[kind].length} edges</p></div>)}<div className="rounded-xl border border-[var(--border-color)] bg-white/60 dark:bg-white/5 backdrop-blur-md p-4 sm:col-span-3"><div className="flex items-center justify-between"><strong className="text-heading text-xs">Published policies</strong><Status value={versionDiff.settings_changed ? 'CHANGED' : 'UNCHANGED'} /></div>{(['added', 'removed', 'changed'] as const).map((kind) => versionDiff.nodes[kind].length ? <p className="text-muted mt-2 text-[10px]" key={kind}><strong className="text-heading capitalize">{kind}:</strong> {versionDiff.nodes[kind].join(', ')}</p> : null)}</div></div> : <div className="mt-8 rounded-xl border border-dashed border-[var(--border-color)] p-10 text-center"><History className="text-light mx-auto" size={22} /><p className="text-heading mt-3 text-xs font-bold">Choose two revisions to inspect</p><p className="text-muted mt-1 text-[10px]">The server compares canonical immutable graphs and settings.</p></div>}</div></div></div>
      )}
      {doc.conflict && (
        <div className="dialog-backdrop fixed inset-0 z-[60] grid place-items-center p-4"><div className="dialog-card relative w-full max-w-lg rounded-2xl p-5 sm:p-6"><button className="icon-button absolute right-4 top-4" onClick={() => void actions.resolveConflict('reload')}><X size={17} /></button><span className="grid size-10 place-items-center rounded-xl bg-amber-50 text-amber-600 dark:bg-amber-500/10"><AlertTriangle size={19} /></span><h2 className="text-heading mt-4 text-xl font-bold">This draft changed elsewhere</h2><p className="text-muted mt-2 text-xs leading-5">Editing is locked to protect both versions. Download your local graph or reload the authoritative server revision.</p><div className="mt-6 flex justify-end gap-2"><button className={secondary} onClick={() => void actions.resolveConflict('download')}>Download local JSON</button><button className={primary} onClick={() => void actions.resolveConflict('reload')}>Reload server</button></div></div></div>
      )}
    </>
  )
}

function Editor() {
  const doc = useWorkflowDocument()
	const editor = useWorkflowEditor()
  const actions = useWorkflowActions()
  const [inspectorMaximum, setInspectorMaximum] = useState(availableInspectorWidth)
  const [inspectorWidth, setInspectorWidth] = useState(storedInspectorWidth)
  const regularInspectorWidth = useRef(INSPECTOR_DEFAULT_WIDTH)
  const primaryDoctypeIssue = doc.validation.find((issue) => issue.code === 'PRIMARY_DOCTYPE_UNAVAILABLE' || issue.code === 'DOCTYPE_MISMATCH')
  const updateInspectorWidth = useCallback((nextWidth: number) => {
    const width = clampInspectorWidth(nextWidth, availableInspectorWidth())
    setInspectorWidth(width)
    window.localStorage.setItem(INSPECTOR_WIDTH_STORAGE_KEY, String(width))
  }, [])
  useEffect(() => {
    const fitInspectorToViewport = () => {
      const maximum = availableInspectorWidth()
      setInspectorMaximum(maximum)
      setInspectorWidth((current) => Math.min(current, maximum))
    }
    window.addEventListener('resize', fitInspectorToViewport)
    return () => window.removeEventListener('resize', fitInspectorToViewport)
  }, [])
  const inspectorExpanded = inspectorWidth > INSPECTOR_DEFAULT_WIDTH + 24
  const toggleInspectorWidth = useCallback(() => {
    if (inspectorExpanded) {
      updateInspectorWidth(regularInspectorWidth.current)
      return
    }
    regularInspectorWidth.current = inspectorWidth
    updateInspectorWidth(Math.min(INSPECTOR_EXPANDED_WIDTH, availableInspectorWidth()))
  }, [inspectorExpanded, inspectorWidth, updateInspectorWidth])
  if (doc.loading) return <div className="app-shell grid h-screen place-items-center"><div className="text-center"><span className="magic-orb mx-auto"><LoaderCircle className="animate-spin" size={20} /></span><p className="text-muted mt-3 text-xs">Opening workflow canvas…</p></div></div>
  if (!doc.graph) return <div className="app-shell grid h-screen place-items-center p-6"><div className="surface max-w-md rounded-2xl p-7 text-center"><span className="mx-auto grid size-11 place-items-center rounded-xl bg-red-50 text-red-600 dark:bg-red-500/10"><AlertTriangle size={20} /></span><h1 className="text-heading mt-4 text-lg font-bold">Unable to open this workflow</h1><p className="text-muted mt-2 text-xs leading-5">{doc.error || 'The workflow draft could not be loaded.'}</p><div className="mt-5 flex justify-center gap-2"><Link className={secondary} to="/"><ArrowLeft size={14} />All workflows</Link><button className={primary} onClick={() => void actions.reload()}><Play size={14} />Try again</button></div></div></div>
  const editorStyle = { '--inspector-width': `${inspectorWidth}px` } as CSSProperties
	return <div className="app-shell relative flex h-screen flex-col overflow-hidden" style={editorStyle}><EditorHeader />{primaryDoctypeIssue && <div className="relative z-20 flex items-center justify-between gap-4 border-b border-amber-200 bg-amber-50 px-5 py-2.5 text-[11px] text-amber-900 dark:border-amber-900 dark:bg-amber-500/10 dark:text-amber-200"><span className="flex min-w-0 items-center gap-2"><AlertTriangle className="shrink-0" size={15} /><span><strong>This workflow needs a supported business object.</strong> {primaryDoctypeIssue.message} Its existing draft stays available for inspection, but it cannot be published.</span></span><Link className={`${secondary} shrink-0`} to="/"><Plus size={13} />Create replacement</Link></div>}{doc.error && <div className="absolute left-1/2 top-[122px] z-50 flex max-w-lg -translate-x-1/2 items-center gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[10.5px] font-medium text-red-700 shadow-lg dark:border-red-900 dark:bg-red-500/10 dark:text-red-300"><AlertTriangle size={13} />{doc.error}</div>}<div className="workflow-editor-grid relative grid min-h-0 flex-1 max-lg:overflow-hidden" data-catalog-open={editor.catalogOpen ? 'true' : 'false'} data-inspector-open={editor.selectedNodeId ? 'true' : 'false'}><NodeCatalog /><WorkflowCanvas />{editor.selectedNodeId && <Inspector width={inspectorWidth} minWidth={INSPECTOR_MIN_WIDTH} maxWidth={inspectorMaximum} expanded={inspectorExpanded} onWidthChange={updateInspectorWidth} onToggleExpanded={toggleInspectorWidth} />}</div><EditorPanels /></div>
}

export function WorkflowEditorPage() {
  const { workflowId = '' } = useParams()
  return <WorkflowProvider key={workflowId} workflowId={workflowId}><Editor /></WorkflowProvider>
}

export function RunsPage() {
  const { workflowId = '' } = useParams()
  const [rows, setRows] = useState<RunSummary[]>([])
  const [recordName, setRecordName] = useState('')
  const [recordFilter, setRecordFilter] = useState('')
  const [appliedRecordFilter, setAppliedRecordFilter] = useState('')
  const [workflow, setWorkflow] = useState<WorkflowLookup>()
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [enrollmentNotice, setEnrollmentNotice] = useState<{ enrolled: boolean; message: string; runId?: string }>()
  const [enrolling, setEnrolling] = useState(false)
  const [page, setPage] = useState(0)
  const [hasMore, setHasMore] = useState(false)
  const [totalRuns, setTotalRuns] = useState(0)
  const requestSequence = useRef(0)
  const pageLength = 50
  const load = useCallback(async (pageNum = 0, signal?: AbortSignal) => {
    const sequence = ++requestSequence.current
    setLoading(true)
    setError('')
    try {
      const value = await call<{ rows: RunSummary[]; workflow: WorkflowLookup; has_more?: boolean; total_count: number }>('list_runs', { workflow_id: workflowId, record_name: appliedRecordFilter || undefined, start: pageNum * pageLength, page_length: pageLength }, false, signal)
      if (sequence !== requestSequence.current) return
      setRows(value.rows)
      setWorkflow(value.workflow)
      setHasMore(Boolean(value.has_more))
      setTotalRuns(value.total_count)
      setPage(pageNum)
    } catch (reason) {
      if (!signal?.aborted && sequence === requestSequence.current) setError(reason instanceof Error ? reason.message : 'Unable to load workflow runs')
    } finally {
      if (sequence === requestSequence.current) setLoading(false)
    }
  }, [workflowId, appliedRecordFilter])
  useEffect(() => {
	const controller = new AbortController()
	void load(0, controller.signal)
	return () => controller.abort()
  }, [load])
  useEffect(() => {
	const timer = window.setTimeout(() => setAppliedRecordFilter(recordFilter.trim()), 300)
	return () => window.clearTimeout(timer)
  }, [recordFilter])
  const loadRecords = useCallback((search: string): Promise<ComboboxOption[]> => {
    if (!workflow?.primary_doctype) return Promise.resolve([])
    return searchLink(workflow.primary_doctype, search).then((rows) => rows.map((row) => ({ value: row.value, label: row.label || row.value, description: row.description })))
  }, [workflow?.primary_doctype])
  const manualEnroll = async () => {
    if (!recordName) return
    setEnrolling(true)
    setError('')
    setEnrollmentNotice(undefined)
    try {
      const result = await call<ManualEnrollmentResult>('enroll_manual', mutationEnvelope(workflowId, { record_name: recordName }), true)
      if (result.enrolled && result.run_id) {
        setEnrollmentNotice({ enrolled: true, runId: result.run_id, message: `${recordName} enrolled successfully.` })
        setRecordName('')
        await load()
      } else {
        setEnrollmentNotice({ enrolled: false, message: `${recordName} was not enrolled. Its eligibility, suppression, or re-enrollment policy rejected this attempt.` })
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to enroll this record')
    } finally {
      setEnrolling(false)
    }
  }
  const isManualWorkflow = workflow?.trigger_type === 'trigger.manual'
  const manualReady = isManualWorkflow && workflow?.status === 'ACTIVE' && Boolean(workflow.active_version) && workflow.runtime_allowed !== false
  return (
    <div className="app-shell">
      <Header><div className="flex items-center gap-3"><ProductBrand subtitle="Run operations" /><span className="hidden h-7 w-px bg-[var(--border-color)] sm:block" /><Link className="icon-button" to={`/${workflowId}`} aria-label="Back to editor"><ArrowLeft size={16} /></Link><div className="hidden sm:block"><h1 className="text-heading text-xs font-bold">Run history</h1><p className="text-light text-[9px]">{workflowId}</p></div></div><div className="flex items-center gap-1">{workflow?.trigger_type !== 'trigger.manual' && <Link className={secondary} to={`/${workflowId}/enrollment`}><CalendarClock size={13} /><span className="hidden sm:inline">Enrollment</span></Link>}<DeskLink /><ThemeToggle /></div></Header>
      <main className="mx-auto max-w-7xl px-4 py-7 sm:px-6 lg:px-8">
        <div className="mb-5 flex items-end justify-between"><div><div className="flex items-center gap-2 text-[10px] font-bold uppercase tracking-[0.13em] text-brand-600"><Activity size={13} />Operations</div><h2 className="text-heading mt-1 text-2xl font-bold tracking-tight">Workflow runs</h2><p className="text-muted mt-1 text-xs">Inspect enrollments, execution state, and exact node history.</p></div><span className="metric-card rounded-lg px-3 py-2 text-[10px] font-semibold"><strong className="text-heading mr-1 text-base">{totalRuns}</strong> runs</span></div>
        <div className="mb-4 flex items-center gap-2">
          <div className="relative flex-1 max-w-xs">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 text-[var(--text-light)]" size={14} />
            <input className="frappe-control h-9 w-full pl-9 text-xs" placeholder="Filter by record name…" value={recordFilter} onChange={(e) => setRecordFilter(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && setAppliedRecordFilter(recordFilter.trim())} />
          </div>
          <button className={secondary} onClick={() => setAppliedRecordFilter(recordFilter.trim())}>Filter</button>
        </div>
        {isManualWorkflow && <section className="hero-glow surface mb-5 flex flex-col justify-between gap-4 rounded-xl p-5 md:flex-row md:items-center"><div className="flex items-center gap-3"><span className="grid size-10 place-items-center rounded-xl bg-brand-50 text-brand-600 dark:bg-brand-500/10"><Play size={17} /></span><div><h3 className="text-heading text-sm font-bold">Enroll a record manually</h3><p className="text-muted mt-0.5 text-[10px]">The published re-enrollment policy and idempotency key are enforced server-side.</p>{workflow && !manualReady && <p className="mt-1 text-[10px] font-semibold text-amber-700 dark:text-amber-300">Activate a published workflow and enable automation before enrolling.</p>}</div></div><div className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] gap-2 md:w-[470px]"><AsyncCombobox ariaLabel={`${workflow?.primary_doctype || 'Workflow'} record`} value={recordName} onChange={setRecordName} loadOptions={loadRecords} disabled={!workflow?.primary_doctype || !manualReady || enrolling} placeholder={workflow ? `Search ${workflow.primary_doctype} records…` : 'Loading record catalog…'} /><button className={primary} disabled={!recordName || !manualReady || enrolling} onClick={() => void manualEnroll()}>{enrolling ? <LoaderCircle className="animate-spin" size={14} /> : <Play size={14} />}{enrolling ? 'Enrolling…' : 'Enroll'}</button></div></section>}
        {enrollmentNotice && <div aria-live="polite" className={`mb-4 flex items-center justify-between gap-3 rounded-lg border px-4 py-3 text-xs ${enrollmentNotice.enrolled ? 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-900 dark:bg-emerald-500/10 dark:text-emerald-300' : 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-900 dark:bg-amber-500/10 dark:text-amber-300'}`}><span className="flex items-center gap-2">{enrollmentNotice.enrolled ? <CheckCircle2 size={14} /> : <AlertTriangle size={14} />}{enrollmentNotice.message}</span><div className="flex items-center gap-2">{enrollmentNotice.runId && <Link className={secondary} to={`/runs/${enrollmentNotice.runId}`}>View run</Link>}<button type="button" className="icon-button !size-7" onClick={() => setEnrollmentNotice(undefined)} aria-label="Dismiss enrollment result"><X size={13} /></button></div></div>}
        {error && <div className="mb-4 flex items-center justify-between gap-3 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700 dark:border-red-900 dark:bg-red-500/10 dark:text-red-300"><span className="flex items-center gap-2"><AlertTriangle size={14} />{error}</span><button className={secondary} onClick={() => void load()}>Retry</button></div>}
        <section className="surface-flat overflow-hidden rounded-xl">{loading ? <div className="grid min-h-52 place-items-center"><LoaderCircle className="animate-spin text-brand-500" /></div> : rows.length ? <div className="overflow-x-auto"><table className="w-full min-w-[760px] text-left text-xs"><thead className="bg-[var(--subtle-fg)] text-[9px] font-bold uppercase tracking-[0.11em] text-[var(--text-light)]"><tr><th className="px-5 py-3">Run</th><th className="px-5 py-3">Record</th><th className="px-5 py-3">Source</th><th className="px-5 py-3">Status</th><th className="px-5 py-3">Updated</th><th /></tr></thead><tbody>{rows.map((row) => <tr className="table-row" key={row.name}><td className="px-5 py-4"><Link className="text-heading font-bold hover:text-brand-600" to={`/runs/${row.name}`}>{row.name}</Link><p className="text-light mt-0.5 text-[9px]">Version {row.workflow_version}</p></td><td className="px-5 py-4"><strong className="text-body block text-[11px]">{row.record_name}</strong><span className="text-light text-[9px]">{row.record_doctype}</span></td><td className="text-muted px-5 py-4 text-[10px]">{row.source}</td><td className="px-5 py-4"><Status value={row.status === 'CANCELLED' && row.error_code === 'WF_EXITED' ? 'EXITED' : row.status} /></td><td className="text-muted px-5 py-4 text-[10px]">{formatDate(row.modified)}</td><td><Link className="icon-button" to={`/runs/${row.name}`}><ChevronRight size={17} /></Link></td></tr>)}</tbody></table><div className="flex items-center justify-between border-t border-[var(--border-color)] px-5 py-3"><span className="text-light text-[10px]">Page {page + 1}</span><div className="flex gap-2"><button className={`${secondary} px-2 py-1`} disabled={page === 0} onClick={() => void load(page - 1)}><ChevronLeft size={14} /></button><button className={`${secondary} px-2 py-1`} disabled={!hasMore} onClick={() => void load(page + 1)}><ChevronRight size={14} /></button></div></div></div> : <div className="px-6 py-16 text-center"><span className="magic-orb mx-auto"><Gauge size={20} /></span><h3 className="text-heading mt-4 text-sm font-bold">No runs yet</h3><p className="text-muted mt-1 text-xs">Enroll a record or activate an event trigger to begin.</p></div>}</section>
      </main>
    </div>
  )
}

interface RunDetail {
  run: Record<string, unknown>
  graph: WorkflowGraph
  version_settings: Record<string, unknown>
  tokens: Array<{ name?: string; node_id: string; occurrence?: number; status: string; attempts: number; error_message?: string; wait_reason?: string | null }>
  events: Array<Record<string, unknown>>
  attempts: Array<{ name: string; node_id: string; attempt_no: number; status: string; error_code?: string; error_message?: string; started_at?: string; completed_at?: string }>
  ai_attempts: Array<{ name: string; node_id: string; status: string; profile_version: string; mode: string; provider?: string; model?: string; confidence?: number; citations_json?: string; usage_json?: string; input_tokens?: number; output_tokens?: number; estimated_cost?: number; latency_ms?: number; output_hash?: string; error_code?: string; error_message?: string; started_at?: string; completed_at?: string }>
  approvals: Array<{ name: string; node_id: string; reviewer: string; status: string; title: string; draft_text?: string; final_text?: string; decision_comment?: string; created_at?: string; expires_at?: string; reviewed_at?: string; reviewed_by?: string }>
  enrollment_decisions: Array<{ name: string; decision: string; reason_code: string; evidence_json?: string; source: string; decided_at: string }>
  policy_evaluations: Array<{ name: string; event_id: string; changed_fields_json?: string; outcome: string; reason_code: string; evaluated_at: string }>
  trace_has_more?: Partial<Record<'events' | 'attempts' | 'ai_attempts' | 'approvals' | 'enrollment_decisions' | 'policy_evaluations', boolean>>
}

export function RunDetailPage() {
  const { runId = '' } = useParams()
  const [detail, setDetail] = useState<RunDetail>()
  const [error, setError] = useState('')
  const [traceLoading, setTraceLoading] = useState('')
  const confirmation = useConfirmDialog()
  const load = useCallback(async () => {
    setError('')
    try {
      setDetail(await call<RunDetail>('get_run', { run_id: runId }))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to load this run')
    }
  }, [runId])
  useEffect(() => { void load() }, [load])
  if (!detail && error) return <div className="app-shell grid h-screen place-items-center p-6"><div className="surface max-w-md rounded-2xl p-7 text-center"><AlertTriangle className="mx-auto text-red-500" /><h1 className="text-heading mt-4 text-lg font-bold">Unable to load this run</h1><p className="text-muted mt-2 text-xs">{error}</p><button className={`${primary} mt-5`} onClick={() => void load()}>Try again</button></div></div>
  if (!detail) return <div className="app-shell grid h-screen place-items-center"><LoaderCircle className="animate-spin text-brand-500" /></div>
  // WF-48: a record that left through an exit rule shows as Exited, not Cancelled.
  const status = String(detail.run.status) === 'CANCELLED' && detail.run.error_code === 'WF_EXITED' ? 'EXITED' : String(detail.run.status)
	const runTrace = projectRunTrace(detail.graph, detail.tokens)
  const mutateRun = async (method: 'cancel_run' | 'retry_run') => {
	if (method === 'cancel_run' && !await confirmation.ask({
	  title: `Cancel run ${runId}?`,
	  description: 'Waiting tokens and timers will be cancelled. Completed effects are not reversed.',
	  confirmLabel: 'Cancel run',
	  tone: 'danger',
	})) return
    try {
      await call(method, { run_id: runId }, true)
      await load()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to update this run')
    }
  }
  type TraceSection = 'events' | 'attempts' | 'ai_attempts' | 'approvals' | 'enrollment_decisions' | 'policy_evaluations'
  const loadMoreTrace = async (section: TraceSection) => {
    if (!detail.trace_has_more?.[section] || traceLoading) return
    setTraceLoading(section)
    try {
      const currentRows = detail[section] as Array<unknown>
      const page = await call<{ rows: Array<unknown>; has_more: boolean }>('get_run_trace', { run_id: runId, section, start: currentRows.length, page_length: 100 })
      setDetail((current) => current ? ({ ...current, [section]: [...(current[section] as Array<unknown>), ...page.rows], trace_has_more: { ...current.trace_has_more, [section]: page.has_more } } as RunDetail) : current)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : `Unable to load more ${section.replaceAll('_', ' ')}`)
    } finally {
      setTraceLoading('')
    }
  }
  const traceMore = (section: TraceSection) => detail.trace_has_more?.[section] ? <div className="border-t border-[var(--border-color)] p-3 text-center"><button className={secondary} disabled={Boolean(traceLoading)} onClick={() => void loadMoreTrace(section)}>{traceLoading === section && <LoaderCircle className="animate-spin" size={13} />}Load more</button></div> : null
  return (
    <div className="app-shell">
      <Header><div className="flex min-w-0 items-center gap-3"><ProductBrand subtitle="Execution trace" /><span className="hidden h-7 w-px bg-[var(--border-color)] sm:block" /><Link className="icon-button shrink-0" to={`/${String(detail.run.workflow)}/runs`}><ArrowLeft size={16} /></Link><div className="min-w-0"><h1 className="text-heading truncate text-xs font-bold">{runId}</h1><p className="text-light text-[9px]">Pinned version {String(detail.run.workflow_version)}</p></div></div><div className="flex shrink-0 items-center gap-1.5"><Status value={status} />{!['COMPLETED', 'FAILED', 'CANCELLED', 'EXITED'].includes(status) && <button className={secondary} onClick={() => void mutateRun('cancel_run')}><span className="hidden sm:inline">Cancel run</span><span className="sm:hidden">Cancel</span></button>}{status === 'FAILED' && <button className={primary} onClick={() => void mutateRun('retry_run')}><Zap size={14} /><span className="hidden sm:inline">Retry failed</span><span className="sm:hidden">Retry</span></button>}<DeskLink /><ThemeToggle /></div></Header>
      <main className="mx-auto max-w-7xl px-4 py-7 sm:px-6 lg:px-8">
        {error && <div className="mb-4 flex items-center gap-2 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700 dark:border-red-900 dark:bg-red-500/10 dark:text-red-300"><AlertTriangle size={14} />{error}</div>}
        <div className="mb-5 grid gap-3 sm:grid-cols-3"><div className="metric-card rounded-xl p-4"><p className="text-light text-[9px] font-bold uppercase tracking-wider">Record</p><p className="text-heading mt-2 text-xs font-bold">{String(detail.run.record_name || '—')}</p><p className="text-muted mt-0.5 text-[10px]">{String(detail.run.record_doctype || '')}</p></div><div className="metric-card rounded-xl p-4"><p className="text-light text-[9px] font-bold uppercase tracking-wider">Workflow version</p><p className="text-heading mt-2 text-xs font-bold">{String(detail.run.workflow_version)}</p><p className="text-muted mt-0.5 text-[10px]">Published version used by this run</p></div><div className="metric-card rounded-xl p-4"><p className="text-light text-[9px] font-bold uppercase tracking-wider">Reached progress</p><p className="text-heading mt-2 text-xs font-bold">{runTrace.completed} of {runTrace.reachedCount} reached steps</p><p className="text-muted mt-0.5 text-[10px]">Paths not taken are not counted</p></div></div>
        <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_390px]">
          <section className="surface-flat overflow-hidden rounded-xl"><div className="border-b border-[var(--border-color)] px-5 py-4"><div className="flex items-center gap-2"><Layers3 className="text-brand-500" size={16} /><h2 className="text-heading text-sm font-bold">Executed path</h2></div><p className="text-muted mt-1 text-[10px]">The steps this record went through, in order.</p></div><div className="space-y-0 p-5">{runTrace.executed.map(({ node, token }, index) => <div className="relative flex gap-3 pb-4 last:pb-0" key={token.name || `${node.id}-${token.occurrence || index}`}>{index < runTrace.executed.length - 1 && <span className="absolute left-[15px] top-8 h-[calc(100%-20px)] w-px bg-brand-200" />}<span className="z-10 grid size-8 shrink-0 place-items-center rounded-full border border-brand-200 bg-brand-50 text-[10px] font-bold text-brand-600 dark:bg-brand-500/10">{index + 1}</span><div className="min-w-0 flex-1 rounded-xl border border-brand-200 bg-brand-50/40 p-3.5 dark:bg-brand-500/5"><div className="flex items-start justify-between gap-3"><div><strong className="text-heading block text-xs">{node.type}</strong><p className="text-light mt-0.5 text-[9px]">{node.id} · {token.attempts} attempt{token.attempts === 1 ? '' : 's'}</p></div><Status value={token.status} /></div>{token.wait_reason && <p className="mt-2 rounded-lg bg-amber-50 p-2 text-[10px] text-amber-800 dark:bg-amber-500/10 dark:text-amber-300">{token.wait_reason}</p>}{token.error_message && <p className="mt-2 rounded-lg bg-red-50 p-2 text-[10px] text-red-700 dark:bg-red-500/10 dark:text-red-300">{token.error_message}</p>}</div></div>)}{!runTrace.executed.length && <p className="text-muted py-6 text-center text-xs">No execution token has reached a node yet.</p>}{runTrace.unvisited.length > 0 && <details className="mt-4 rounded-xl border border-[var(--border-color)] bg-[var(--subtle-fg)] p-3"><summary className="text-heading cursor-pointer text-[10px] font-bold">{runTrace.unvisited.length} branch node{runTrace.unvisited.length === 1 ? '' : 's'} not reached</summary><p className="text-muted mt-2 text-[9px]">{runTrace.unvisited.map((node) => node.id).join(', ')}</p></details>}</div></section>
          <aside className="surface-flat h-fit overflow-hidden rounded-xl"><div className="border-b border-[var(--border-color)] px-5 py-4"><div className="flex items-center gap-2"><Clock3 className="text-magic-500" size={16} /><h2 className="text-heading text-sm font-bold">Event timeline</h2></div><p className="text-muted mt-1 text-[10px]">Everything that happened in this run.</p></div><ol className="max-h-[680px] space-y-0 overflow-y-auto p-5">{detail.events.map((event, index) => <li className="relative flex gap-3 pb-5 last:pb-0" key={index}>{index < detail.events.length - 1 && <span className="absolute left-[6px] top-4 h-[calc(100%-8px)] w-px bg-[var(--border-color)]" />}<span className="z-10 mt-1 size-[13px] shrink-0 rounded-full border-[3px] border-[var(--fg-color)] bg-magic-500 ring-1 ring-magic-200" /><div><strong className="text-heading block text-[11px]">{String(event.event_type)}</strong><p className="text-muted mt-1 text-[9px] leading-4">{formatDate(String(event.occurred_at || ''))}</p>{Boolean(event.node_id) && <p className="text-light text-[9px]">{String(event.node_id)}</p>}</div></li>)}</ol>{traceMore('events')}</aside>
        </div>
        <div className="mt-5 grid gap-5 lg:grid-cols-2"><section className="surface-flat overflow-hidden rounded-xl"><div className="border-b border-[var(--border-color)] px-5 py-4"><h2 className="text-heading text-sm font-bold">Enrollment evidence</h2><p className="text-muted mt-1 text-[10px]">Why this record entered the pinned version, without storing sensitive document values.</p></div>{detail.enrollment_decisions?.length ? <div className="divide-y divide-[var(--border-color)]">{detail.enrollment_decisions.map((row) => <div className="p-4" key={row.name}><div className="flex items-center justify-between gap-3"><div><strong className="text-heading text-[11px]">{readableReason(row.reason_code)}</strong><p className="text-light mt-0.5 text-[9px]">{row.source} · {formatDate(row.decided_at)}</p></div><Status value={row.decision} /></div>{row.evidence_json && <pre className="text-muted mt-2 overflow-auto rounded-lg bg-[var(--subtle-fg)] p-2 text-[9px]">{safeJsonEvidence(row.evidence_json)}</pre>}</div>)}</div> : <p className="p-8 text-center text-xs text-[var(--text-muted)]">Legacy run: no first-class decision evidence.</p>}{traceMore('enrollment_decisions')}</section><section className="surface-flat overflow-hidden rounded-xl"><div className="border-b border-[var(--border-color)] px-5 py-4"><h2 className="text-heading text-sm font-bold">Node attempts</h2><p className="text-muted mt-1 text-[10px]">Every execution and retry attempt, including permanent and ambiguous failures.</p></div>{detail.attempts?.length ? <div className="divide-y divide-[var(--border-color)]">{detail.attempts.map((row) => <div className="flex items-start justify-between gap-3 p-4" key={row.name}><div><strong className="text-heading block text-[11px]">{row.node_id} · attempt {row.attempt_no}</strong><p className="text-light mt-0.5 text-[9px]">{formatDate(row.started_at)}{row.error_code ? ` · ${row.error_code}` : ''}</p>{row.error_message && <p className="mt-1 text-[10px] text-red-600">{row.error_message}</p>}</div><Status value={row.status} /></div>)}</div> : <p className="p-8 text-center text-xs text-[var(--text-muted)]">No node attempts recorded.</p>}{traceMore('attempts')}</section></div>
        {detail.ai_attempts?.length ? <section className="surface-flat mt-5 overflow-hidden rounded-xl"><div className="border-b border-[var(--border-color)] px-5 py-4"><div className="flex items-center gap-2"><Sparkles className="text-magic-500" size={16} /><h2 className="text-heading text-sm font-bold">AI execution evidence</h2></div><p className="text-muted mt-1 text-[10px]">Pinned profile, validated outcome, token usage, latency, citations, and output hash. Raw permitted context and model output are not stored here.</p></div><div className="divide-y divide-[var(--border-color)]">{detail.ai_attempts.map((row) => { const citationCount = (() => { try { const value = JSON.parse(row.citations_json || '[]'); return Array.isArray(value) ? value.length : 0 } catch { return 0 } })(); return <div className="flex flex-col justify-between gap-3 p-4 sm:flex-row sm:items-start" key={row.name}><div className="min-w-0"><strong className="text-heading block text-[11px]">{row.node_id} · {row.mode}</strong><p className="text-light mt-0.5 text-[9px]">{row.provider || 'Provider'} · {row.model || 'Model'} · profile {row.profile_version}</p><p className="text-muted mt-1 text-[10px]">{Math.round(Number(row.confidence || 0))}% confidence · {citationCount} citation{citationCount === 1 ? '' : 's'} · {Number(row.input_tokens || 0) + Number(row.output_tokens || 0)} tokens · {Number(row.latency_ms || 0).toLocaleString()} ms</p>{row.output_hash && <p className="text-light mt-1 truncate text-[9px]">Output hash {row.output_hash}</p>}{row.error_message && <p className="mt-1 text-[10px] text-red-600">{row.error_code ? `${row.error_code}: ` : ''}{row.error_message}</p>}</div><Status value={row.status} /></div> })}</div>{traceMore('ai_attempts')}</section> : null}
        {detail.approvals?.length ? <section className="surface-flat mt-5 overflow-hidden rounded-xl"><div className="border-b border-[var(--border-color)] px-5 py-4"><div className="flex items-center gap-2"><ShieldCheck className="text-brand-500" size={16} /><h2 className="text-heading text-sm font-bold">Human approval evidence</h2></div><p className="text-muted mt-1 text-[10px]">Who reviewed the draft, the decision, and the exact approved output used by later actions.</p></div><div className="divide-y divide-[var(--border-color)]">{detail.approvals.map((row) => <div className="p-4" key={row.name}><div className="flex items-start justify-between gap-3"><div><strong className="text-heading block text-[11px]">{row.title}</strong><p className="text-light mt-0.5 text-[9px]">{row.node_id} · reviewer {row.reviewer}{row.reviewed_by ? ` · decided by ${row.reviewed_by}` : ''}</p></div><Status value={row.status} /></div>{row.final_text && <p className="text-body mt-2 whitespace-pre-wrap rounded-lg bg-[var(--subtle-fg)] p-3 text-[10px] leading-4">{row.final_text}</p>}{row.decision_comment && <p className="text-muted mt-2 text-[9.5px]">{row.decision_comment}</p>}</div>)}</div>{traceMore('approvals')}</section> : null}
        {detail.policy_evaluations?.length ? <section className="surface-flat mt-5 overflow-hidden rounded-xl"><div className="border-b border-[var(--border-color)] px-5 py-4"><div className="flex items-center gap-2"><ShieldCheck className="text-brand-500" size={16} /><h2 className="text-heading text-sm font-bold">Lifecycle reevaluations</h2></div><p className="text-muted mt-1 text-[10px]">Relevant record changes checked against the immutable policy pinned to this run.</p></div><div className="divide-y divide-[var(--border-color)]">{detail.policy_evaluations.map((row) => <div className="flex flex-col justify-between gap-3 p-4 sm:flex-row sm:items-center" key={row.name}><div><strong className="text-heading block text-[11px]">{readableReason(row.reason_code)}</strong><p className="text-light mt-0.5 text-[9px]">{formatDate(row.evaluated_at)} · event {row.event_id}</p>{formatJsonList(row.changed_fields_json) && <p className="text-muted mt-1 text-[10px]">Changed fields: {formatJsonList(row.changed_fields_json)}</p>}</div><Status value={row.outcome} /></div>)}</div>{traceMore('policy_evaluations')}</section> : null}
      </main>
      {confirmation.dialog}
    </div>
  )
}

interface OutboxRow {
  name: string
  event_id: string
  event_type: string
  object_doctype: string
  object_name: string
  status: string
  attempts: number
  error_code?: string
  error_message?: string
  trace_id?: string
  creation: string
}

interface OperationsSnapshot {
  health: RuntimeHealth
  failed_attempts: Array<{ name: string; run: string; node_id: string; status: string; error_code?: string; error_message?: string }>
  due_timers: number
  ready_tokens: number
  policy_evaluations?: {
    counts: { NO_CHANGE: number; GOAL_MET: number; ELIGIBILITY_LOST: number }
    recent: Array<{ name: string; workflow: string; run: string; record_doctype: string; record_name: string; outcome: string; reason_code: string; changed_fields_json?: string; evaluated_at: string }>
  }
}

interface IncidentRow { name: string; status: string; severity: string; workflow?: string; run?: string; node_id?: string; error_code: string; occurrence_count: number; last_seen_at: string; last_message?: string }
interface DeadLetterRow { name: string; source_type: string; source_name: string; workflow?: string; run?: string; status: string; error_code: string; message?: string; attempts: number; created_at: string }
interface AnalyticsTotals { enrollments: number; suppressed: number; duplicates: number; completed_runs: number; failed_runs: number; cancelled_runs: number; retries: number }

export function WorkflowPerformancePage() {
  const { workflowId = '' } = useParams()
  const [metrics, setMetrics] = useState<CanvasMetricsResponse>()
  const [totals, setTotals] = useState<AnalyticsTotals>()
  const [title, setTitle] = useState(workflowId)
  const [error, setError] = useState('')
  const load = useCallback(async () => {
    try {
      const draft = await call<{ workflow: { title: string }; publication: { active_version?: string } }>('get_draft', { workflow_id: workflowId })
      setTitle(draft.workflow.title)
      const [canvas, analytics] = await Promise.all([
        call<CanvasMetricsResponse>('get_canvas_metrics', { workflow_id: workflowId, workflow_version: draft.publication.active_version }),
        call<{ totals: AnalyticsTotals }>('get_automation_analytics', { workflow_id: workflowId, days: 30 }),
      ])
      setMetrics(canvas)
      setTotals(analytics.totals)
      setError('')
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Unable to load workflow performance') }
  }, [workflowId])
  useEffect(() => { void load() }, [load])
  return <div className="app-shell min-h-screen"><Header><div className="flex items-center gap-3"><ProductBrand subtitle="Workflow performance" /><Link className="icon-button" to={`/${workflowId}`} aria-label="Back to editor"><ArrowLeft size={16} /></Link><div><h1 className="text-heading text-xs font-bold">{title}</h1><p className="text-light text-[9px]">Published execution metrics</p></div></div><ThemeToggle /></Header><main className="mx-auto max-w-6xl px-4 py-7 sm:px-6"><div className="flex items-end justify-between gap-3"><div><p className="text-[10px] font-bold uppercase tracking-wider text-brand-600">Performance</p><h1 className="text-heading mt-1 text-2xl font-bold">Workflow outcomes</h1><p className="text-muted mt-1 text-xs">30-day totals plus idempotent per-step and branch reach from the active version.</p></div><button className={secondary} onClick={() => void load()}><Activity size={13} />Refresh</button></div>{error && <p className="mt-4 rounded-xl border border-red-200 bg-red-50 p-3 text-xs text-red-700">{error}</p>}{totals && <section className="mt-5 grid gap-3 sm:grid-cols-3 lg:grid-cols-6">{[['Enrollments', totals.enrollments], ['Completed', totals.completed_runs], ['Failed', totals.failed_runs], ['Cancelled', totals.cancelled_runs], ['Suppressed', totals.suppressed], ['Retries', totals.retries]].map(([label, value]) => <div className="metric-card rounded-xl p-4" key={String(label)}><p className="text-light text-[9px] font-bold uppercase tracking-wider">{label}</p><strong className="text-heading mt-2 block text-2xl">{Number(value).toLocaleString()}</strong></div>)}</section>}<section className="surface-flat mt-5 overflow-hidden rounded-xl"><header className="border-b border-[var(--border-color)] p-4"><h2 className="text-heading text-sm font-bold">Action performance</h2><p className="text-muted mt-1 text-[10px]">One reach count per durable node occurrence. Branch percentages are also shown directly on the canvas.</p></header>{metrics?.nodes.length ? <div className="overflow-x-auto"><table className="w-full min-w-[720px] text-left text-xs"><thead className="bg-[var(--subtle-fg)] text-[9px] font-bold uppercase text-[var(--text-light)]"><tr><th className="px-4 py-3">Step</th><th className="px-4 py-3">Reached</th><th className="px-4 py-3">Completed</th><th className="px-4 py-3">Waiting</th><th className="px-4 py-3">Failed</th><th className="px-4 py-3">Branch outcomes</th></tr></thead><tbody>{metrics.nodes.map((row) => <tr className="table-row" key={row.node_id}><td className="text-heading px-4 py-3 font-semibold">{row.node_id}</td><td className="px-4 py-3">{row.reached.toLocaleString()}</td><td className="px-4 py-3 text-emerald-600">{row.completed.toLocaleString()}</td><td className="px-4 py-3">{row.waiting.toLocaleString()}</td><td className="px-4 py-3 text-red-600">{row.failed.toLocaleString()}</td><td className="text-muted px-4 py-3 text-[10px]">{Object.entries(row.branches).map(([name, count]) => `${name}: ${count}`).join(' · ') || '—'}</td></tr>)}</tbody></table></div> : <p className="text-muted p-12 text-center text-xs">No published executions yet.</p>}</section></main></div>
}

export function OperationsPage() {
  const [snapshot, setSnapshot] = useState<OperationsSnapshot>()
  const [rows, setRows] = useState<OutboxRow[]>([])
  const [status, setStatus] = useState('FAILED')
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [incidents, setIncidents] = useState<IncidentRow[]>([])
  const [deadLetters, setDeadLetters] = useState<DeadLetterRow[]>([])
  const [selectedDeadLetters, setSelectedDeadLetters] = useState<Set<string>>(new Set())
  const [analytics, setAnalytics] = useState<AnalyticsTotals>()
  const [operationHasMore, setOperationHasMore] = useState({ outbox: false, incidents: false, deadLetters: false })
  const [loadingSection, setLoadingSection] = useState('')
  const [operationMutation, setOperationMutation] = useState('')
  const confirmation = useConfirmDialog()
  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const [operationsRes, outboxRes, incidentRes, deadLetterRes, analyticsRes] = await Promise.allSettled([
        call<OperationsSnapshot>('get_operations'),
        call<{ rows: OutboxRow[]; has_more: boolean }>('list_outbox', { status, page_length: 100 }),
        call<{ rows: IncidentRow[]; has_more: boolean }>('list_incidents', { status: 'OPEN', page_length: 50 }),
        call<{ rows: DeadLetterRow[]; has_more: boolean }>('list_dead_letters', { status: 'OPEN', page_length: 50 }),
        call<{ totals: AnalyticsTotals }>('get_automation_analytics', { days: 30 }),
      ])
      setSelected(new Set())
      setSelectedDeadLetters(new Set())
      const failures: string[] = []
      if (operationsRes.status === 'fulfilled') setSnapshot(operationsRes.value); else { setSnapshot(undefined); failures.push('runtime snapshot') }
      if (outboxRes.status === 'fulfilled') { setRows(outboxRes.value.rows); setOperationHasMore((current) => ({ ...current, outbox: outboxRes.value.has_more })) } else { setRows([]); failures.push('outbox') }
      if (incidentRes.status === 'fulfilled') { setIncidents(incidentRes.value.rows); setOperationHasMore((current) => ({ ...current, incidents: incidentRes.value.has_more })) } else { setIncidents([]); failures.push('incidents') }
      if (deadLetterRes.status === 'fulfilled') { setDeadLetters(deadLetterRes.value.rows); setOperationHasMore((current) => ({ ...current, deadLetters: deadLetterRes.value.has_more })) } else { setDeadLetters([]); failures.push('recovery queue') }
      if (analyticsRes.status === 'fulfilled') setAnalytics(analyticsRes.value.totals); else { setAnalytics(undefined); failures.push('analytics') }
      if (failures.length) setError(`Some Operations sections failed to load: ${failures.join(', ')}.`)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to load runtime operations')
    } finally {
      setLoading(false)
    }
  }, [status])
  useEffect(() => { void load() }, [load])
  const performOperation = async (key: string, task: () => Promise<void>, fallback: string) => {
	if (operationMutation) return
	setOperationMutation(key)
	setError('')
	try {
	  await task()
	} catch (reason) {
	  setError(reason instanceof Error ? reason.message : fallback)
	} finally {
	  setOperationMutation('')
	}
  }
  const loadMoreOperation = async (section: 'outbox' | 'incidents' | 'deadLetters') => {
	if (loadingSection) return
	setLoadingSection(section)
	setError('')
	try {
	  if (section === 'outbox') {
		const page = await call<{ rows: OutboxRow[]; has_more: boolean }>('list_outbox', { status, start: rows.length, page_length: 100 })
		setRows((current) => [...current, ...page.rows])
		setOperationHasMore((current) => ({ ...current, outbox: page.has_more }))
	  } else if (section === 'incidents') {
		const page = await call<{ rows: IncidentRow[]; has_more: boolean }>('list_incidents', { status: 'OPEN', start: incidents.length, page_length: 50 })
		setIncidents((current) => [...current, ...page.rows])
		setOperationHasMore((current) => ({ ...current, incidents: page.has_more }))
	  } else {
		const page = await call<{ rows: DeadLetterRow[]; has_more: boolean }>('list_dead_letters', { status: 'OPEN', start: deadLetters.length, page_length: 50 })
		setDeadLetters((current) => [...current, ...page.rows])
		setOperationHasMore((current) => ({ ...current, deadLetters: page.has_more }))
	  }
	} catch (reason) {
	  setError(reason instanceof Error ? reason.message : `Unable to load more ${section}`)
	} finally {
	  setLoadingSection('')
	}
  }
  const mutateEvent = async (method: 'retry_outbox_event' | 'discard_outbox_event', eventId: string) => {
	if (method === 'discard_outbox_event' && !await confirmation.ask({
	  title: `Discard outbox event ${eventId}?`,
	  description: 'This event will be marked as discarded and will not be processed.',
	  confirmLabel: 'Discard event',
	  tone: 'danger',
	})) return
	await performOperation(`${method}:${eventId}`, async () => {
	  await call(method, { event_id: eventId }, true)
	  await load()
	}, 'Unable to update the event')
  }
  const bulkRetry = async () => {
	await performOperation('bulk-outbox-retry', async () => {
	  await call('bulk_retry_outbox', { event_ids: [...selected] }, true)
	  await load()
	}, 'Unable to retry selected events')
  }
  const toggle = (name: string) => setSelected((current) => {
    const next = new Set(current)
    if (next.has(name)) next.delete(name); else next.add(name)
    return next
  })
  const recoverDeadLetter = async (name: string) => {
	await performOperation(`recover:${name}`, async () => { await call('retry_dead_letter', { dead_letter_id: name }, true); await load() }, 'Unable to recover dead letter')
  }
  const reconcileExternal = async (name: string, resolution: 'DELIVERED' | 'NOT_DELIVERED') => {
	const consequence = resolution === 'DELIVERED' ? 'mark the remote effect delivered and continue the run' : 'assert it was not delivered and retry the effect'
	if (!await confirmation.ask({
	  title: `Reconcile ${name}?`,
	  description: `This will ${consequence}. Only continue after checking the external provider.`,
	  confirmLabel: resolution === 'DELIVERED' ? 'Mark delivered' : 'Confirm safe retry',
	  tone: 'warning',
	})) return
	await performOperation(`reconcile:${name}`, async () => { await call('reconcile_dead_letter', { dead_letter_id: name, resolution }, true); await load() }, 'Unable to reconcile external effect')
  }
  const toggleDeadLetter = (name: string) => setSelectedDeadLetters((current) => {
    const next = new Set(current)
    if (next.has(name)) next.delete(name); else next.add(name)
    return next
  })
  const bulkRecoverDeadLetters = async () => {
	await performOperation('bulk-recover', async () => { await call('bulk_retry_dead_letters', { dead_letter_ids: [...selectedDeadLetters] }, true); await load() }, 'Unable to bulk recover')
  }
  const bulkDiscardDeadLetters = async () => {
	if (!await confirmation.ask({
	  title: `Discard ${selectedDeadLetters.size} recovery item${selectedDeadLetters.size === 1 ? '' : 's'}?`,
	  description: 'The selected items will be closed and cannot be retried from this recovery queue.',
	  confirmLabel: 'Discard selected',
	  tone: 'danger',
	})) return
	await performOperation('bulk-discard', async () => { await call('bulk_discard_dead_letters', { dead_letter_ids: [...selectedDeadLetters] }, true); await load() }, 'Unable to bulk discard')
  }
  const closeIncident = async (name: string) => {
	await performOperation(`incident:${name}`, async () => { await call('resolve_incident', { incident_id: name, resolution: 'Reviewed and resolved from command center.' }, true); await load() }, 'Unable to resolve incident')
  }
  return (
    <div className="app-shell min-h-screen">
      <Header><div className="flex items-center gap-3"><ProductBrand subtitle="Operator command center" /><Link className="icon-button" to="/" aria-label="Back to workflows"><ArrowLeft size={16} /></Link></div><div className="flex items-center gap-1"><DeskLink /><ThemeToggle /></div></Header>
      <main className="mx-auto max-w-7xl px-4 py-7 sm:px-6 lg:px-8">
        <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-end"><div><div className="flex items-center gap-2 text-[10px] font-bold uppercase tracking-[0.13em] text-brand-600"><Gauge size={13} />Reliable operations</div><h1 className="text-heading mt-1 text-2xl font-bold tracking-tight">Automation command center</h1><p className="text-muted mt-1 text-xs">Inspect backlog, retries, timers, failed effects, and recovery evidence.</p></div><button className={secondary} onClick={() => void load()} disabled={loading}><Activity size={14} />Refresh</button></div>
        {operationMutation && <div className="mt-4 flex items-center gap-2 rounded-lg border border-brand-200 bg-brand-50 px-4 py-3 text-xs text-brand-700 dark:bg-brand-500/10"><LoaderCircle className="animate-spin" size={14} />Applying operator action…</div>}
        {error && <div className="mt-4 flex items-center gap-2 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700 dark:border-red-900 dark:bg-red-500/10 dark:text-red-300"><AlertTriangle size={14} />{error}</div>}
        {snapshot && <section className="mt-5 grid gap-3 sm:grid-cols-2 lg:grid-cols-5"><div className="metric-card rounded-xl p-4"><p className="text-light text-[9px] font-bold uppercase tracking-wider">Runtime</p><div className="mt-2"><Status value={snapshot.health.enabled ? 'ACTIVE' : 'DISABLED'} /></div></div>{[['Ready events', snapshot.health.outbox.PENDING], ['Failed events', snapshot.health.outbox.FAILED], ['Ready tokens', snapshot.ready_tokens], ['Overdue timers', snapshot.due_timers]].map(([label, value]) => <div className="metric-card rounded-xl p-4" key={String(label)}><p className="text-light text-[9px] font-bold uppercase tracking-wider">{label}</p><strong className="text-heading mt-2 block text-2xl">{value}</strong></div>)}</section>}
        {analytics && <section className="mt-3 grid gap-3 sm:grid-cols-3 lg:grid-cols-6">{[['Enrollments', analytics.enrollments], ['Suppressed', analytics.suppressed], ['Duplicates', analytics.duplicates], ['Completed', analytics.completed_runs], ['Failed', analytics.failed_runs], ['Retries', analytics.retries]].map(([label, value]) => <div className="metric-card rounded-xl p-3" key={String(label)}><p className="text-light text-[8px] font-bold uppercase tracking-wider">30d {label}</p><strong className="text-heading mt-1 block text-xl">{Number(value).toLocaleString()}</strong></div>)}</section>}
        {snapshot?.policy_evaluations && <section className="mt-6 grid gap-5 xl:grid-cols-[360px_minmax(0,1fr)]"><div className="surface-flat overflow-hidden rounded-xl"><div className="border-b border-[var(--border-color)] p-4"><div className="flex items-center gap-2"><ShieldCheck className="text-brand-500" size={15} /><h2 className="text-heading text-sm font-bold">Lifecycle policies</h2></div><p className="text-muted mt-0.5 text-[10px]">Live runs reevaluated after relevant record changes.</p></div><div className="grid grid-cols-3 divide-x divide-[var(--border-color)] p-4 text-center"><div><strong className="text-heading block text-xl">{snapshot.policy_evaluations.counts.GOAL_MET.toLocaleString()}</strong><span className="text-light text-[8px] font-bold uppercase tracking-wider">Goals</span></div><div><strong className="text-heading block text-xl">{snapshot.policy_evaluations.counts.ELIGIBILITY_LOST.toLocaleString()}</strong><span className="text-light text-[8px] font-bold uppercase tracking-wider">Stopped</span></div><div><strong className="text-heading block text-xl">{snapshot.policy_evaluations.counts.NO_CHANGE.toLocaleString()}</strong><span className="text-light text-[8px] font-bold uppercase tracking-wider">No change</span></div></div></div><div className="surface-flat overflow-hidden rounded-xl"><div className="border-b border-[var(--border-color)] p-4"><h2 className="text-heading text-sm font-bold">Recent lifecycle checks</h2><p className="text-muted mt-0.5 text-[10px]">Pinned-version policy outcomes with safe changed-field evidence.</p></div>{snapshot.policy_evaluations.recent.length ? <div className="divide-y divide-[var(--border-color)]">{snapshot.policy_evaluations.recent.map((row) => <Link className="block p-4 hover:bg-[var(--subtle-fg)]" to={`/runs/${row.run}`} key={row.name}><div className="flex items-start justify-between gap-3"><div className="min-w-0"><strong className="text-heading block truncate text-[11px]">{row.record_doctype} · {row.record_name}</strong><p className="text-light mt-0.5 text-[9px]">{formatDate(row.evaluated_at)} · {readableReason(row.reason_code)}</p>{formatJsonList(row.changed_fields_json) && <p className="text-muted mt-1 truncate text-[10px]">Changed fields: {formatJsonList(row.changed_fields_json)}</p>}</div><Status value={row.outcome} /></div></Link>)}</div> : <div className="p-10 text-center text-xs text-[var(--text-muted)]">No lifecycle checks recorded yet.</div>}</div></section>}
        <section className="mt-6 grid gap-5 xl:grid-cols-2"><div className="surface-flat overflow-hidden rounded-xl"><div className="border-b border-[var(--border-color)] p-4"><h2 className="text-heading text-sm font-bold">Grouped incidents</h2><p className="text-muted mt-0.5 text-[10px]">Repeated failures share one stable fingerprint, occurrence counter, and operator resolution.</p></div>{incidents.length ? <div className="divide-y divide-[var(--border-color)]">{incidents.map((row) => <div className="p-4" key={row.name}><div className="flex items-start justify-between gap-3"><div><div className="flex items-center gap-2"><Status value={row.severity} /><strong className="text-heading text-[11px]">{row.error_code}</strong></div><p className="text-muted mt-1 line-clamp-2 text-[10px]">{row.last_message || 'No message'}</p><p className="text-light mt-1 text-[9px]">{row.workflow || 'Platform'} · {row.node_id || row.name} · {row.occurrence_count} occurrence{row.occurrence_count === 1 ? '' : 's'}</p></div><button className={secondary} onClick={() => void closeIncident(row.name)}><CheckCircle2 size={12} />Resolve</button></div></div>)}</div> : <div className="p-10 text-center text-xs text-[var(--text-muted)]">No open incidents.</div>}{operationHasMore.incidents && <div className="border-t border-[var(--border-color)] p-3 text-center"><button className={secondary} disabled={Boolean(loadingSection)} onClick={() => void loadMoreOperation('incidents')}>{loadingSection === 'incidents' && <LoaderCircle className="animate-spin" size={13} />}Load more incidents</button></div>}</div><div className="surface-flat overflow-hidden rounded-xl"><div className="flex items-center justify-between border-b border-[var(--border-color)] p-4"><div><h2 className="text-heading text-sm font-bold">Recovery queue</h2><p className="text-muted mt-0.5 text-[10px]">Terminal outbox, run, external, and backfill failures with source-specific recovery.</p></div><div className="flex gap-2"><button className={primary} disabled={!selectedDeadLetters.size} onClick={() => void bulkRecoverDeadLetters()}><Zap size={13} />Recover ({selectedDeadLetters.size})</button><button className={ghost} disabled={!selectedDeadLetters.size} onClick={() => void bulkDiscardDeadLetters()}><Ban size={13} />Discard</button></div></div>{deadLetters.length ? <div className="divide-y divide-[var(--border-color)]">{deadLetters.map((row) => <div className="p-4" key={row.name}><div className="flex items-start justify-between gap-3"><div className="flex items-start gap-3"><input type="checkbox" className="mt-1" checked={selectedDeadLetters.has(row.name)} onChange={() => toggleDeadLetter(row.name)} aria-label={`Select ${row.name}`} /><div><div className="flex items-center gap-2"><Status value={row.source_type} /><strong className="text-heading text-[11px]">{row.error_code}</strong></div><p className="text-muted mt-1 line-clamp-2 text-[10px]">{row.message || 'No message'}</p><p className="text-light mt-1 text-[9px]">{row.source_name} · {row.attempts} attempts</p></div></div>{row.source_type === 'EXTERNAL' ? <div className="flex gap-1"><button className={secondary} onClick={() => void reconcileExternal(row.name, 'DELIVERED')}>Delivered</button><button className={primary} onClick={() => void reconcileExternal(row.name, 'NOT_DELIVERED')}>Retry safe</button></div> : <button className={primary} onClick={() => void recoverDeadLetter(row.name)}><Zap size={12} />Recover</button>}</div></div>)}</div> : <div className="p-10 text-center text-xs text-[var(--text-muted)]">Recovery queue is clear.</div>}{operationHasMore.deadLetters && <div className="border-t border-[var(--border-color)] p-3 text-center"><button className={secondary} disabled={Boolean(loadingSection)} onClick={() => void loadMoreOperation('deadLetters')}>{loadingSection === 'deadLetters' && <LoaderCircle className="animate-spin" size={13} />}Load more recovery items</button></div>}</div></section>
        <section className="mt-6 surface-flat overflow-hidden rounded-xl"><div className="flex flex-col gap-3 border-b border-[var(--border-color)] p-4 sm:flex-row sm:items-center sm:justify-between"><div><h2 className="text-heading text-sm font-bold">Durable outbox</h2><p className="text-muted mt-0.5 text-[10px]">Database state is authoritative; operator actions are explicit and bounded.</p></div><div className="flex gap-2"><select className={`${field} !w-auto`} value={status} onChange={(event) => setStatus(event.target.value)}><option value="FAILED">Retry queue</option><option value="DEAD">Dead letters</option><option value="PENDING">Pending</option><option value="PROCESSING">Processing</option><option value="PROCESSED">Processed</option><option value="ALL">All</option></select><button className={primary} disabled={!selected.size} onClick={() => void bulkRetry()}><Zap size={13} />Retry selected ({selected.size})</button></div></div>
          {loading ? <div className="grid min-h-52 place-items-center"><LoaderCircle className="animate-spin text-brand-500" /></div> : rows.length ? <div className="overflow-x-auto"><table className="w-full min-w-[980px] text-left text-xs"><thead className="bg-[var(--subtle-fg)] text-[9px] font-bold uppercase tracking-[0.11em] text-[var(--text-light)]"><tr><th className="w-12 px-4 py-3" /><th className="px-4 py-3">Event</th><th className="px-4 py-3">Record</th><th className="px-4 py-3">Status</th><th className="px-4 py-3">Failure</th><th className="px-4 py-3">Created</th><th className="px-4 py-3">Recovery</th></tr></thead><tbody>{rows.map((row) => <tr className="table-row" key={row.name}><td className="px-4 py-3"><input type="checkbox" checked={selected.has(row.name)} disabled={!['FAILED', 'DEAD'].includes(row.status)} onChange={() => toggle(row.name)} aria-label={`Select ${row.name}`} /></td><td className="px-4 py-3"><strong className="text-heading block text-[11px]">{row.event_type}</strong><span className="text-light text-[9px]">{row.name} · attempt {row.attempts}</span></td><td className="px-4 py-3"><strong className="text-body block text-[11px]">{row.object_name}</strong><span className="text-light text-[9px]">{row.object_doctype}</span></td><td className="px-4 py-3"><Status value={row.status} /></td><td className="max-w-xs px-4 py-3"><strong className="text-[10px] text-red-600">{row.error_code || '—'}</strong><p className="text-muted mt-0.5 line-clamp-2 text-[9px]">{row.error_message || 'No failure recorded'}</p></td><td className="text-muted px-4 py-3 text-[10px]">{formatDate(row.creation)}</td><td className="px-4 py-3"><div className="flex gap-1.5">{['FAILED', 'DEAD'].includes(row.status) && <button className={secondary} onClick={() => void mutateEvent('retry_outbox_event', row.name)}><Zap size={12} />Retry</button>}{!['PROCESSING', 'PROCESSED', 'DEAD'].includes(row.status) && <button className={ghost} onClick={() => void mutateEvent('discard_outbox_event', row.name)}><Ban size={12} />Discard</button>}</div></td></tr>)}</tbody></table></div> : <div className="px-6 py-16 text-center"><span className="magic-orb mx-auto"><ShieldCheck size={20} /></span><h3 className="text-heading mt-4 text-sm font-bold">No events in this state</h3><p className="text-muted mt-1 text-xs">The selected queue is clear.</p></div>}{operationHasMore.outbox && <div className="border-t border-[var(--border-color)] p-3 text-center"><button className={secondary} disabled={Boolean(loadingSection)} onClick={() => void loadMoreOperation('outbox')}>{loadingSection === 'outbox' && <LoaderCircle className="animate-spin" size={13} />}Load more events</button></div>}
        </section>
        {snapshot?.failed_attempts.length ? <section className="mt-6 surface-flat rounded-xl p-5"><h2 className="text-heading text-sm font-bold">Failed and ambiguous effects</h2><div className="mt-3 grid gap-2">{snapshot.failed_attempts.map((attempt) => <Link className="rounded-lg border border-[var(--border-color)] bg-white/60 dark:bg-white/5 backdrop-blur-md p-3 hover:border-brand-300" to={`/runs/${attempt.run}`} key={attempt.name}><div className="flex items-center justify-between gap-3"><div><strong className="text-heading block text-[11px]">{attempt.node_id}</strong><span className="text-light text-[9px]">{attempt.run} · {attempt.error_code || 'No code'}</span></div><Status value={attempt.status} /></div></Link>)}</div></section> : null}
      </main>
      {confirmation.dialog}
    </div>
  )
}
