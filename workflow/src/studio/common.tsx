import { LoaderCircle } from 'lucide-react'
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'

/** Which router is on screen: Studio pages use router links, the workflow canvas has its own router. */
export const ZoneContext = createContext<'studio' | 'workflows'>('studio')

type LinkProps = { to: string; children: ReactNode; className?: string; 'aria-current'?: 'page' | undefined }

export function StudioLink({ to, children, className, ...rest }: LinkProps) {
  const zone = useContext(ZoneContext)
  if (zone === 'workflows' || to.startsWith('/workflows')) {
    return <a href={`/ai${to === '/' ? '' : to}`} className={className} {...rest}>{children}</a>
  }
  return <Link to={to} className={className} {...rest}>{children}</Link>
}

export type Loaded<T> = { data?: T; error?: string; loading: boolean; reload: () => void }

/** Load something when `key` changes. A newer load wins over an older one. */
export function useLoad<T>(load: () => Promise<T>, key: string): Loaded<T> {
  const [state, setState] = useState<{ data?: T; error?: string; loading: boolean }>({ loading: true })
  const counter = useRef(0)
  const loader = useRef(load)
  loader.current = load
  const run = useCallback(() => {
    const id = ++counter.current
    setState((current) => ({ ...current, loading: true, error: undefined }))
    loader.current().then(
      (data) => {
        if (id === counter.current) setState({ data, loading: false })
      },
      (error: unknown) => {
        if (id === counter.current) setState({ loading: false, error: error instanceof Error ? error.message : 'Request failed' })
      },
    )
  }, [])
  useEffect(run, [run, key])
  return { ...state, reload: run }
}

export function Page({ title, subtitle, actions, children }: { title: string; subtitle?: string; actions?: ReactNode; children: ReactNode }) {
  return (
    <div className="studio-page">
      <header className="mb-6 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-heading text-2xl font-bold" style={{ fontFamily: 'Georgia, serif' }}>{title}</h1>
          {subtitle && <p className="text-muted mt-1 text-sm">{subtitle}</p>}
        </div>
        <div className="flex flex-wrap items-center gap-2">{actions}</div>
      </header>
      {children}
    </div>
  )
}

export function State({ loaded, children }: { loaded: Loaded<unknown>; children: ReactNode }) {
  if (loaded.error) return <p role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">{loaded.error}</p>
  if (loaded.loading && loaded.data === undefined) {
    return <p className="text-muted flex items-center gap-2 py-10 text-sm"><LoaderCircle className="animate-spin" size={16} />Loading</p>
  }
  return <>{children}</>
}

export function money(value: number | null | undefined): string {
  return value === null || value === undefined ? '–' : `$${value.toFixed(value < 10 ? 4 : 2)}`
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="text-muted rounded-xl border border-dashed border-[var(--border-color)] p-10 text-center text-sm">{children}</p>
}

type Tone = 'plain' | 'good' | 'warn' | 'bad'
const TONES: Record<Tone, string> = {
  plain: 'bg-[var(--subtle-fg)] text-[var(--text-muted)]',
  good: 'bg-emerald-50 text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-300',
  warn: 'bg-amber-50 text-amber-800 dark:bg-amber-500/10 dark:text-amber-300',
  bad: 'bg-red-50 text-red-700 dark:bg-red-500/10 dark:text-red-300',
}

export function Pill({ children, tone = 'plain' }: { children: ReactNode; tone?: Tone }) {
  return <span className={`inline-block rounded-full px-2 py-0.5 text-[11px] font-semibold ${TONES[tone]}`}>{children}</span>
}

/** "ai_crm/chat_agent" reads as "Chat agent". A title a person typed stays as it is. */
export function plainName(title: string): string {
  if (!/^[a-z0-9_-]+(\/[a-z0-9_-]+)?$/.test(title) || !/[_/]/.test(title)) return title
  const words = title.split('/').pop()!.replace(/[_-]+/g, ' ')
  return words.charAt(0).toUpperCase() + words.slice(1)
}

export const primaryButton = 'btn-core btn-primary'
export const secondaryButton = 'btn-core btn-ghost'

export function Field({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <label className="block">
      <span className="text-heading mb-1 block text-xs font-bold">{label}</span>
      {children}
      {hint && <span className="text-light mt-1 block text-[11px]">{hint}</span>}
    </label>
  )
}
