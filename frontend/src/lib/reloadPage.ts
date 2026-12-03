/** Full page reload (fetches the latest app version). A module of its own so tests can mock it. */
export function reloadPage(): void {
  window.location.reload()
}
