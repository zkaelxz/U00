/** What to show after `failures` failed loads: the picture, a held place while waiting to retry, or nothing. */
export function coverStep(url: string, failures: number): { src: string } | 'waiting' | null {
  if (failures === 0) return { src: url }
  if (failures === 1) return 'waiting'
  if (failures === 2) return { src: `${url}${url.includes('?') ? '&' : '?'}retry=1` }
  return null
}
