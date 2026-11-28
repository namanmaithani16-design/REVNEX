/** Full-page navigation (e.g. to a provider's OAuth consent page). Wrapped so tests can mock it. */
export function redirectTo(url: string): void {
  window.location.assign(url)
}
