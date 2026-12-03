/**
 * Messages browsers use when a lazily loaded page chunk cannot be fetched
 * (Chrome / Edge, Firefox, Safari, and Vite's preload helper). It usually
 * means REVNEX was redeployed while this tab was open (old chunk names are
 * gone) or the network dropped.
 */
const CHUNK_ERROR_PATTERNS = [
  /Failed to fetch dynamically imported module/i,
  /error loading dynamically imported module/i,
  /Importing a module script failed/i,
  /Unable to preload CSS/i,
]

export function isChunkLoadError(error: unknown): boolean {
  const message = error instanceof Error ? error.message : typeof error === 'string' ? error : ''
  return CHUNK_ERROR_PATTERNS.some((pattern) => pattern.test(message))
}
