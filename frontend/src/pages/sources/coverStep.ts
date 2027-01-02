/** Retries after a first failure. A cover that waited out the PC's turn (the queue trickles one cover per site gap)
 *  fails without the site having refused it, so a grid on a slow site needs many asks before every cover is in. A
 *  cover the site really refuses is answered at once by the PC, so the extra asks cost nothing. */
const MAX_RETRIES = 12

/** What to show after `failures` failed loads: the picture, a held place while waiting to retry, or nothing.
 *  A cover the phone loads itself falls back to the PC's route once its own retry has failed. */
export function coverStep(url: string, failures: number, phoneSrc?: string | null): { src: string } | 'waiting' | null {
  const again = (src: string, n: number) => `${src}${src.includes('?') ? '&' : '?'}retry=${n}`
  if (failures === 0) return { src: phoneSrc ?? url }
  if (failures % 2 === 1) return 'waiting'
  const retry = failures / 2
  if (retry > MAX_RETRIES) return null
  if (phoneSrc && retry === 1) return { src: again(phoneSrc, retry) }
  return { src: phoneSrc && retry === 2 ? url : again(url, retry) }
}
