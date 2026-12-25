/** An external link's href: only http(s) addresses, else null (render as text). */
export function safeHref(url: string | null | undefined): string | null {
  return url && /^https?:\/\/\S+$/i.test(url.trim()) ? url.trim() : null
}
