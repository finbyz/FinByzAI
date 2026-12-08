import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { Lock } from 'lucide-react'
import { DeskLink, Header, ProductBrand, hasRole } from './WorkflowPages'

type Props = {
  /** Roles that may open the page. System Manager always may. */
  roles: string[]
  /** Finishes "You cannot ...", for example "open Operations". */
  what: string
  children: ReactNode
}

/** Shows the page only to users the server would let in. Everyone else gets a plain explanation. */
export function RequireRole({ roles, what, children }: Props) {
  if (hasRole(...roles)) return <>{children}</>
  return (
    <div className="app-shell flex min-h-screen flex-col">
      <Header>
        <ProductBrand />
        <div className="flex items-center gap-1"><DeskLink /></div>
      </Header>
      <main className="grid flex-1 place-items-center p-6">
        <div className="surface max-w-md rounded-2xl p-7 text-center" role="alert">
          <span className="mx-auto grid size-11 place-items-center rounded-xl bg-amber-50 text-amber-600"><Lock size={20} /></span>
          <h1 className="text-heading mt-4 text-base font-bold">You cannot {what}</h1>
          <p className="text-muted mt-2 text-xs">This needs one of these roles: {[...roles, 'System Manager'].join(', ')}.</p>
          <p className="text-muted mt-1 text-xs">Ask your administrator to grant you access.</p>
          <Link className="btn-core btn-ghost mt-5 inline-flex" to="/">Back to workflows</Link>
        </div>
      </main>
    </div>
  )
}
