import { AlertTriangle } from 'lucide-react'
import { Component, type ReactNode } from 'react'

interface State {
  failed: boolean
}

/**
 * Keeps an unexpected RENDER error inside one dashboard panel: the panel shows
 * a short message and every other panel keeps working. (API errors are handled
 * by each panel's own query, with retry.)
 */
export class PanelBoundary extends Component<{ title: string; children: ReactNode }, State> {
  override state: State = { failed: false }

  static getDerivedStateFromError(): State {
    return { failed: true }
  }

  override render(): ReactNode {
    if (!this.state.failed) return this.props.children
    return (
      <section
        role="alert"
        className="flex items-start gap-3 rounded-xl border border-rose-500/30 bg-rose-500/5 p-5 text-sm text-rose-200"
      >
        <AlertTriangle aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
        <p>
          <span className="font-medium">{this.props.title}</span> could not be displayed. The rest of the dashboard is
          not affected; reload the page to try again.
        </p>
      </section>
    )
  }
}
