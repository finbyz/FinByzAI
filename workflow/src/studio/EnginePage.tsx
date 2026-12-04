import { useEffect, useRef, useState } from 'react'
import { useParams } from 'react-router-dom'
import { hub, method as callMethod } from '../lib/api'
import { Empty, Page, State, useLoad } from './common'

type EnginePageEntry = { route: string; label: string; module: string; engine: string }

/** What an engine's module exports (docs/hub/engine-guide.md). */
type PageModule = {
  mount: (element: HTMLElement, context: { call: typeof callMethod; route: string; user: string }) => void
  unmount?: (element: HTMLElement) => void
}

export const loader = { load: (url: string): Promise<PageModule> => import(/* @vite-ignore */ url) }

/** Any Studio address that is not Studio's own: an engine's page, or nothing. */
export function EngineRoute() {
  const route = useParams()['*'] ?? ''
  const loaded = useLoad(() => hub<EnginePageEntry[]>('studio_pages'), 'studio-pages')
  const page = loaded.data?.find((entry) => entry.route === route)
  return (
    <State loaded={loaded}>
      {page ? <EngineModule key={page.route} page={page} /> : <Page title="Not found"><Empty>This page does not exist.</Empty></Page>}
    </State>
  )
}

function EngineModule({ page }: { page: EnginePageEntry }) {
  const host = useRef<HTMLDivElement>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    // the engine owns this element, React only provides it
    const element = document.createElement('div')
    host.current?.appendChild(element)
    let mounted: PageModule | undefined
    let live = true
    loader.load(page.module).then(
      (module) => {
        if (!live) return
        try {
          module.mount(element, { call: callMethod, route: page.route, user: window.frappe?.boot?.user ?? '' })
          mounted = module
        } catch (failure) {
          setError(failure instanceof Error ? failure.message : 'The page failed to open')
        }
      },
      () => live && setError(`Could not load the page from ${page.engine}.`),
    )
    return () => {
      live = false
      mounted?.unmount?.(element)
      element.remove()
    }
  }, [page])
  return (
    <div className="studio-page">
      {error && <p role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">{error}</p>}
      <div ref={host} />
    </div>
  )
}
