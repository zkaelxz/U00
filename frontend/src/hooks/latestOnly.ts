/** Makes only the newest of overlapping async runs apply its result: a slower, older run must not put stale data back. */
export function latestOnly() {
  let current = 0
  return {
    start(): () => boolean {
      const mine = ++current
      return () => mine === current
    },
  }
}
