import type { ReactNode } from 'react'
import { Outlet } from 'react-router'

import { appConfig } from '../app/config'

export function AuthLayout() {
  return (
    <div className="flex min-h-screen flex-col items-center justify-center bg-navy-950 bg-[radial-gradient(ellipse_at_top,rgba(99,102,241,0.14),transparent_55%)] px-4 py-12">
      <div className="mb-8 flex items-center gap-3">
        <span
          aria-hidden="true"
          className="grid size-10 place-items-center rounded-lg bg-gradient-to-br from-blue-500 to-violet-500 text-base font-bold text-white shadow-md shadow-violet-900/40"
        >
          R
        </span>
        <div className="leading-tight">
          <p className="text-lg font-bold tracking-wide text-white">{appConfig.appName}</p>
          <p className="text-xs text-slate-400">{appConfig.tagline}</p>
        </div>
      </div>
      <main className="w-full max-w-md">
        <Outlet />
      </main>
    </div>
  )
}

/** The card that holds each auth form. */
export function AuthCard({
  title,
  description,
  children,
  footer,
}: {
  title: string
  description?: string
  children: ReactNode
  footer?: ReactNode
}) {
  return (
    <section className="rounded-2xl border border-navy-700 bg-navy-900/80 p-6 shadow-xl shadow-black/30 sm:p-8">
      <h1 className="text-xl font-semibold text-white">{title}</h1>
      {description && <p className="mt-1 text-sm text-slate-400">{description}</p>}
      <div className="mt-6">{children}</div>
      {footer && <div className="mt-6 text-center text-sm text-slate-400">{footer}</div>}
    </section>
  )
}
