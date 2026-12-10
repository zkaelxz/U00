/** What to show after `failures` failed loads: the picture, a held place while waiting to retry, or nothing.
 *  A cover the phone loads itself falls back to the PC's route once its own retry has failed. */
export function coverStep(url: string, failures: number, phoneSrc?: string | null): { src: string } | 'waiting' | null {
  const again = (src: string) => `${src}${src.includes('?') ? '&' : '?'}retry=1`
  if (failures === 0) return { src: phoneSrc ?? url }
  if (failures === 1) return 'waiting'
  if (failures === 2) return { src: again(phoneSrc ?? url) }
  if (failures === 3 && phoneSrc) return { src: url }
  return null
}
