import { AlertTriangle, RefreshCw } from 'lucide-react'
import { isRouteErrorResponse, Link, useRouteError } from 'react-router'

import { isChunkLoadError } from '../lib/chunkErrors'
import { reloadPage } from '../lib/reloadPage'

/**
 * The route `errorElement` (Sprint 5.3e). Rendered INSIDE the app or auth
 * layout, so the sidebar and top bar stay usable. Never shows error details
 * (no stack traces, messages or ids reach the screen).
 */
export function RouteErrorPage() {
  const error = useRouteError()
  const chunk = isChunkLoadError(error)
  const notFound = isRouteErrorResponse(error) && error.status === 404

  const title = chunk ? "This page couldn't load" : notFound ? 'Page not found' : 'Something went wrong on this page'
  const description = chunk
    ? 'REVNEX may have been updated since this tab was opened, or the connection dropped. Reload to get the latest version.'
    : notFound
      ? 'The page you are looking for does not exist.'
      : 'The rest of REVNEX is not affected. Reload the page, or go back to the Command Center.'

  return (
    <section role="alert" className="mx-auto max-w-xl rounded-xl border border-navy-700 bg-navy-900/80 p-6 text-center">
      <AlertTriangle aria-hidden="true" className="mx-auto size-6 text-amber-300" />
      <h1 className="mt-3 text-lg font-semibold text-white">{title}</h1>
      <p className="mt-2 text-sm text-slate-300">{description}</p>
      <div className="mt-5 flex flex-wrap items-center justify-center gap-3">
        {!notFound && (
          <button
            type="button"
            onClick={reloadPage}
            className="inline-flex items-center gap-2 rounded-lg bg-blue-600 px-3 py-2 text-sm font-medium text-white hover:bg-blue-500"
          >
            <RefreshCw aria-hidden="true" className="size-4" />
            Reload
          </button>
        )}
        <Link to="/" className="text-sm font-medium text-blue-300 hover:text-blue-200">
          Back to Command Center
        </Link>
      </div>
    </section>
  )
}
