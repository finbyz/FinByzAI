import {
  Activity, BookOpen, Boxes, Bot, ChartNoAxesColumn, ChevronsLeft, ChevronsRight, Cpu, Home, KeyRound, MessageSquareText,
  Plug, Search, Settings, ShieldCheck, Sparkles, Wrench, Workflow, Zap, type LucideIcon,
} from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { ThemeToggle } from '../components/ThemeToggle'
import { hub } from '../lib/api'
import { StudioLink, ZoneContext } from './common'

type Item = { label: string; to: string; icon: LucideIcon }
type Group = { title?: string; items: Item[] }

export const MENU: Group[] = [
  { items: [{ label: 'Home', to: '/', icon: Home }] },
  {
    title: 'Build',
    items: [
      { label: 'Agents', to: '/agents', icon: Bot },
      { label: 'Automations', to: '/automations', icon: Zap },
      { label: 'Workflows', to: '/workflows', icon: Workflow },
      { label: 'Knowledge', to: '/knowledge', icon: BookOpen },
      { label: 'Tools', to: '/tools', icon: Wrench },
      { label: 'Skills', to: '/skills', icon: Sparkles },
      { label: 'Prompts', to: '/prompts', icon: MessageSquareText },
    ],
  },
  {
    title: 'Connect',
    items: [
      { label: 'Models', to: '/models', icon: Cpu },
      { label: 'MCP servers', to: '/mcp-servers', icon: Plug },
      { label: 'Channels', to: '/channels', icon: Boxes },
      { label: 'API keys', to: '/api-keys', icon: KeyRound },
    ],
  },
  {
    title: 'Monitor',
    items: [
      { label: 'Runs', to: '/runs', icon: Activity },
      { label: 'Usage', to: '/usage', icon: ChartNoAxesColumn },
      { label: 'Approvals', to: '/approvals', icon: ShieldCheck },
    ],
  },
  { items: [{ label: 'Engines', to: '/engines', icon: Boxes }, { label: 'Settings', to: '/settings', icon: Settings }] },
]

export function isEmbedded(): boolean {
  try {
    return window.self !== window.top
  } catch {
    return true
  }
}

type Hit = { type: string; name: string; title: string; route: string }

export function Shell({ zone, current, children, embedded = isEmbedded() }: { zone: 'studio' | 'workflows'; current: string; children: ReactNode; embedded?: boolean }) {
  // Inside a marketing workspace the builder is framed by the Desk page, so Studio's own menu would only lead marketing users into technical areas.
  const [collapsed, setCollapsed] = useState(zone === 'workflows')
  const [searching, setSearching] = useState(false)
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        setSearching((open) => !open)
      }
      if (event.key === 'Escape') setSearching(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])
  return (
    <ZoneContext.Provider value={zone}>
      <div className="studio-shell">
        {!embedded && <nav className="studio-nav" data-collapsed={collapsed} aria-label="Studio">
          <div className="mb-2 flex items-center justify-between px-2">
            <span className="nav-label text-base font-bold text-white" style={{ fontFamily: 'Georgia, serif' }}>FinByz<span style={{ color: '#f5a623' }}>AI</span> Studio</span>
            <button type="button" aria-label={collapsed ? 'Expand menu' : 'Collapse menu'} className="text-white/70 hover:text-white" onClick={() => setCollapsed(!collapsed)}>
              {collapsed ? <ChevronsRight size={16} /> : <ChevronsLeft size={16} />}
            </button>
          </div>
          <button type="button" onClick={() => setSearching(true)} className="mx-1 mb-1 flex items-center gap-2 rounded-lg bg-white/10 px-3 py-1.5 text-left text-xs text-white/80 hover:bg-white/15">
            <Search size={14} /><span className="nav-label flex-1">Search</span><kbd className="nav-label text-[10px] opacity-70">Ctrl K</kbd>
          </button>
          {MENU.map((group, index) => (
            <div key={group.title || index}>
              {group.title && <p className="nav-group">{group.title}</p>}
              {group.items.map((item) => (
                <StudioLink key={item.to} to={item.to} aria-current={isCurrent(current, item.to) ? 'page' : undefined}>
                  <item.icon size={16} /><span className="nav-label">{item.label}</span>
                </StudioLink>
              ))}
            </div>
          ))}
          <div className="mt-auto flex items-center justify-between px-2 pt-4"><ThemeToggle /><a className="nav-label text-xs text-white/70 hover:text-white" href="/desk/finbyz-ai" title="Open the FinByz AI workspace in the desk">Desk</a></div>
        </nav>}
        <main className="studio-main">{children}</main>
        {searching && <SearchDialog onClose={() => setSearching(false)} />}
      </div>
    </ZoneContext.Provider>
  )
}

function isCurrent(path: string, to: string): boolean {
  if (to === '/') return path === '/'
  return path === to || path.startsWith(`${to}/`)
}

function SearchDialog({ onClose }: { onClose: () => void }) {
  const [query, setQuery] = useState('')
  const [hits, setHits] = useState<Hit[]>([])
  const input = useRef<HTMLInputElement>(null)
  useEffect(() => input.current?.focus(), [])
  useEffect(() => {
    if (query.trim().length < 3) {
      setHits([])
      return
    }
    const timer = window.setTimeout(() => {
      hub<Hit[]>('studio_search', { query }).then(setHits, () => setHits([]))
    }, 200)
    return () => window.clearTimeout(timer)
  }, [query])
  const pages = MENU.flatMap((group) => group.items).filter((item) => query.trim() && item.label.toLowerCase().includes(query.trim().toLowerCase()))
  return (
    <div className="dialog-backdrop fixed inset-0 z-[100] grid place-items-start justify-center bg-black/40 pt-[14vh]" role="dialog" aria-modal="true" aria-label="Search" onClick={(event) => { if (event.target === event.currentTarget) onClose() }}>
      <div className="surface-flat w-[min(560px,92vw)] rounded-xl bg-[var(--fg-color)] p-3 shadow-2xl">
        <input ref={input} className="studio-field" placeholder="Search agents, automations, workflows and pages" value={query} onChange={(event) => setQuery(event.target.value)} />
        <ul className="mt-2 max-h-80 overflow-auto">
          {pages.map((item) => <li key={item.to}><a className="block rounded-lg px-3 py-2 text-sm hover:bg-[var(--subtle-fg)]" href={`/ai${item.to === '/' ? '' : item.to}`}>{item.label} <span className="text-light text-xs">page</span></a></li>)}
          {hits.map((hit) => <li key={`${hit.type}:${hit.name}`}><a className="block rounded-lg px-3 py-2 text-sm hover:bg-[var(--subtle-fg)]" href={hit.route}>{hit.title} <span className="text-light text-xs">{hit.type}</span></a></li>)}
          {query.trim().length >= 3 && !hits.length && !pages.length && <li className="text-muted px-3 py-2 text-sm">Nothing found.</li>}
        </ul>
      </div>
    </div>
  )
}
