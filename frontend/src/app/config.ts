/**
 * Runtime configuration, read once from Vite environment variables.
 * Components never read import.meta.env directly; they import from here.
 */

function normalizeBaseUrl(value: string | undefined): string {
  return (value ?? '').trim().replace(/\/+$/, '')
}

export const appConfig = {
  appName: 'REVNEX',
  appSubtitle: 'AI-Powered GTM Revenue Intelligence Platform',
  tagline: 'From First Touch to Lasting Revenue.',
  /** Empty string means "same origin as the frontend". */
  apiBaseUrl: normalizeBaseUrl(import.meta.env.VITE_API_BASE_URL),
  apiV1Prefix: '/api/v1',
  healthPollIntervalMs: 30_000,
} as const
