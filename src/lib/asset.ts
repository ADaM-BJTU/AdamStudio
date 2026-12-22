/** Resolve files in public/ correctly on localhost and the GitHub Pages sub-path. */
export function asset(path: string) {
  return `${import.meta.env.BASE_URL}${path.replace(/^\//, '')}`
}
