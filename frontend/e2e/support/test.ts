// Stands in for '@playwright/test' in every spec (the paths entry in tsconfig.e2e.json and
// e2e/tsconfig.json): `test` also points each worker at its own web server and API, so workers
// never share a library. With one worker this is the same as the plain import.
import { test as base } from 'playwright/test'

export * from 'playwright/test'

const WEB_PORT = Number(process.env.E2E_WEB_PORT ?? 4174)
const CATALOGUE_PORT = Number(process.env.E2E_CATALOGUE_PORT ?? 4175)
// Matches the port steps in playwright.config.ts.
export const WORKER_PORT_STEP = 10

// The saved browser state names the first worker's origin, so it is moved to the worker's own.
function movedState(state: unknown, offset: number): unknown {
  if (!state || typeof state !== 'object' || !('origins' in state) || !Array.isArray(state.origins)) return state
  const origins = state.origins.map((o: { origin: string }) => {
    const url = new URL(o.origin)
    url.port = String(Number(url.port) + offset)
    return { ...o, origin: url.origin }
  })
  return { ...state, origins }
}

export const test = base.extend({
  storageState: async ({ storageState }, provide, testInfo) => {
    await provide(movedState(storageState, testInfo.parallelIndex * WORKER_PORT_STEP) as typeof storageState)
  },
  baseURL: async ({ baseURL }, provide, testInfo) => {
    const offset = testInfo.parallelIndex * WORKER_PORT_STEP
    if (!baseURL || !offset) return provide(baseURL)
    const url = new URL(baseURL)
    const port = Number(url.port)
    // The catalogue project has its own build on its own port.
    const base = port === CATALOGUE_PORT ? CATALOGUE_PORT : WEB_PORT
    url.port = String(base + offset)
    return provide(url.toString().replace(/\/$/, ''))
  },
})
