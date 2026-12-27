/** The page the browser is on, as the same-origin path a login returns to. */
export function currentPath(): string {
  const { pathname, search, hash } = window.location;
  return pathname + search + hash;
}
